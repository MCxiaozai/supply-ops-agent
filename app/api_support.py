"""API 通用能力：管理员校验、CSV 解析与金额时间转换。"""

from __future__ import annotations

import csv
import hmac
import io
import os
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException
from fastapi.security.api_key import APIKeyHeader

from app.api_models import ProductCreate, SalesOrderCreate, SalesOrderLine

ADMIN_HEADER = APIKeyHeader(name="X-Admin-Token", auto_error=False)


def require_admin(x_admin_token: str | None = Depends(ADMIN_HEADER)) -> None:
    """首次初始化管理员时验证部署配置的初始化令牌。"""
    expected = os.getenv("SUPPLY_ADMIN_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="尚未配置 SUPPLY_ADMIN_TOKEN，写入功能已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="管理员令牌无效")


def _parse_csv_upload(content: bytes) -> list[dict[str, str]]:
    """解析 UTF-8 CSV 并拒绝空文件、缺少表头或超大文件。"""
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CSV 文件不能超过 5 MB")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise HTTPException(status_code=400, detail="CSV 文件必须使用 UTF-8 编码") from error
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV 文件缺少表头")
    return [
        {str(key).strip(): (value or "").strip() for key, value in row.items() if key}
        for row in reader
        if any(value and value.strip() for value in row.values() if value is not None)
    ]


def _csv_bool(value: str, field_name: str) -> bool | None:
    """解析中英文布尔值；空值保留为空。"""
    if not value:
        return None
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "y", "是", "有"}:
        return True
    if normalized in {"0", "false", "no", "n", "否", "无"}:
        return False
    raise ValueError(f"{field_name} 只能填写 true/false、是/否 或 1/0")


