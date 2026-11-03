"""本地销售订单、汇总与订单 CSV 导入 API。"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response

from app.api_models import SalesOrderCreate, SalesOrderLine, SalesOrderUpdate
from app.auth import require_permission
from app.api_support import _amount_to_cents, _parse_csv_upload, _parse_sales_csv, _sales_order_data
from app.services.sales import (
    create_sales_orders, get_promotion_price_candidates, get_sales_order,
    list_sales_orders, sales_summary, update_sales_order,
)

router = APIRouter()


@router.get(
    "/sales/promotion-candidates",
    dependencies=[Depends(require_permission("sales", "read"))],
)
def promotion_price_candidates(limit: int = 10) -> dict[str, Any]:
    """返回本地订单价格下调的自有商品，不暴露销量或外部商家信息。"""
    if limit < 1 or limit > 50:
        raise HTTPException(status_code=422, detail="limit 必须在 1 到 50 之间")
    return get_promotion_price_candidates(limit=limit)


@router.post("/sales/orders", status_code=201, dependencies=[Depends(require_permission("sales", "write"))])
def add_sales_order(order: SalesOrderCreate) -> dict[str, Any]:
    """新增实时销售订单；按订单状态同步预留或扣减库存。"""
    try:
        created = create_sales_orders([_sales_order_data(order)], sync_inventory=True)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="订单号已存在或订单数据不符合约束") from error
    return get_sales_order(order.order_no) or created


@router.patch("/sales/orders/{order_no}", dependencies=[Depends(require_permission("sales", "write"))])
def edit_sales_order(order_no: str, changes: SalesOrderUpdate) -> dict[str, Any]:
    """更新订单状态、退款金额或备注；使用取消状态代替删除。"""
    values = changes.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(status_code=422, detail="至少提供一个要修改的字段")
    if "refunded_amount" in values:
        amount = values.pop("refunded_amount")
        values["refunded_amount_cents"] = _amount_to_cents(amount) if amount is not None else 0
    try:
        result = update_sales_order(order_no, values)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if result is None:
        raise HTTPException(status_code=404, detail="未找到销售订单")
    return result


@router.get("/sales/orders/{order_no}", dependencies=[Depends(require_permission("sales", "read"))])
def get_order(order_no: str) -> dict[str, Any]:
    """按订单号查询订单和商品明细。"""
    order = get_sales_order(order_no)
    if order is None:
        raise HTTPException(status_code=404, detail="未找到销售订单")
    return order


@router.get("/sales/orders", dependencies=[Depends(require_permission("sales", "read"))])
def query_sales_orders(
    start_date: date | None = Query(default=None, description="订单开始日期，含当天"),
    end_date: date | None = Query(default=None, description="订单结束日期，含当天"),
    status: Literal[
        "pending", "paid", "shipped", "completed", "partially_refunded", "refunded", "cancelled"
    ] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """按日期和状态分页查询销售订单。"""
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")
    return list_sales_orders(start_date, end_date, status, limit, offset)


@router.get("/sales/summary", dependencies=[Depends(require_permission("sales", "read"))])
def query_sales_summary(
    start_date: date = Query(..., description="统计开始日期，格式 YYYY-MM-DD"),
    end_date: date = Query(..., description="统计结束日期，格式 YYYY-MM-DD"),
) -> dict[str, Any]:
    """汇总日期范围内的销售额、订单数、销量、退款和热销商品。"""
    if start_date > end_date:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")
    return sales_summary(start_date, end_date)


@router.get("/imports/templates/sales-orders.csv")
def sales_orders_csv_template() -> Response:
    """下载销售订单 CSV 模板表头。"""
    content = (
        "order_no,channel,status,order_time,currency,refunded_amount,sku,warehouse_code,"
        "quantity,returned_quantity,unit_price,discount_amount,memo\n"
    )
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="sales-orders-template.csv"'},
    )


@router.post("/sales/orders-csv", dependencies=[Depends(require_permission("sales", "write"))])
async def upload_sales_orders_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    """原子导入销售订单 CSV；每行一个订单商品，重复订单号会整批回滚。"""
    rows = _parse_csv_upload(await file.read(5 * 1024 * 1024 + 1))
    orders = _parse_sales_csv(rows)
    try:
        result = create_sales_orders(orders)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="订单号重复或订单数据不符合约束；本批已回滚") from error
    return result

