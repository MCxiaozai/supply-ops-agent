"""为项目 v5 数据库（supply_v4.db）生成 3 个月演示数据。

设计原则
--------
1. **不动应用代码**：只写数据库，字段语义完全按 v4 的 schema 与服务层约定来；
2. **账实一致**：`inventory` 必须能被 `stock_movements` 按时间重放出来，
   这是唯一能自证数据没错的硬约束；
3. **可重复**：固定随机种子，重跑结果一致；
4. **可回滚**：全部数据带 `DEMO-` / `演示` 标记，`--reset` 只清业务表，
   `warehouses` / `users` / `app_meta` 原样保留。

时间轴
------
END = 2026-10-22（昨天，保证"最后 30 个完整自然日"落在预测窗口内）
DAYS = 91，START = 2026-07-24

用法
----
    python data/sample_3m_v4/generate.py            # 生成（已有业务数据则拒绝）
    python data/sample_3m_v4/generate.py --force    # 清空业务表后重建
"""

from __future__ import annotations

import argparse
import csv
import random
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "supply_v4.db"
OUT_DIR = Path(__file__).resolve().parent

SEED = 20261023
END = date(2026, 10, 22)
DAYS = 91
START = END - timedelta(days=DAYS - 1)

RNG = random.Random(SEED)


# --------------------------------------------------------------------------
# 商品目录：12 个内存条 + 4 个固态硬盘
# pop = 相对热度（决定日均出库量）；cost = 采购成本（分）；retail = 零售基准价（分）
# whs = 铺货仓库与权重
# --------------------------------------------------------------------------
PRODUCTS = [
    dict(sku="DEMO-RAM-001", name="演示用 16GB DDR4-3200 UDIMM", category="内存条",
         brand="演示牌", mpn="DM-D4-16G-3200-U", cap=16, ddr="DDR4", speed=3200,
         modules=1, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.2,
         cost=21800, retail=32600, pop=1.15, whs={"MAIN": 1.0, "EAST": 0.65}),
    dict(sku="DEMO-RAM-002", name="演示用 16GB DDR5-5600 UDIMM", category="内存条",
         brand="演示牌", mpn="DM-D5-16G-5600-U", cap=16, ddr="DDR5", speed=5600,
         modules=1, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.1,
         cost=28600, retail=42800, pop=1.00, whs={"MAIN": 1.0, "EAST": 0.60}),
    dict(sku="DEMO-RAM-003", name="演示用 32GB DDR5-5600 套条（2x16GB）", category="内存条",
         brand="演示牌", mpn="DM-D5-32G-5600-K2", cap=32, ddr="DDR5", speed=5600,
         modules=2, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.1,
         cost=53500, retail=79800, pop=0.62, whs={"MAIN": 1.0, "EAST": 0.5, "WEST": 0.35}),
    dict(sku="DEMO-RAM-004", name="演示用 8GB DDR4-2666 UDIMM", category="内存条",
         brand="演示牌", mpn="DM-D4-8G-2666-U", cap=8, ddr="DDR4", speed=2666,
         modules=1, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.2,
         cost=11200, retail=17200, pop=0.55, whs={"MAIN": 1.0}),
    dict(sku="DEMO-RAM-005", name="演示用 32GB DDR4-3200 UDIMM", category="内存条",
         brand="演示牌", mpn="DM-D4-32G-3200-U", cap=32, ddr="DDR4", speed=3200,
         modules=1, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.2,
         cost=41200, retail=61500, pop=0.58, whs={"MAIN": 1.0, "EAST": 0.45}),
    dict(sku="DEMO-RAM-006", name="演示用 16GB DDR5-6000 UDIMM", category="内存条",
         brand="演示牌", mpn="DM-D5-16G-6000-U", cap=16, ddr="DDR5", speed=6000,
         modules=1, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.1,
         cost=31500, retail=47200, pop=0.48, whs={"MAIN": 1.0, "WEST": 0.40}),
    dict(sku="DEMO-RAM-007", name="演示用 32GB DDR5-6000 套条（2x16GB）", category="内存条",
         brand="演示牌", mpn="DM-D5-32G-6000-K2", cap=32, ddr="DDR5", speed=6000,
         modules=2, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.1,
         cost=59800, retail=88900, pop=0.42, whs={"MAIN": 1.0, "EAST": 0.4}),
    dict(sku="DEMO-RAM-008", name="演示用 64GB DDR5-5600 套条（2x32GB）", category="内存条",
         brand="演示牌", mpn="DM-D5-64G-5600-K2", cap=64, ddr="DDR5", speed=5600,
         modules=2, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.1,
         cost=112000, retail=163800, pop=0.24, whs={"MAIN": 1.0}),
    dict(sku="DEMO-RAM-009", name="演示用 16GB DDR4-3200 SO-DIMM", category="内存条",
         brand="演示牌", mpn="DM-D4-16G-3200-S", cap=16, ddr="DDR4", speed=3200,
         modules=1, mtype="SO-DIMM", ecc=0, reg=0, form="SO-DIMM", volt=1.2,
         cost=23200, retail=34800, pop=0.38, whs={"EAST": 1.0, "WEST": 0.55}),
    dict(sku="DEMO-RAM-010", name="演示用 32GB DDR5-5600 SO-DIMM", category="内存条",
         brand="演示牌", mpn="DM-D5-32G-5600-S", cap=32, ddr="DDR5", speed=5600,
         modules=1, mtype="SO-DIMM", ecc=0, reg=0, form="SO-DIMM", volt=1.1,
         cost=64200, retail=94800, pop=0.30, whs={"MAIN": 1.0, "EAST": 0.5}),
    dict(sku="DEMO-RAM-011", name="演示用 32GB DDR4-3200 ECC RDIMM", category="内存条",
         brand="演示牌", mpn="DM-D4-32G-3200-ER", cap=32, ddr="DDR4", speed=3200,
         modules=1, mtype="RDIMM", ecc=1, reg=1, form="DIMM", volt=1.2,
         cost=92500, retail=135600, pop=0.20, whs={"MAIN": 1.0}),
    dict(sku="DEMO-RAM-012", name="演示用 48GB DDR5-5600 套条（2x24GB）", category="内存条",
         brand="演示牌", mpn="DM-D5-48G-5600-K2", cap=48, ddr="DDR5", speed=5600,
         modules=2, mtype="UDIMM", ecc=0, reg=0, form="DIMM", volt=1.1,
         cost=81200, retail=119800, pop=0.26, whs={"MAIN": 1.0, "EAST": 0.4}),
    dict(sku="DEMO-SSD-001", name="演示用 1TB NVMe PCIe4.0 固态硬盘", category="固态硬盘",
         brand="演示牌", mpn="DM-SSD-1T-P4", cap=1024, ddr=None, speed=None,
         modules=None, mtype=None, ecc=0, reg=0, form="M.2 2280", volt=None,
         cost=38600, retail=58600, pop=1.05, whs={"MAIN": 1.0, "EAST": 0.7, "WEST": 0.4}),
    dict(sku="DEMO-SSD-002", name="演示用 2TB NVMe PCIe4.0 固态硬盘", category="固态硬盘",
         brand="演示牌", mpn="DM-SSD-2T-P4", cap=2048, ddr=None, speed=None,
         modules=None, mtype=None, ecc=0, reg=0, form="M.2 2280", volt=None,
         cost=71200, retail=105800, pop=0.68, whs={"MAIN": 1.0, "EAST": 0.5}),
    dict(sku="DEMO-SSD-003", name="演示用 512GB SATA 2.5 英寸固态硬盘", category="固态硬盘",
         brand="演示牌", mpn="DM-SSD-512-S3", cap=512, ddr=None, speed=None,
         modules=None, mtype=None, ecc=0, reg=0, form="2.5 英寸", volt=None,
         cost=21800, retail=32800, pop=0.60, whs={"MAIN": 1.0, "WEST": 0.5}),
    dict(sku="DEMO-SSD-004", name="演示用 4TB NVMe PCIe4.0 固态硬盘", category="固态硬盘",
         brand="演示牌", mpn="DM-SSD-4T-P4", cap=4096, ddr=None, speed=None,
         modules=None, mtype=None, ecc=0, reg=0, form="M.2 2280", volt=None,
         cost=139600, retail=198600, pop=0.22, whs={"MAIN": 1.0}),
]