def _parse_product_csv(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """校验商品 CSV 的全部行后返回数据库字段。"""
    parsed: list[dict[str, Any]] = []
    seen_skus: set[str] = set()
    for line_number, row in enumerate(rows, start=2):
        try:
            data: dict[str, Any] = {
                key: value or None
                for key, value in row.items()
            }
            for field_name in ("capacity_gb", "speed_mts", "module_count"):
                if data.get(field_name) is not None:
                    data[field_name] = int(data[field_name])
            if data.get("voltage_v") is not None:
                data["voltage_v"] = float(data["voltage_v"])
            for field_name in ("ecc", "registered"):
                data[field_name] = _csv_bool(row.get(field_name, ""), field_name)
            validated = ProductCreate(**data).model_dump()
            validated["sku"] = validated["sku"].strip()
            if validated["sku"] in seen_skus:
                raise ValueError(f"CSV 中 SKU 重复：{validated['sku']}")
            seen_skus.add(validated["sku"])
            parsed.append(validated)
        except Exception as error:
            raise HTTPException(status_code=422, detail=f"第 {line_number} 行：{error}") from error
    if not parsed:
        raise HTTPException(status_code=400, detail="CSV 中没有可导入的商品行")
    if len(parsed) > 5000:
        raise HTTPException(status_code=413, detail="单个 CSV 最多导入 5000 行")
    return parsed


def _parse_opening_inventory_csv(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """校验初始库存 CSV 的全部行后返回数据库字段。"""
    allowed_columns = {"sku", "warehouse_code", "on_hand", "in_transit", "safety_stock"}
    required_columns = {"sku", "warehouse_code", "on_hand"}
    if rows:
        columns = set(rows[0])
        if not required_columns.issubset(columns) or not columns.issubset(allowed_columns):
            raise HTTPException(
                status_code=422,
                detail="初始库存 CSV 必须包含 sku、warehouse_code、on_hand；可选 in_transit、safety_stock",
            )
    parsed: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for line_number, row in enumerate(rows, start=2):
        try:
            data = {
                "sku": row.get("sku", "").strip(),
                "warehouse_code": row.get("warehouse_code", "").strip(),
                "on_hand": int(row.get("on_hand", "")),
                "in_transit": int(row.get("in_transit", "0") or "0"),
                "safety_stock": int(row.get("safety_stock", "0") or "0"),
            }
            if not data["sku"] or not data["warehouse_code"]:
                raise ValueError("sku 和 warehouse_code 不能为空")
            if data["on_hand"] < 0 or data["in_transit"] < 0 or data["safety_stock"] < 0:
                raise ValueError("库存数量和警戒线不能小于 0")
            key = (data["sku"], data["warehouse_code"])
            if key in seen_keys:
                raise ValueError(f"CSV 中商品和仓库重复：{key[0]} / {key[1]}")
            seen_keys.add(key)
            parsed.append(data)
        except Exception as error:
            raise HTTPException(status_code=422, detail=f"第 {line_number} 行：{error}") from error
    if not parsed:
        raise HTTPException(status_code=400, detail="CSV 中没有可导入的库存行")
    if len(parsed) > 5000:
        raise HTTPException(status_code=413, detail="单个 CSV 最多导入 5000 行")
    return parsed


def _amount_to_cents(amount: Decimal) -> int:
    """将最多两位小数的人民币金额转换为整数分。"""
    return int(amount * 100)


def _local_timestamp(value: datetime | None) -> str:
    """将时间统一转换为上海时区并保存为可筛选的本地时间字符串。"""
    local_zone = ZoneInfo("Asia/Shanghai")
    normalized = value or datetime.now(local_zone)
    if normalized.tzinfo is None:
        normalized = normalized.replace(tzinfo=local_zone)
    else:
        normalized = normalized.astimezone(local_zone)
    return normalized.strftime("%Y-%m-%d %H:%M:%S")


def _sales_order_data(order: SalesOrderCreate) -> dict[str, Any]:
    """将订单 API 模型转换为数据库使用的时间和整数分金额。"""
    return {
        "order_no": order.order_no,
        "channel": order.channel,
        "status": order.status,
        "order_time": order.order_time.strftime("%Y-%m-%d %H:%M:%S"),
        "currency": order.currency,
        "refunded_amount_cents": _amount_to_cents(order.refunded_amount),
        "memo": order.memo,
        "items": [
            {
                "sku": item.sku,
                "warehouse_code": item.warehouse_code,
                "quantity": item.quantity,
                "returned_quantity": item.returned_quantity,
                "unit_price_cents": _amount_to_cents(item.unit_price),
                "discount_cents": _amount_to_cents(item.discount_amount),
            }
            for item in order.items
        ],
    }


def _parse_sales_csv(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """解析一行一个订单商品的销售 CSV，并按订单号组合明细。"""
    allowed_columns = {
        "order_no", "channel", "status", "order_time", "currency", "refunded_amount",
        "sku", "warehouse_code", "quantity", "returned_quantity", "unit_price", "discount_amount", "memo",
    }
    required_columns = {"order_no", "order_time", "sku", "quantity", "unit_price"}
    if rows:
        columns = set(rows[0])
        if not required_columns.issubset(columns) or not columns.issubset(allowed_columns):
            raise HTTPException(
                status_code=422,
                detail="销售 CSV 必须包含 order_no、order_time、sku、quantity、unit_price 列",
            )

    groups: dict[str, dict[str, Any]] = {}
    signatures: dict[str, tuple[str, ...]] = {}
    for line_number, row in enumerate(rows, start=2):
        try:
            order_no = row.get("order_no", "").strip()
            if not order_no:
                raise ValueError("order_no 不能为空")
            order_time = datetime.fromisoformat(row.get("order_time", "").strip())
            metadata = {
                "order_no": order_no,
                "channel": row.get("channel", "").strip() or "manual",
                "status": row.get("status", "").strip() or "paid",
                "order_time": order_time,
                "currency": row.get("currency", "").strip() or "CNY",
                "refunded_amount": Decimal(row.get("refunded_amount", "0") or "0"),
                "memo": row.get("memo", "").strip() or None,
            }
            signature = tuple(str(metadata[key]) for key in metadata)
            if order_no in signatures and signatures[order_no] != signature:
                raise ValueError(f"同一订单号 {order_no} 的订单信息在多行中不一致")
            if order_no not in groups:
                signatures[order_no] = signature
                groups[order_no] = {**metadata, "items": []}
            item = SalesOrderLine(
                sku=row.get("sku", ""),
                warehouse_code=row.get("warehouse_code") or None,
                quantity=int(row.get("quantity", "")),
                returned_quantity=int(row.get("returned_quantity", "0") or "0"),
                unit_price=Decimal(row.get("unit_price", "")),
                discount_amount=Decimal(row.get("discount_amount", "0") or "0"),
            )
            groups[order_no]["items"].append(item)
        except Exception as error:
            raise HTTPException(status_code=422, detail=f"第 {line_number} 行：{error}") from error

    if not groups:
        raise HTTPException(status_code=400, detail="CSV 中没有可导入的订单行")
    if len(groups) > 5000:
        raise HTTPException(status_code=413, detail="单个 CSV 最多导入 5000 个订单")

    parsed: list[dict[str, Any]] = []
    for order_no, data in groups.items():
        try:
            order = SalesOrderCreate(**data)
            parsed.append(_sales_order_data(order))
        except Exception as error:
            raise HTTPException(status_code=422, detail=f"订单 {order_no}：{error}") from error
    return parsed

