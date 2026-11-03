"""商品、库存与初始数据导入 API。"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response

from app.api_models import (
    InventorySafetyStockUpdate, ProductCreate, ProductUpdate, StockMovement,
    WarehouseCreate,
)
from app.auth import require_permission
from app.api_support import (
    _parse_csv_upload, _parse_opening_inventory_csv, _parse_product_csv,
)
from app.services.catalog_inventory import (
    apply_stock_movement, create_product, deactivate_product, import_opening_inventory,
    import_products, update_product,
)
from app.storage.database import connection_scope
from app.services.reporting import get_inventory_alerts
from app.services.warehouses import create_warehouse, list_warehouses, set_safety_stock

router = APIRouter()


@router.get("/warehouses", dependencies=[Depends(require_permission("inventory", "read"))])
def query_warehouses(include_inactive: bool = Query(default=False)) -> dict[str, Any]:
    """查询仓库主数据列表。"""
    items = list_warehouses(include_inactive=include_inactive)
    return {"total": len(items), "items": items}


@router.post("/warehouses", status_code=201, dependencies=[Depends(require_permission("inventory", "write"))])
def add_warehouse(warehouse: WarehouseCreate) -> dict[str, Any]:
    """新增仓库主数据；库存和流水只能引用已登记仓库。"""
    try:
        return create_warehouse(warehouse.model_dump())
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="仓库编码已存在或仓库字段无效") from error


@router.patch("/inventory/{sku}/{warehouse_code}/safety-stock", dependencies=[Depends(require_permission("inventory", "write"))])
def edit_safety_stock(
    sku: str, warehouse_code: str, update: InventorySafetyStockUpdate,
) -> dict[str, Any]:
    """更新商品在单个仓库的库存警戒线。"""
    result = set_safety_stock(sku, warehouse_code, update.safety_stock)
    if result is None:
        raise HTTPException(status_code=404, detail="未找到对应商品的库存仓位")
    return result


def _product_record(row: Any) -> dict[str, Any]:
    """将商品数据库记录转换为 API 返回格式。"""
    return dict(row)


@router.get("/products", dependencies=[Depends(require_permission("products", "read"))])
def list_products(
    keyword: str | None = Query(default=None, description="按 SKU、商品名称或厂商型号搜索"),
    category: str | None = Query(default=None, description="按商品类别筛选"),
    include_inactive: bool = Query(default=False, description="是否包含已停用商品"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """分页查询商品目录。"""
    conditions: list[str] = []
    parameters: list[Any] = []
    if not include_inactive:
        conditions.append("is_active = 1")
    if keyword:
        conditions.append(
            "(sku LIKE ? OR name LIKE ? OR manufacturer_part_number LIKE ?)"
        )
        pattern = f"%{keyword.strip()}%"
        parameters.extend([pattern, pattern, pattern])
    if category:
        conditions.append("category = ?")
        parameters.append(category.strip())
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with connection_scope() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) FROM products {where_clause}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT * FROM products {where_clause} ORDER BY sku LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
    return {"total": total, "items": [_product_record(row) for row in rows]}


@router.get("/products/{sku}", dependencies=[Depends(require_permission("products", "read"))])
def get_product(sku: str) -> dict[str, Any]:
    """按内部 SKU 查询单个商品。"""
    with connection_scope() as connection:
        row = connection.execute(
            "SELECT * FROM products WHERE sku = ? AND is_active = 1", (sku,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="未找到该商品 SKU")
    return _product_record(row)


@router.post("/products", status_code=201, dependencies=[Depends(require_permission("products", "write"))])
def add_product(product: ProductCreate) -> dict[str, Any]:
    """新增商品；该接口只供管理员使用。"""
    data = product.model_dump()
    data["sku"] = data["sku"].strip()
    data["name"] = data["name"].strip()
    data["category"] = data["category"].strip()
    try:
        return create_product(data)
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="SKU 已存在或商品字段不符合数据库约束") from error


@router.patch("/products/{sku}", dependencies=[Depends(require_permission("products", "write"))])
def edit_product(sku: str, product: ProductUpdate) -> dict[str, Any]:
    """修改商品字段；未提交的字段保持原值。"""
    changes = product.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="至少提供一个要修改的字段")
    for field_name in ("name", "category", "brand", "manufacturer_part_number", "ddr_generation",
                       "module_type", "form_factor", "description"):
        if isinstance(changes.get(field_name), str):
            changes[field_name] = changes[field_name].strip()
    try:
        result = update_product(sku, changes)
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="商品字段不符合数据库约束") from error
    if result is None:
        raise HTTPException(status_code=404, detail="未找到启用中的商品 SKU")
    return result


@router.delete("/products/{sku}", dependencies=[Depends(require_permission("products", "write"))])
def remove_product(sku: str) -> dict[str, str]:
    """停用商品并保留历史库存和流水，不执行物理删除。"""
    if not deactivate_product(sku):
        raise HTTPException(status_code=404, detail="未找到启用中的商品 SKU")
    return {"sku": sku, "status": "inactive"}


@router.post("/inventory/movements", status_code=201, dependencies=[Depends(require_permission("inventory", "write"))])
def change_inventory(movement: StockMovement) -> dict[str, Any]:
    """执行库存变更并在同一事务中记录流水。"""
    try:
        return apply_stock_movement(movement.model_dump())
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="库存变更不符合数据库约束") from error


@router.get("/imports/templates/products.csv")
def product_csv_template() -> Response:
    """下载商品 CSV 模板表头。"""
    content = (
        "sku,name,category,brand,manufacturer_part_number,description,capacity_gb,"
        "ddr_generation,speed_mts,module_count,module_type,ecc,registered,form_factor,voltage_v\n"
    )
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="products-template.csv"'},
    )


@router.get("/imports/templates/opening-inventory.csv")
def opening_inventory_csv_template() -> Response:
    """下载初始库存 CSV 模板表头。"""
    return Response(
        content="sku,warehouse_code,on_hand,in_transit,safety_stock\n",
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="opening-inventory-template.csv"'},
    )


@router.post("/imports/products-csv", dependencies=[Depends(require_permission("products", "write"))])
async def upload_products_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    """校验并原子导入商品 CSV；重复 SKU 会使整批导入失败。"""
    rows = _parse_csv_upload(await file.read(5 * 1024 * 1024 + 1))
    products = _parse_product_csv(rows)
    try:
        return import_products(products)
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="SKU 已存在；本批商品未导入") from error


@router.post("/imports/opening-inventory-csv", dependencies=[Depends(require_permission("inventory", "write"))])
async def upload_opening_inventory_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    """原子导入商品初始现货和在途库存，不覆盖已有库存记录。"""
    rows = _parse_csv_upload(await file.read(5 * 1024 * 1024 + 1))
    inventory_rows = _parse_opening_inventory_csv(rows)
    try:
        return import_opening_inventory(inventory_rows)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="初始库存导入未完成，数据已回滚") from error


@router.get("/inventory", dependencies=[Depends(require_permission("inventory", "read"))])
def list_inventory(
    keyword: str | None = Query(default=None, description="按 SKU、名称或厂商型号搜索"),
    warehouse_code: str | None = Query(default=None, description="仓库编码"),
    low_stock_below: int | None = Query(default=None, ge=0, description="按可用库存阈值筛选"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """查询库存，并同时返回现货、预留、在途和可用数量。"""
    conditions: list[str] = ["p.is_active = 1"]
    parameters: list[Any] = []
    if keyword:
        conditions.append(
            "(p.sku LIKE ? OR p.name LIKE ? OR p.manufacturer_part_number LIKE ?)"
        )
        pattern = f"%{keyword.strip()}%"
        parameters.extend([pattern, pattern, pattern])
    if warehouse_code:
        conditions.append("w.code = ?")
        parameters.append(warehouse_code.strip())
    if low_stock_below is not None:
        conditions.append("(i.on_hand - i.reserved) <= ?")
        parameters.append(low_stock_below)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    base_query = f"""
        FROM inventory i
        JOIN products p ON p.id = i.product_id
        JOIN warehouses w ON w.id = i.warehouse_id
        {where_clause}
    """
    with connection_scope() as connection:
        total = connection.execute(
            f"SELECT COUNT(*) {base_query}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"""
            SELECT p.sku, p.name, p.category, p.brand, p.manufacturer_part_number,
                   p.capacity_gb, p.ddr_generation, p.speed_mts, p.module_count,
                   p.module_type, p.ecc, p.registered, p.form_factor,
                   w.code AS warehouse_code, i.on_hand, i.reserved, i.in_transit, i.safety_stock,
                   (i.on_hand - i.reserved) AS available,
                   i.updated_at AS inventory_updated_at
            {base_query}
            ORDER BY p.sku, w.code
            LIMIT ? OFFSET ?
            """,
            [*parameters, limit, offset],
        ).fetchall()
    return {"total": total, "items": [dict(row) for row in rows]}


@router.get("/inventory/low-stock", dependencies=[Depends(require_permission("inventory", "read"))])
def low_stock(
    threshold: int | None = Query(default=None, ge=0, description="可选统一覆盖各仓位警戒线"),
    warehouse_code: str | None = Query(default=None),
) -> dict[str, Any]:
    """查询告急与预警库存；不负责发送提醒。"""
    result = get_inventory_alerts(threshold)
    if warehouse_code:
        items = [
            item for item in result["items"]
            if item["warehouse_code"] == warehouse_code.strip()
        ]
        return {
            "threshold": threshold,
            "threshold_mode": result["threshold_mode"],
            "warning_multiplier": result["warning_multiplier"],
            "total": len(items),
            "urgent_total": sum(item["severity"] == "urgent" for item in items),
            "watch_total": sum(item["severity"] == "watch" for item in items),
            "items": items,
        }
    return result


@router.get("/inventory/movements", dependencies=[Depends(require_permission("inventory", "read"))])
def list_inventory_movements(
    sku: str | None = Query(default=None),
    warehouse_code: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """分页查询库存变更流水。"""
    conditions: list[str] = []
    parameters: list[Any] = []
    if sku:
        conditions.append("p.sku = ?")
        parameters.append(sku.strip())
    if warehouse_code:
        conditions.append("w.code = ?")
        parameters.append(warehouse_code.strip())
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    with connection_scope() as connection:
        total = connection.execute(
            "SELECT COUNT(*) FROM stock_movements m "
            "JOIN products p ON p.id = m.product_id "
            "JOIN warehouses w ON w.id = m.warehouse_id "
            f"{where_clause}",
            parameters,
        ).fetchone()[0]
        rows = connection.execute(
            "SELECT m.id, p.sku, p.name, w.code AS warehouse_code, m.movement_type, "
            "m.quantity, m.balance_after, m.reference, m.note, m.created_at "
            "FROM stock_movements m JOIN products p ON p.id = m.product_id "
            "JOIN warehouses w ON w.id = m.warehouse_id "
            f"{where_clause} ORDER BY m.id DESC LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
    return {"total": total, "items": [dict(row) for row in rows]}