# 零售基准价按成本推导（毛利率 16%~30%，符合分销实际），不写死
for _item in PRODUCTS:
    _item["retail"] = int(round(_item["cost"] * RNG.uniform(1.16, 1.30) / 100)) * 100

# 供应商：3 家零售店（出商城价）+ 4 家进口/批发（出采购报价）+ 1 家原厂
SUPPLIERS = [
    dict(code="DEMO-JD-STORE", name="京东演示内存旗舰店", type="retailer",
         contact="李经理", phone="13800000101", country="中国"),
    dict(code="DEMO-TB-STORE", name="淘宝演示电脑配件店", type="retailer",
         contact="王经理", phone="13800000102", country="中国"),
    dict(code="DEMO-JD-OFFICIAL", name="演示存储官方旗舰店", type="retailer",
         contact="赵经理", phone="13800000103", country="中国"),
    dict(code="DEMO-IMPORTER-01", name="演示华南进口商", type="importer",
         contact="陈经理", phone="13800000104", country="中国香港"),
    dict(code="DEMO-IMPORTER-02", name="演示华东内存供应商", type="importer",
         contact="周经理", phone="13800000105", country="中国"),
    dict(code="DEMO-IMPORTER-03", name="演示深圳存储批发商", type="supplier",
         contact="吴经理", phone="13800000106", country="中国"),
    dict(code="DEMO-IMPORTER-04", name="演示北方元件贸易商", type="supplier",
         contact="郑经理", phone="13800000107", country="中国"),
    dict(code="DEMO-MAKER-01", name="演示存储制造厂", type="manufacturer",
         contact="孙经理", phone="13800000108", country="中国"),
]

CHANNELS = ["demo_jd", "demo_jd", "demo_jd", "demo_taobao", "demo_taobao",
            "demo_wechat", "demo_offline"]

# 出货类状态：会真正扣减现货
SHIPPED_STATUSES = {"shipped", "completed", "partially_refunded", "refunded"}
# 占用类状态：只预留，不扣减
RESERVED_STATUSES = {"paid", "shipped", "completed", "partially_refunded", "refunded"}


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------
def ts(day: date, hour: int, minute: int = 0) -> str:
    return f"{day.isoformat()} {hour:02d}:{minute:02d}:00"


def at(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def round_price(cents: float) -> int:
    """零售价对齐到整元，避免出现 327.47 这种不像真实标价的数字。"""
    return max(100, int(round(cents / 100.0)) * 100)


def reset_business_tables(conn: sqlite3.Connection) -> None:
    """只清业务表，仓库 / 账号 / 版本元数据保留。"""
    for table in (
        "mall_price_snapshots", "platform_listings", "supplier_quotes",
        "supplier_products", "sales_order_item_allocations", "stock_movements",
        "sales_order_items", "sales_orders", "inventory", "products", "suppliers",
    ):
        conn.execute(f"DELETE FROM {table}")


def insert_products(conn: sqlite3.Connection) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    created = ts(START - timedelta(days=20), 10)
    for item in PRODUCTS:
        cur = conn.execute(
            """
            INSERT INTO products (sku, name, category, brand, manufacturer_part_number,
                                  description, capacity_gb, ddr_generation, speed_mts,
                                  module_count, module_type, ecc, registered, form_factor,
                                  voltage_v, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                item["sku"], item["name"], item["category"], item["brand"], item["mpn"],
                f"演示数据：{item['name']}，仅供功能测试，不代表真实商品。",
                item["cap"], item["ddr"], item["speed"], item["modules"], item["mtype"],
                item["ecc"], item["reg"], item["form"], item["volt"], created, created,
            ),
        )
        rows[item["sku"]] = {**item, "id": cur.lastrowid}
    return rows


def insert_suppliers(conn: sqlite3.Connection) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    created = ts(START - timedelta(days=15), 9)
    for item in SUPPLIERS:
        cur = conn.execute(
            """
            INSERT INTO suppliers (supplier_code, name, contact_name, contact_email,
                                   contact_phone, country, supplier_type, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["code"], item["name"], item["contact"],
                f"demo.{item['code'].lower()}@example.com", item["phone"],
                item["country"], item["type"],
                "演示数据：虚拟供应商，仅用于功能测试。", created,
            ),
        )
        rows[item["code"]] = {**item, "id": cur.lastrowid}
    return rows


def insert_supplier_products(conn, products, suppliers) -> None:
    """供货关系：进口商/批发商覆盖全部商品，零售店只覆盖自己上架的商品。"""
    buyers = [s for code, s in suppliers.items() if s["type"] != "retailer"]
    for product in products.values():
        # 每个商品有 3~5 家可采购来源
        pool = RNG.sample(buyers, k=min(len(buyers), RNG.randint(3, 5)))
        for supplier in pool:
            conn.execute(
                """
                INSERT INTO supplier_products
                    (supplier_id, product_id, supplier_sku, currency,
                     lead_time_days, minimum_order_quantity, updated_at)
                VALUES (?, ?, ?, 'CNY', ?, ?, ?)
                """,
                (
                    supplier["id"], product["id"],
                    f"{product['sku']}-{supplier['code'][-2:]}",
                    RNG.choice([3, 5, 7, 10, 12, 15]), RNG.choice([5, 10, 20, 50]),
                    ts(END, 9),
                ),
            )
    # 零售店只做商城卖家，不写供货关系：supplier_products 代表"可采购来源"，
    # 把卖家塞进去会让报价对比里多出没有报价的空供应商。


# --------------------------------------------------------------------------
# 核心：按天推进的库存与订单模拟
# --------------------------------------------------------------------------
def simulate(conn: sqlite3.Connection, products: dict[str, dict],
             warehouse_ids: dict[str, int]) -> dict:
    on_hand = defaultdict(int)
    reserved = defaultdict(int)
    in_transit = defaultdict(int)
    movements: list[tuple] = []          # (时间, 商品, 仓库, 类型, 数量, 盘点后余额, 参考号, 说明)
    arrivals: dict[date, list] = defaultdict(list)

    positions: list[dict] = []
    for product in products.values():
        total_w = sum(product["whs"].values())
        daily_total = product["pop"] * 1.25            # 单品日均出库件数
        for code, weight in product["whs"].items():
            daily = daily_total * weight / total_w
            positions.append(dict(
                sku=product["sku"], pid=product["id"], wh=code,
                wid=warehouse_ids[code], daily=max(0.05, daily),
                # 目标水位 ≈ 11 天用量，再订点 ≈ 5 天用量：
                # 留出足够的波动空间，低库存才有机会真实发生
                target=max(10, int(round(daily * 11)) + 4),
                reorder=max(5, int(round(daily * 5)) + 3),
            ))

    # 后段断供：模拟供应商停止供货。选高周转仓位，分两档制造不同形态——
    # A 档提前 3 周停供 → 卖空（断货）；B 档提前 5 天停供 → 低于安全线但仍有货（告急）。
    # 关键：不仅要停止下单，还要保证已下的采购单不会在截止日之后到货，
    # 否则到货会把水位重新填回去，断供形态一天都留不住。
    starved: dict[str, date] = {}
    pool = sorted(positions, key=lambda item: item["daily"], reverse=True)[:16]
    for index, pos in enumerate(RNG.sample(pool, 8)):
        key = pos["sku"] + "|" + pos["wh"]
        starved[key] = END - timedelta(days=RNG.randint(21, 26) if index < 4 else 5)

    # 盘点计划必须在时间轴上就地执行（07:50，早于当天补货与订单），
    # 否则"目标值"会盖到后面发生的出库上，期末账实必然不一致。
    checkups: dict[date, list] = defaultdict(list)
    for index, pos in enumerate(RNG.sample(positions, 4)):
        checkups[START + timedelta(days=RNG.randint(35, 75))].append((pos, index))

    def move(pid, wid, mtype, qty, when, ref, note, balance_after=None):
        if qty <= 0:
            return
        movements.append((when, pid, wid, mtype, qty, balance_after, ref, note))

    # 1) 期初入库
    for pos in positions:
        qty = int(round(pos["target"] * RNG.uniform(0.9, 1.25)))
        on_hand[(pos["pid"], pos["wid"])] += qty
        move(pos["pid"], pos["wid"], "inbound", qty, ts(START, 7, 30),
             f"DEMO-OPEN-{pos['sku']}-{pos['wh']}", "演示数据：期初库存入库")

    orders: list[dict] = []
    items: list[dict] = []
    allocations: list[dict] = []
    order_seq = 0

    for offset in range(DAYS):
        day = START + timedelta(days=offset)

        # 1.5) 盘点（只调整现货，不动预留）
        for pos, index in checkups.get(day, []):
            key = (pos["pid"], pos["wid"])
            current = on_hand[key]
            target = max(reserved[key], current + RNG.choice([-3, -2, -1, 1, 2]))
            delta = abs(target - current)
            if delta == 0:
                continue
            on_hand[key] = target
            move(pos["pid"], pos["wid"], "adjustment", delta, ts(day, 7, 50),
                 f"DEMO-CHK-{pos['sku']}-{pos['wh']}-{index + 1}",
                 f"盘点调整：现货调整为 {target}。演示数据：季度盘点差异",
                 balance_after=target)

        # 2) 在途到货
        for pid, wid, qty, ref in arrivals.pop(day, []):
            in_transit[(pid, wid)] -= qty
            on_hand[(pid, wid)] += qty
            move(pid, wid, "transit_received", qty, ts(day, 8, 10), ref,
                 "演示数据：采购在途到货，转入现货")

        # 3) 补货：可用 + 在途 低于再订点就下采购单（3~8 天到货）
        for pos in positions:
            key = (pos["pid"], pos["wid"])
            cutoff = starved.get(pos["sku"] + "|" + pos["wh"])
            if cutoff is not None and day >= cutoff:
                continue
            stock = on_hand[key] - reserved[key] + in_transit[key]
            if stock < pos["reorder"]:
                qty = max(pos["target"] * 2 - stock, 10)
                qty = int(round(qty / 5.0)) * 5
                lead = RNG.randint(3, 8)
                if cutoff is not None:
                    lead = min(lead, max(1, (cutoff - day).days))
                ref = f"DEMO-PO-{pos['sku']}-{pos['wh']}-{day.strftime('%Y%m%d')}"
                in_transit[key] += qty
                move(pos["pid"], pos["wid"], "transit_in", qty, ts(day, 9, 5), ref,
                     f"演示数据：采购下单，预计 {lead} 天到货")
                arrivals[day + timedelta(days=lead)].append((pos["pid"], pos["wid"], qty, ref))

        # 4) 订单
        base = 2.2 + 1.6 * (offset / max(1, DAYS - 1))       # 缓慢增长
        weekday_factor = {0: 1.0, 1: 1.0, 2: 1.05, 3: 1.0,
                          4: 1.2, 5: 1.3, 6: 0.85}[day.weekday()]
        count = max(0, int(round(RNG.gauss(base * weekday_factor, 1.1))))
        count = min(count, 8)

        for _ in range(count):
            order_seq += 1
            hour = RNG.randint(9, 21)
            minute = RNG.randint(0, 59)
            order_dt = datetime(day.year, day.month, day.day, hour, minute)
            age = (END - day).days

            if age >= 7:
                status = RNG.choices(
                    ["completed", "partially_refunded", "refunded", "cancelled"],
                    weights=[82, 10, 4, 4])[0]
            elif age >= 3:
                status = RNG.choices(
                    ["completed", "shipped", "partially_refunded", "refunded", "cancelled"],
                    weights=[50, 30, 10, 5, 5])[0]
            elif age >= 1:
                status = RNG.choices(
                    ["shipped", "paid", "pending", "completed", "cancelled"],
                    weights=[34, 30, 12, 19, 5])[0]
            else:
                status = RNG.choices(["pending", "paid", "shipped"],
                                     weights=[40, 38, 22])[0]

            # 选品：按热度加权，但优先有货的商品
            candidates = []
            weights = []
            for product in products.values():
                avail = sum(on_hand[(product["id"], p["wid"])] - reserved[(product["id"], p["wid"])]
                            for p in positions if p["sku"] == product["sku"])
                if avail <= 0:
                    continue
                candidates.append(product)
                weights.append(product["pop"])

            if not candidates:
                continue

            line_count = RNG.choices([1, 2, 3], weights=[52, 36, 12])[0]
            chosen = RNG.choices(candidates, weights=weights, k=line_count)
            unique: list[dict] = []
            for product in chosen:
                if all(item["sku"] != product["sku"] for item in unique):
                    unique.append(product)

            order_no = f"DEMO-3M-{day.strftime('%Y%m%d')}-{order_seq:04d}"
            order_items: list[dict] = []
            allocated: list[tuple] = []

            for product in unique:
                roll = RNG.random()
                if roll < 0.04:
                    qty = RNG.randint(12, 28)          # 网吧 / 政采集中采购
                elif roll < 0.16:
                    qty = RNG.randint(5, 9)
                else:
                    qty = RNG.randint(1, 3)

                # 按仓库余量分配，最多拆两个仓
                pool = sorted(
                    [(p, on_hand[(p["pid"], p["wid"])] - reserved[(p["pid"], p["wid"])])
                     for p in positions if p["sku"] == product["sku"]],
                    key=lambda pair: pair[1], reverse=True,
                )
                capacity = sum(max(0, amount) for _, amount in pool)
                if capacity <= 0:
                    continue
                qty = min(qty, capacity)
                if qty <= 0:
                    continue

                split: list[tuple[dict, int]] = []
                left = qty
                for pos, amount in pool:
                    if left <= 0:
                        break
                    take = min(left, max(0, amount))
                    if take > 0:
                        split.append((pos, take))
                        left -= take
                if left > 0:
                    qty -= left
                    split = [(pos, take) for pos, take in split]

                price = round_price(product["retail"] * RNG.uniform(0.97, 1.03))
                discount = 0
                if RNG.random() < 0.22:
                    discount = int(round(qty * price * RNG.choice([0.02, 0.03, 0.05])))
                order_items.append({
                    "product": product, "quantity": qty, "price": price,
                    "discount": discount, "alloc": split,
                })
                for pos, take in split:
                    allocated.append((pos, take))

            if not order_items:
                continue

            gross = sum(i["quantity"] * i["price"] for i in order_items)
            net_total = gross - sum(i["discount"] for i in order_items)
            returned: list[int] = [0] * len(order_items)
            refunded = 0
            if status == "partially_refunded":
                refunded = int(round(net_total * RNG.uniform(0.15, 0.55)))
                refunded = max(1, min(refunded, net_total - 1))
                idx = RNG.randrange(len(order_items))
                if order_items[idx]["quantity"] > 1:
                    returned[idx] = RNG.randint(1, order_items[idx]["quantity"] - 1)
            elif status == "refunded":
                refunded = net_total
                returned = [i["quantity"] for i in order_items]

            orders.append({
                "order_no": order_no, "status": status, "when": at(order_dt),
                "channel": RNG.choice(CHANNELS), "refunded": refunded,
                "gross": gross, "net": net_total, "order_dt": order_dt,
                "item_count": len(order_items),
            })

            # 预留与出库
            for idx, item in enumerate(order_items):
                items.append({
                    "order_no": order_no, "product": item["product"],
                    "quantity": item["quantity"], "price": item["price"],
                    "discount": item["discount"], "returned": returned[idx],
                    "alloc": item["alloc"], "status": status,
                })

            if status in RESERVED_STATUSES:
                for item in order_items:
                    for pos, take in item["alloc"]:
                        key = (pos["pid"], pos["wid"])
                        reserved[key] += take
                        move(pos["pid"], pos["wid"], "reserve", take,
                             at(order_dt), order_no,
                             f"演示数据：订单 {order_no} 预留库存")
                if status in SHIPPED_STATUSES:
                    ship_dt = order_dt + timedelta(hours=2)
                    if ship_dt.date() > END:
                        ship_dt = datetime(END.year, END.month, END.day, 22, 30)
                    for item in order_items:
                        for pos, take in item["alloc"]:
                            key = (pos["pid"], pos["wid"])
                            on_hand[key] -= take
                            reserved[key] -= take
                            move(pos["pid"], pos["wid"], "outbound", take,
                                 at(ship_dt), order_no,
                                 f"演示数据：销售订单 {order_no} 发货（{item['product']['sku']}）")
                            move(pos["pid"], pos["wid"], "release", take,
                                 at(ship_dt), order_no,
                                 "演示数据：发货时同步释放订单预留")

    # 6) 落库
    order_id_by_no: dict[str, int] = {}
    for order in orders:
        cur = conn.execute(
            """
            INSERT INTO sales_orders (order_no, channel, status, order_time, currency,
                                      refunded_amount_cents, inventory_synced, memo,
                                      created_at, updated_at)
            VALUES (?, ?, ?, ?, 'CNY', ?, 1, ?, ?, ?)
            """,
            (order["order_no"], order["channel"], order["status"], order["when"],
             order["refunded"],
             f"演示数据：{order['item_count']} 个商品行，状态 {order['status']}",
             order["when"], order["when"]),
        )
        order_id_by_no[order["order_no"]] = cur.lastrowid

    for item in items:
        product = item["product"]
        cur = conn.execute(
            """
            INSERT INTO sales_order_items (order_id, product_id, sku_snapshot,
                                           product_name_snapshot, quantity,
                                           returned_quantity, unit_price_cents,
                                           discount_cents)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (order_id_by_no[item["order_no"]], product["id"], product["sku"],
             product["name"], item["quantity"], item["returned"], item["price"],
             item["discount"]),
        )
        item_id = cur.lastrowid
        # pending / cancelled 不会预留库存，因此不写分配记录；
        # 已发货状态才把 shipped_quantity 记满，paid 只占预留、记为 0。
        if item["status"] in ("pending", "cancelled"):
            continue
        shipped_status = item["status"] in (
            "shipped", "completed", "partially_refunded", "refunded")
        for pos, take in item["alloc"]:
            shipped = take if shipped_status else 0
            conn.execute(
                """
                INSERT INTO sales_order_item_allocations
                    (order_item_id, warehouse_id, quantity, shipped_quantity)
                VALUES (?, ?, ?, ?)
                """,
                (item_id, pos["wid"], take, shipped),
            )

    for when, pid, wid, mtype, qty, balance_after, ref, note in sorted(movements, key=lambda row: row[0]):
        conn.execute(
            """
            INSERT INTO stock_movements (product_id, warehouse_id, movement_type,
                                         quantity, balance_after, reference, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pid, wid, mtype, qty, balance_after, ref, note, when),
        )

    # 7) 期末库存（含安全库存）
    last_update = ts(END, 22, 30)
    for pos in positions:
        key = (pos["pid"], pos["wid"])
        conn.execute(
            """
            INSERT INTO inventory (product_id, warehouse_id, on_hand, reserved,
                                   in_transit, safety_stock, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (pos["pid"], pos["wid"], on_hand[key], reserved[key], in_transit[key],
             max(3, int(round(pos["daily"] * 7)) + 1), last_update),
        )

    return {"orders": len(orders), "items": len(items), "movements": len(movements),
            "positions": len(positions)}


# --------------------------------------------------------------------------
# 价格数据：采购报价 + 商城页面与快照
# --------------------------------------------------------------------------
def insert_quotes(conn, products, suppliers) -> int:
    buyers = [s for code, s in suppliers.items() if s["type"] != "retailer"]
    total = 0
    for product in products.values():
        # 每个商品有一条贯穿三个月的成本趋势（内存涨价周期）
        trend = RNG.choice([-1, 1]) * RNG.uniform(0.0002, 0.0011)
        picked = RNG.sample(buyers, k=min(len(buyers), RNG.randint(3, 5)))
        for supplier in picked:
            price = product["cost"] * RNG.uniform(0.93, 1.04)
            for round_index in range(0, 7):
                day = START + timedelta(days=3 + round_index * 13)
                if day > END:
                    break
                price = price * (1 + trend * 13 + RNG.gauss(0, 0.006))
                availability = RNG.choices(
                    ["in_stock", "out_of_stock", "unknown"], weights=[86, 9, 5])[0]
                # 七成供应商报含运费价，三成单独计运费（形成两个比价口径）
                if RNG.random() < 0.85:
                    shipping_included, shipping_cents = 1, 0
                else:
                    shipping_included, shipping_cents = 0, RNG.choice([1500, 3000, 4500])
                conn.execute(
                    """
                    INSERT INTO supplier_quotes
                        (supplier_id, product_id, price_cents, currency, shipping_cents,
                         tax_cents, other_fees_cents, shipping_included, tax_included,
                         price_basis, minimum_order_quantity, available_quantity,
                         lead_time_days, availability, quote_valid_until, observed_at,
                         recorded_via, source_reference, notes, created_at)
                    VALUES (?, ?, ?, 'CNY', ?, 0, 0, ?, 1, 'DDP', ?, ?, ?, ?, ?, ?, 'manual', ?, ?, ?)
                    """,
                    (
                        supplier["id"], product["id"], int(round(price)),
                        shipping_cents, shipping_included,
                        RNG.choice([5, 10, 20, 50]), RNG.randint(50, 900),
                        RNG.choice([3, 5, 7, 10, 14]), availability,
                        (day + timedelta(days=20)).isoformat(), ts(day, 10),
                        f"DEMO-QUOTE-{supplier['code']}-{product['sku']}-{day.strftime('%Y%m%d')}",
                        "演示数据：模拟含税 DDP 采购报价，仅用于功能测试。",
                        ts(day, 10, 5),
                    ),
                )
                total += 1
    return total


def insert_listings_and_snapshots(conn, products, suppliers) -> tuple[int, int]:
    retailers = [s for code, s in suppliers.items() if s["type"] == "retailer"]
    listing_ids: list[dict] = []
    for product in products.values():
        picked = RNG.sample(retailers, k=RNG.choice([2, 3]))
        for index, retailer in enumerate(picked):
            platform = "jd" if "JD" in retailer["code"] else "taobao"
            cur = conn.execute(
                """
                INSERT INTO platform_listings
                    (supplier_id, product_id, platform_code, platform_product_id,
                     seller_sku, title, specification_text, listing_url,
                     listing_status, last_seen_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
                """,
                (
                    retailer["id"], product["id"], platform,
                    f"{'JD' if platform == 'jd' else 'TB'}{100000 + product['id'] * 17 + index}",
                    f"{product['sku']}-{platform.upper()}{index + 1}",
                    f"{product['name']}（{retailer['name']}）",
                    f"{product['category']} / 演示规格",
                    f"https://demo.example.com/{platform}/{product['sku'].lower()}-{index + 1}",
                    ts(END - timedelta(days=1), 12), ts(START - timedelta(days=10), 11),
                    ts(END - timedelta(days=1), 12),
                ),
            )
            listing_ids.append({"id": cur.lastrowid, "product": product,
                                "supplier": retailer})

    snapshots = 0
    for listing in listing_ids:
        product = listing["product"]
        price = product["retail"] * RNG.uniform(1.0, 1.09)
        # 约三分之一的页面在最后两周出现明显涨跌，用于价格异动分析
        trend_from = END - timedelta(days=RNG.randint(10, 16)) if RNG.random() < 0.34 else None
        trend_rate = RNG.choice([-1, 1]) * RNG.uniform(0.006, 0.014)
        day = START
        while day <= END:
            if trend_from and day >= trend_from:
                price *= 1 + trend_rate
            price *= 1 + RNG.gauss(0, 0.004)
            availability = RNG.choices(["in_stock", "out_of_stock"],
                                       weights=[92, 8])[0]
            conn.execute(
                """
                INSERT INTO mall_price_snapshots
                    (supplier_id, product_id, platform_listing_id, price_cents,
                     list_price_cents, currency, shipping_cents, tax_cents,
                     other_fees_cents, shipping_included, tax_included,
                     minimum_order_quantity, available_quantity, availability,
                     promotion_details, observed_at, recorded_via, source_reference,
                     notes, created_at)
                VALUES (?, ?, ?, ?, ?, 'CNY', 0, 0, 0, 1, 1, 1, ?, ?, ?, ?, 'manual', ?, ?, ?)
                """,
                (
                    listing["supplier"]["id"], product["id"], listing["id"],
                    round_price(price), round_price(price * RNG.uniform(1.08, 1.2)),
                    RNG.randint(3, 120), availability,
                    "演示促销：限时优惠" if RNG.random() < 0.12 else None,
                    ts(day, 11, 15),
                    f"DEMO-SNAP-{product['sku']}-{listing['id']}-{day.strftime('%Y%m%d')}",
                    "演示数据：页面挂牌价快照，非真实市场行情。",
                    ts(day, 11, 20),
                ),
            )
            snapshots += 1
            day += timedelta(days=3)
    return len(listing_ids), snapshots


# --------------------------------------------------------------------------
# 校验
# --------------------------------------------------------------------------
def verify(conn: sqlite3.Connection) -> list[str]:
    problems: list[str] = []

    # 1) 流水重放 == inventory
    bal: dict[tuple, list[int]] = defaultdict(lambda: [0, 0, 0])
    for row in conn.execute(
        "SELECT product_id, warehouse_id, movement_type, quantity, balance_after, created_at "
        "FROM stock_movements ORDER BY created_at, id"
    ):
        key = (row["product_id"], row["warehouse_id"])
        qty, kind = row["quantity"], row["movement_type"]
        bucket = bal[key]
        if kind == "inbound":
            bucket[0] += qty
        elif kind == "outbound":
            bucket[0] -= qty
        elif kind == "reserve":
            bucket[1] += qty
        elif kind == "release":
            bucket[1] -= qty
        elif kind == "transit_in":
            bucket[2] += qty
        elif kind == "transit_received":
            bucket[2] -= qty
            bucket[0] += qty
        elif kind == "adjustment":
            # 盘点后的现货余额单独保存，流水重放无需解析备注文本。
            if row["balance_after"] is None:
                problems.append("盘点流水缺少盘点后现货余额")
            else:
                bucket[0] = row["balance_after"]

    inventory = {(r["product_id"], r["warehouse_id"]):
                 [r["on_hand"], r["reserved"], r["in_transit"]]
                 for r in conn.execute("SELECT * FROM inventory")}
    for key, expected in inventory.items():
        actual = bal.get(key, [0, 0, 0])
        if [int(v) for v in actual] != [int(v) for v in expected]:
            problems.append(f"库存与流水不一致：{key} 流水={actual} 表={expected}")
    for key in bal:
        if key not in inventory:
            problems.append(f"有流水但无库存记录：{key}")

    # 2) 分仓数量之和 == 明细数量
    bad = conn.execute(
        """
        SELECT i.id, i.quantity, SUM(a.quantity) AS allocated
        FROM sales_order_items i
        LEFT JOIN sales_order_item_allocations a ON a.order_item_id = i.id
        WHERE EXISTS (SELECT 1 FROM sales_orders o WHERE o.id = i.order_id
                      AND o.status IN ('paid', 'shipped', 'completed',
                                       'partially_refunded', 'refunded'))
        GROUP BY i.id HAVING allocated IS NULL OR allocated != i.quantity
        """
    ).fetchall()
    for row in bad:
        problems.append(f"分配数量不符：明细 {row['id']} 需要 {row['quantity']} 实分 {row['allocated']}")

    # 3) 状态与 shipped_quantity 一致性
    bad = conn.execute(
        """
        SELECT o.order_no, o.status, a.shipped_quantity, a.quantity
        FROM sales_orders o
        JOIN sales_order_items i ON i.order_id = o.id
        JOIN sales_order_item_allocations a ON a.order_item_id = i.id
        WHERE (o.status IN ('shipped', 'completed', 'partially_refunded', 'refunded')
               AND a.shipped_quantity != a.quantity)
           OR (o.status = 'paid' AND a.shipped_quantity != 0)
        LIMIT 5
        """
    ).fetchall()
    for row in bad:
        problems.append(f"发货标记不符：{row['order_no']} {row['status']} "
                        f"shipped={row['shipped_quantity']}/{row['quantity']}")

    # 4) 约束
    checks = {
        "负库存": "SELECT COUNT(*) FROM inventory WHERE on_hand < 0",
        "预留超现货": "SELECT COUNT(*) FROM inventory WHERE reserved > on_hand",
        "退款超金额": """SELECT COUNT(*) FROM sales_orders o WHERE refunded_amount_cents >
            (SELECT COALESCE(SUM(quantity * unit_price_cents - discount_cents), 0)
             FROM sales_order_items WHERE order_id = o.id)""",
        "退货超数量": "SELECT COUNT(*) FROM sales_order_items WHERE returned_quantity > quantity",
        "未来时间订单": "SELECT COUNT(*) FROM sales_orders WHERE order_time > '2026-10-23 23:59:59'",
        "未来时间流水": "SELECT COUNT(*) FROM stock_movements WHERE created_at > '2026-10-23 23:59:59'",
        "未分配的有效订单行": """SELECT COUNT(*) FROM sales_orders o
            JOIN sales_order_items i ON i.order_id = o.id
            WHERE o.status IN ('paid','shipped','completed','partially_refunded','refunded')
              AND NOT EXISTS (SELECT 1 FROM sales_order_item_allocations a
                              WHERE a.order_item_id = i.id)""",
    }
    for name, sql in checks.items():
        count = conn.execute(sql).fetchone()[0]
        if count:
            problems.append(f"{name}：{count} 条")

    return problems


def export_csv(conn: sqlite3.Connection) -> None:
    tables = ["products", "warehouses", "inventory", "sales_orders", "sales_order_items",
              "sales_order_item_allocations", "stock_movements", "suppliers",
              "supplier_products", "supplier_quotes", "platform_listings",
              "mall_price_snapshots"]
    for table in tables:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        if not rows:
            continue
        path = OUT_DIR / f"{table}.csv"
        with path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(rows[0].keys())
            writer.writerows([tuple(row) for row in rows])


def main() -> int:
    parser = argparse.ArgumentParser(description="为 supply_v4.db 生成三个月演示数据")
    parser.add_argument("--force", action="store_true", help="清空业务表后重建")
    parser.add_argument("--db", default=str(DB_PATH), help="目标数据库路径")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        raise SystemExit(f"数据库不存在：{db_path}")

    conn = sqlite3.connect(db_path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    existing = conn.execute("SELECT COUNT(*) FROM sales_orders").fetchone()[0]
    if existing and not args.force:
        raise SystemExit(
            f"sales_orders 已有 {existing} 行，已中止。确认要清空重建请加 --force"
        )

    try:
        conn.execute("BEGIN")
        if args.force:
            reset_business_tables(conn)

        warehouses = {row["code"]: row["id"]
                      for row in conn.execute("SELECT code, id FROM warehouses")}
        missing = {"MAIN", "EAST", "WEST"} - set(warehouses)
        if missing:
            raise SystemExit(f"仓库缺失：{sorted(missing)}，请先运行 init_db.py")

        products = insert_products(conn)
        suppliers = insert_suppliers(conn)
        insert_supplier_products(conn, products, suppliers)
        stats = simulate(conn, products, warehouses)
        quotes = insert_quotes(conn, products, suppliers)
        listings, snapshots = insert_listings_and_snapshots(conn, products, suppliers)

        problems = verify(conn)
        if problems:
            conn.rollback()
            print("校验失败，已回滚：")
            for problem in problems[:20]:
                print("  -", problem)
            return 1

        conn.commit()
    finally:
        pass

    try:
        export_csv(conn)
    finally:
        conn.close()

    print(f"时间范围：{START} → {END}（{DAYS} 天）")
    print(f"商品 {len(PRODUCTS)} 个 / 供应商 {len(SUPPLIERS)} 家 / 仓位 {stats['positions']} 个")
    print(f"订单 {stats['orders']} 笔 / 明细 {stats['items']} 行 / 流水 {stats['movements']} 条")
    print(f"采购报价 {quotes} 条 / 商城页面 {listings} 个 / 价格快照 {snapshots} 条")
    print("校验通过：流水重放 = 库存表，分配数量 = 明细数量")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
