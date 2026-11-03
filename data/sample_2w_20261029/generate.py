"""临时补数脚本：给旧版 v4 库补上「近两周」缺失的 7 天（2026-10-23 ~ 10-29）。

背景
----
库里已有 2026-07-24 ~ 10-22 的演示数据，之后再无写入。而分析类功能的口径是：
- 库存预测：最近 30 个**完整自然日**（截至昨天）
- 日报：**当天**销售额
- 促销候选：最近 7 天 vs 前 7 天的成交单价
- 价格预测：最近 21 天每日商城快照（至少 5 个有效日期）
所以 10-23 起的空洞会让上述功能全部退化（日均需求被摊薄、日报为空、价格趋势断档）。

本脚本只做**数据追加**，不改任何业务代码，也不改表结构：
1. 销售订单 / 明细 / 仓库分配（每仓分配，保证预测可分仓统计）
2. 库存流水（到货、采购下单、预留、出库、盘亏），带 balance_after
3. inventory 期末快照
4. 商城价格快照：10-23 ~ 10-29 每日一轮（原库是每 3 天一轮，补齐后 7 天趋势连续）
5. 供应商报价：10-26 新增一轮，制造有涨有跌的报价变化

刻意设计的数据形态（让 Agent 有话可说）
------------------------------------
- 三个 SKU 在窗口内降价成交 → get_promotion_price_candidates 能选出促销对象
- 五个仓位停止补货 → 期末出现 1 个断货 + 4 个低于安全线
- 两个 SKU 商城价连续下行、两个连续上行 → 价格预测有方向
- 周末（10-24/10-25）销量抬升 + 两笔网吧/政采大单 → 日报有波动
- 10-29 当天有成交 → 日报不为空

用法
----
    python data/sample_2w_20261029/generate.py --dry-run   # 只打印计划
    python data/sample_2w_20261029/generate.py            # 真正写入
"""

from __future__ import annotations

import argparse
import random
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "supply_v4.db"

SEED = 20261029
# 库里 10-22 只有 2 笔订单（1 笔待支付、1 笔已取消），按成交口径净销售为 0，
# 近两周会出现一个空洞。所以窗口从 10-22 开始，先回退当天已落库的流水重建起始状态。
START = date(2026, 10, 22)
END = date(2026, 10, 29)
NOW = datetime(2026, 10, 29, 16, 30)
DAYS = (END - START).days + 1

SHIPPED_STATUSES = {"shipped", "completed", "partially_refunded", "refunded"}
RESERVED_STATUSES = {"paid", "shipped", "completed", "partially_refunded", "refunded"}

CHANNELS = ["demo_jd", "demo_jd", "demo_jd", "demo_taobao", "demo_taobao", "demo_offline", "demo_wechat"]

# 窗口内降价成交：用于让「促销候选」有真实依据（相对前一周单价下行 6%~11%）
PRICE_MULTIPLIER = {
    "DEMO-RAM-002": 0.93,
    "DEMO-SSD-001": 0.92,
    "DEMO-RAM-007": 0.88,
}

# 停止补货的仓位：制造期末低库存 / 断货（不补货，也不人为减库存，靠真实出库消耗）
STARVED = {
    ("DEMO-RAM-006", "MAIN"),
    ("DEMO-SSD-001", "MAIN"),
    ("DEMO-RAM-009", "WEST"),
}

# 计划到货（延续库里已有的在途）
ARRIVALS = [
    (date(2026, 10, 22), "DEMO-SSD-003", "MAIN", 20, 8, 10),   # 回退后需重放当天已发生的到货
    (date(2026, 10, 24), "DEMO-RAM-010", "EAST", 15, 8, 10),
    (date(2026, 10, 25), "DEMO-SSD-001", "WEST", 15, 8, 10),
    (date(2026, 10, 27), "DEMO-SSD-003", "WEST", 20, 8, 10),
]

# 强制出现的订单：(日期, SKU, 件数) —— 大单与「把最后库存卖掉」的订单
FORCED_ORDERS = [
    (date(2026, 10, 24), "DEMO-SSD-002", 10, "网吧集中采购"),
    (date(2026, 10, 26), "DEMO-RAM-003", 8, "政采批量订单"),
    (date(2026, 10, 27), "DEMO-RAM-006", 2, "清仓尾单"),
]

# 商城价格每日漂移（按 SKU），用于形成可预测的走势
PRICE_DRIFT = {
    "DEMO-SSD-002": -0.0075,
    "DEMO-RAM-003": -0.0060,
    "DEMO-RAM-008": 0.0055,
    "DEMO-SSD-004": 0.0048,
    "DEMO-RAM-001": -0.0030,
    "DEMO-SSD-003": 0.0025,
}

# 报价调整（按供应商），制造有涨有跌的一轮询价
QUOTE_TILT = {
    "DEMO-IMPORTER-01": 1.045,
    "DEMO-MAKER-01": 1.030,
    "DEMO-IMPORTER-03": 0.960,
    "DEMO-IMPORTER-04": 0.985,
    "DEMO-IMPORTER-02": 1.015,
}

RNG = random.Random(SEED)


def ts(day: date, hour: int, minute: int = 0) -> str:
    return datetime(day.year, day.month, day.day, hour, minute).strftime("%Y-%m-%d %H:%M:%S")


def at(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


# ---------------------------------------------------------------------------
# 读取当前状态
# ---------------------------------------------------------------------------
def load_state(conn: sqlite3.Connection) -> dict:
    conn.row_factory = sqlite3.Row

    products = {}
    for row in conn.execute("SELECT id, sku, name, category FROM products WHERE is_active = 1"):
        products[row["sku"]] = {"id": row["id"], "sku": row["sku"], "name": row["name"]}

    warehouses = {
        row["code"]: row["id"] for row in conn.execute("SELECT id, code FROM warehouses")
    }

    positions = []
    for row in conn.execute(
        """
        SELECT p.sku, p.id AS pid, w.code AS wh, w.id AS wid,
               i.on_hand, i.reserved, i.in_transit, i.safety_stock
        FROM inventory i
        JOIN products p ON p.id = i.product_id
        JOIN warehouses w ON w.id = i.warehouse_id
        """
    ):
        positions.append(dict(row))

    # 近 30 天各仓已发货件数 → 日均需求，用于补货点与补货量
    shipped = {
        (row["product_id"], row["warehouse_id"]): int(row["units"] or 0)
        for row in conn.execute(
            """
            SELECT i.product_id, a.warehouse_id,
                   SUM(a.shipped_quantity) AS units
            FROM sales_orders o
            JOIN sales_order_items i ON i.order_id = o.id
            JOIN sales_order_item_allocations a ON a.order_item_id = i.id
            WHERE o.status IN ('shipped','completed','partially_refunded','refunded')
              AND date(o.order_time) >= date('2026-09-22')
              AND date(o.order_time) <= date('2026-10-22')
            GROUP BY i.product_id, a.warehouse_id
            """
        )
    }

    # 近 60 天成交均价 → 作为窗口内的零售价基准
    prices = {
        row["sku"]: int(row["avg_cents"] or 0)
        for row in conn.execute(
            """
            SELECT i.sku_snapshot AS sku,
                   ROUND(SUM(i.quantity * i.unit_price_cents - i.discount_cents) * 1.0
                         / SUM(i.quantity)) AS avg_cents
            FROM sales_order_items i
            JOIN sales_orders o ON o.id = i.order_id
            WHERE o.status IN ('paid','shipped','completed','partially_refunded','refunded')
              AND date(o.order_time) >= date('2026-08-30')
            GROUP BY i.sku_snapshot
            """
        )
    }

    # 近 60 天各 SKU 销量 → 选品权重（越热销越常出现）
    popularity = {
        row["sku"]: int(row["units"] or 0)
        for row in conn.execute(
            """
            SELECT i.sku_snapshot AS sku, SUM(i.quantity) AS units
            FROM sales_order_items i
            JOIN sales_orders o ON o.id = i.order_id
            WHERE o.status IN ('paid','shipped','completed','partially_refunded','refunded')
              AND date(o.order_time) >= date('2026-08-30')
            GROUP BY i.sku_snapshot
            """
        )
    }

    for pos in positions:
        units = shipped.get((pos["pid"], pos["wid"]), 0)
        pos["daily"] = max(0.05, units / 30.0)
        pos["reorder"] = max(4, int(round(pos["daily"] * 6)) + 1)
        pos["target"] = max(8, int(round(pos["daily"] * 14)) + 4)

    # 在途对应的采购单号（沿用库里已有的 transit_in 参考号）
    transit_refs = {}
    for row in conn.execute(
        """
        SELECT m.product_id, m.warehouse_id, m.reference
        FROM stock_movements m
        WHERE m.movement_type = 'transit_in'
        ORDER BY m.created_at DESC, m.id DESC
        """
    ):
        transit_refs.setdefault((row["product_id"], row["warehouse_id"]), row["reference"])

    return {
        "products": products,
        "warehouses": warehouses,
        "positions": positions,
        "prices": prices,
        "popularity": popularity,
        "transit_refs": transit_refs,
    }


# ---------------------------------------------------------------------------
# 模拟
# ---------------------------------------------------------------------------
def simulate(conn: sqlite3.Connection, state: dict) -> dict:
    products = state["products"]
    warehouses = state["warehouses"]
    positions = state["positions"]

    on_hand = {(p["pid"], p["wid"]): int(p["on_hand"]) for p in positions}
    reserved = {(p["pid"], p["wid"]): int(p["reserved"]) for p in positions}
    in_transit = {(p["pid"], p["wid"]): int(p["in_transit"]) for p in positions}
    safety = {(p["pid"], p["wid"]): int(p["safety_stock"]) for p in positions}

    pos_by_key = {(p["sku"], p["wh"]): p for p in positions}
    positions_by_sku: dict[str, list[dict]] = defaultdict(list)
    for pos in positions:
        positions_by_sku[pos["sku"]].append(pos)

    prices = state["prices"]
    popularity = state["popularity"]

    movements: list[tuple] = []  # (when, pid, wid, type, qty, balance_after, ref, note)
    orders: list[dict] = []
    items: list[dict] = []
    allocations: list[dict] = []
    arrivals: dict[date, list] = defaultdict(list)
    order_seq = 0

    def move(pid, wid, mtype, qty, when, ref, note):
        if qty <= 0:
            return
        movements.append((when, pid, wid, mtype, qty, on_hand[(pid, wid)], ref, note))

    # 回退窗口首日已落库的现货类流水，重建当天 00:00 的库存状态。
    # 只处理会改变现货的三种类型；reserve / release 不动现货，直接删除即可由本次重放再生。
    for row in conn.execute(
        "SELECT id, product_id, warehouse_id, movement_type, quantity FROM stock_movements "
        "WHERE date(created_at) = ?",
        (START.isoformat(),),
    ).fetchall():
        key = (row["product_id"], row["warehouse_id"])
        qty = int(row["quantity"])
        if row["movement_type"] == "transit_received":
            on_hand[key] -= qty
            in_transit[key] += qty
        elif row["movement_type"] == "inbound":
            on_hand[key] -= qty
        elif row["movement_type"] == "outbound":
            on_hand[key] += qty
    conn.execute("DELETE FROM stock_movements WHERE date(created_at) = ?", (START.isoformat(),))

    # 期初在途到货计划（沿用已有采购单号）
    for day, sku, wh, qty, hour, minute in ARRIVALS:
        pos = pos_by_key[(sku, wh)]
        ref = state["transit_refs"].get((pos["pid"], pos["wid"])) or (
            f"DEMO-PO-ARRIVE-{sku}-{wh}-{day.strftime('%Y%m%d')}"
        )
        arrivals[day].append((pos, qty, ref, hour, minute))

    # ---------------- 逐日事件 ----------------
    for offset in range(DAYS):
        day = START + timedelta(days=offset)
        is_today = day == END
        events: list[tuple[datetime, str, dict]] = []

        for pos, qty, ref, hour, minute in arrivals.pop(day, []):
            events.append((datetime(day.year, day.month, day.day, hour, minute), "arrive",
                           {"pos": pos, "qty": qty, "ref": ref}))

        # 盘点：窗口内两次小额盘亏，制造账实差异的痕迹
        if day in (date(2026, 10, 25), date(2026, 10, 28)):
            events.append((datetime(day.year, day.month, day.day, 7, 50), "count", {}))

        events.append((datetime(day.year, day.month, day.day, 9, 5), "replenish", {}))

        count = {0: 5, 1: 4, 2: 6, 3: 5, 4: 4, 5: 6, 6: 3}[day.weekday()]
        if day.weekday() == 5:  # 周六
            count += 2
        if day == START:
            count = 3  # 断供刚恢复，单量偏低
        if is_today:
            count = 4
        for _ in range(count):
            hour = RNG.randint(9, 14 if is_today else 21)
            minute = RNG.randint(0, 59)
            events.append((datetime(day.year, day.month, day.day, hour, minute), "order",
                           {"forced": None}))
        for forced_day, sku, qty, memo in FORCED_ORDERS:
            if forced_day == day:
                events.append((datetime(day.year, day.month, day.day, 10, 20), "order",
                               {"forced": (sku, qty, memo)}))

        events.sort(key=lambda item: item[0])

        for moment, kind, payload in events:
            when = at(moment)
            if moment > NOW:
                continue

            if kind == "arrive":
                pos = payload["pos"]
                key = (pos["pid"], pos["wid"])
                qty = min(payload["qty"], in_transit[key]) or payload["qty"]
                in_transit[key] = max(0, in_transit[key] - qty)
                on_hand[key] += qty
                move(pos["pid"], pos["wid"], "transit_received", qty, when, payload["ref"],
                     f"演示数据：采购在途到货（{pos['sku']} / {pos['wh']}），转入现货")
                continue

            if kind == "count":
                # 盘亏：只调现货，且不能低于已预留
                candidates = [p for p in positions if on_hand[(p["pid"], p["wid"])] - reserved[(p["pid"], p["wid"])] > 3]
                for pos in RNG.sample(candidates, 1):
                    key = (pos["pid"], pos["wid"])
                    loss = RNG.randint(1, 2)
                    target = max(reserved[key], on_hand[key] - loss)
                    delta = on_hand[key] - target
                    if delta <= 0:
                        continue
                    on_hand[key] = target
                    move(pos["pid"], pos["wid"], "adjustment", delta, when,
                         f"DEMO-CHK-{pos['sku']}-{pos['wh']}-{day.strftime('%m%d')}",
                         f"盘点调整：盘亏 {delta} 件，现货调整为 {target}")
                continue

            if kind == "replenish":
                for pos in positions:
                    key = (pos["pid"], pos["wid"])
                    if (pos["sku"], pos["wh"]) in STARVED:
                        continue
                    available = on_hand[key] - reserved[key]
                    if available + in_transit[key] >= pos["reorder"]:
                        continue
                    qty = max(pos["target"] * 2 - (available + in_transit[key]), 10)
                    qty = int(round(qty / 5.0)) * 5
                    lead = RNG.randint(2, 5)
                    ref = f"DEMO-PO-{pos['sku']}-{pos['wh']}-{day.strftime('%Y%m%d')}"
                    in_transit[key] += qty
                    move(pos["pid"], pos["wid"], "transit_in", qty, when, ref,
                         f"演示数据：采购下单，预计 {lead} 天到货")
                    arrivals[day + timedelta(days=lead)].append((pos, qty, ref, 8, 10))
                continue

            # ---- 订单 ----
            order_seq += 1
            forced = payload.get("forced")
            if forced:
                chosen = [(products[forced[0]], forced[1], forced[2])]
            else:
                pool = [sku for sku in products if popularity.get(sku, 0) > 0]
                weights = [popularity.get(sku, 1) for sku in pool]
                line_count = RNG.choices([1, 2, 3], weights=[52, 36, 12])[0]
                picked = RNG.choices(pool, weights=weights, k=line_count)
                chosen = []
                for sku in dict.fromkeys(picked):
                    roll = RNG.random()
                    if roll < 0.03:
                        qty = RNG.randint(8, 14)
                    elif roll < 0.16:
                        qty = RNG.randint(4, 8)
                    else:
                        qty = RNG.randint(1, 3)
                    chosen.append((products[sku], qty, None))

            age = (END - day).days
            if age >= 7:
                status = RNG.choices(
                    ["completed", "shipped", "partially_refunded", "refunded", "cancelled"],
                    weights=[80, 6, 8, 3, 3])[0]
            elif age >= 3:
                status = RNG.choices(
                    ["completed", "shipped", "partially_refunded", "refunded", "cancelled", "paid"],
                    weights=[44, 34, 8, 4, 6, 4])[0]
            elif age >= 1:
                status = RNG.choices(
                    ["shipped", "paid", "completed", "pending", "cancelled"],
                    weights=[45, 28, 12, 10, 5])[0]
            else:
                # 当天订单不要太多未支付，否则日报看起来像"今天没生意"
                status = RNG.choices(["pending", "paid", "shipped"], weights=[15, 45, 40])[0]

            # 计划大单不该被随机成取消/整单退款，否则「大单」这条故事线就没了
            if forced and status in ("cancelled", "refunded", "partially_refunded", "pending"):
                status = "completed" if age >= 3 else "shipped"

            order_no = f"DEMO-2W-{day.strftime('%Y%m%d')}-{order_seq:04d}"
            order_items: list[dict] = []
            skipped = False

            for product, want, memo in chosen:
                sku = product["sku"]
                pool_pos = positions_by_sku.get(sku, [])
                capacity = sum(max(0, on_hand[(p["pid"], p["wid"])] - reserved[(p["pid"], p["wid"])])
                               for p in pool_pos)
                if capacity <= 0:
                    continue
                qty = min(want, capacity)
                if qty <= 0:
                    continue

                # 按可用量从大到小分配，最多拆两个仓
                ranked = sorted(
                    pool_pos,
                    key=lambda p: on_hand[(p["pid"], p["wid"])] - reserved[(p["pid"], p["wid"])],
                    reverse=True,
                )
                split: list[tuple[dict, int]] = []
                left = qty
                for pos in ranked:
                    if left <= 0 or len(split) >= 2:
                        break
                    available = on_hand[(pos["pid"], pos["wid"])] - reserved[(pos["pid"], pos["wid"])]
                    take = min(left, max(0, available))
                    if take > 0:
                        split.append((pos, take))
                        left -= take
                if left > 0:
                    qty -= left
                if qty <= 0 or not split:
                    continue

                base = prices.get(sku) or 30000
                unit = int(round(base * PRICE_MULTIPLIER.get(sku, 1.0) * RNG.uniform(0.97, 1.03)))
                unit = max(100, unit)
                discount = 0
                if RNG.random() < 0.22:
                    discount = int(round(qty * unit * RNG.choice([0.02, 0.03, 0.05])))
                order_items.append({
                    "product": product, "quantity": qty, "unit": unit,
                    "discount": discount, "alloc": split, "memo": memo,
                })

            if not order_items:
                order_seq -= 1
                continue

            gross = sum(i["quantity"] * i["unit"] for i in order_items)
            net = gross - sum(i["discount"] for i in order_items)
            returned = [0] * len(order_items)
            refunded = 0
            if status == "partially_refunded":
                refunded = max(1, min(int(round(net * RNG.uniform(0.15, 0.5))), net - 1))
                idx = RNG.randrange(len(order_items))
                if order_items[idx]["quantity"] > 1:
                    returned[idx] = RNG.randint(1, order_items[idx]["quantity"] - 1)
            elif status == "refunded":
                refunded = net
                returned = [i["quantity"] for i in order_items]

            orders.append({
                "order_no": order_no, "status": status, "when": when,
                "channel": RNG.choice(CHANNELS), "refunded": refunded,
                "memo": "演示数据：近两周补数，%d 个商品行，状态 %s" % (len(order_items), status),
            })
            for idx, item in enumerate(order_items):
                items.append({
                    "order_no": order_no, "product": item["product"],
                    "quantity": item["quantity"], "unit": item["unit"],
                    "discount": item["discount"], "returned": returned[idx],
                    "alloc": item["alloc"], "status": status,
                })

            if status not in RESERVED_STATUSES:
                continue

            for item in order_items:
                for pos, take in item["alloc"]:
                    key = (pos["pid"], pos["wid"])
                    reserved[key] += take
                    move(pos["pid"], pos["wid"], "reserve", take, when, order_no,
                         f"演示数据：订单 {order_no} 预留库存")

            if status in SHIPPED_STATUSES:
                ship_at = datetime.strptime(when, "%Y-%m-%d %H:%M:%S") + timedelta(hours=2)
                if ship_at > NOW:
                    ship_at = NOW
                for item in order_items:
                    for pos, take in item["alloc"]:
                        key = (pos["pid"], pos["wid"])
                        on_hand[key] -= take
                        reserved[key] -= take
                        move(pos["pid"], pos["wid"], "outbound", take, at(ship_at), order_no,
                             f"演示数据：订单 {order_no} 发货（{pos['sku']}）")
                        move(pos["pid"], pos["wid"], "release", take, at(ship_at), order_no,
                             "演示数据：发货时同步释放订单预留")

    # ---------------- 落库 ----------------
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
             order["refunded"], order["memo"], order["when"], order["when"]),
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
             product["name"], item["quantity"], item["returned"], item["unit"],
             item["discount"]),
        )
        item_id = cur.lastrowid
        if item["status"] in ("pending", "cancelled"):
            continue
        for pos, take in item["alloc"]:
            shipped_units = take if item["status"] in SHIPPED_STATUSES else 0
            allocations.append((item_id, pos["wid"], take, shipped_units))

    conn.executemany(
        """
        INSERT INTO sales_order_item_allocations (order_item_id, warehouse_id, quantity, shipped_quantity)
        VALUES (?, ?, ?, ?)
        """,
        allocations,
    )

    for when, pid, wid, mtype, qty, balance_after, ref, note in sorted(movements, key=lambda r: (r[0], r[3])):
        conn.execute(
            """
            INSERT INTO stock_movements (product_id, warehouse_id, movement_type,
                                         quantity, balance_after, reference, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pid, wid, mtype, qty, balance_after, ref, note, when),
        )

    stamp = at(NOW)
    for pos in positions:
        key = (pos["pid"], pos["wid"])
        conn.execute(
            """
            UPDATE inventory SET on_hand = ?, reserved = ?, in_transit = ?, updated_at = ?
            WHERE product_id = ? AND warehouse_id = ?
            """,
            (on_hand[key], reserved[key], in_transit[key], stamp, pos["pid"], pos["wid"]),
        )

    return {
        "orders": len(orders),
        "items": len(items),
        "allocations": len(allocations),
        "movements": len(movements),
        "on_hand": dict(on_hand),
        "reserved": dict(reserved),
        "in_transit": dict(in_transit),
        "safety": dict(safety),
        "positions": positions,
    }


# ---------------------------------------------------------------------------
# 商城价格快照：补齐 10-23 ~ 10-29 每日一轮
# ---------------------------------------------------------------------------
def insert_snapshots(conn: sqlite3.Connection, state: dict) -> int:
    conn.row_factory = sqlite3.Row
    listings = conn.execute(
        """
        SELECT l.id AS listing_id, l.supplier_id, l.product_id, l.platform_code,
               p.sku, s.supplier_code
        FROM platform_listings l
        JOIN products p ON p.id = l.product_id
        JOIN suppliers s ON s.id = l.supplier_id
        WHERE l.product_id IS NOT NULL
        """
    ).fetchall()

    last = {}
    for row in conn.execute(
        """
        SELECT platform_listing_id, price_cents, list_price_cents, availability,
               shipping_cents, minimum_order_quantity, observed_at
        FROM mall_price_snapshots
        WHERE platform_listing_id IS NOT NULL
          AND id IN (SELECT MAX(id) FROM mall_price_snapshots
                     WHERE platform_listing_id IS NOT NULL
                     GROUP BY platform_listing_id)
        """
    ):
        last[row["platform_listing_id"]] = dict(row)

    total = 0
    # 每日价格必须**累积**漂移，否则每天都是「基准价 + 一点扰动」，7 天下来走成一条平线
    running = {lid: dict(base) for lid, base in last.items()}
    day = START
    index = 0
    while day <= END:
        for listing in listings:
            base = running.get(listing["listing_id"])
            if not base:
                continue
            sku = listing["sku"]
            drift = PRICE_DRIFT.get(sku, 0.0)
            # 商家之间的价差随日期轻微浮动，避免三个平台价格完全同步
            noise = RNG.uniform(-0.0025, 0.0025)
            price = int(round(base["price_cents"] * (1 + drift + noise)))
            price = max(100, int(round(price / 100.0)) * 100)  # 保持整元，与原库一致
            base["price_cents"] = price

            availability = base["availability"]
            # 偶发缺货：只让个别非主力商家短时缺货
            if listing["platform_code"] == "taobao" and sku in {"DEMO-RAM-005", "DEMO-SSD-004"} and day == date(2026, 10, 26):
                availability = "out_of_stock"

            promo = None
            if sku == "DEMO-SSD-002" and day >= date(2026, 10, 27):
                promo = "限时直降 50 元"

            conn.execute(
                """
                INSERT INTO mall_price_snapshots
                    (supplier_id, product_id, platform_listing_id, price_cents,
                     list_price_cents, currency, shipping_cents, shipping_included,
                     tax_included, minimum_order_quantity, availability,
                     promotion_details, observed_at, recorded_via, source_reference)
                VALUES (?, ?, ?, ?, ?, 'CNY', ?, 1, 0, ?, ?, ?, ?, 'crawler', ?)
                """,
                (listing["supplier_id"], listing["product_id"], listing["listing_id"], price,
                 base["list_price_cents"], base["shipping_cents"],
                 base["minimum_order_quantity"], availability, promo,
                 f"{day.isoformat()} 11:{15 + (index % 20):02d}:00",
                 f"demo-2w/{listing['platform_code']}/{listing['listing_id']}"),
            )
            total += 1
            index += 1

        conn.execute(
            "UPDATE platform_listings SET last_seen_at = ? WHERE last_seen_at IS NULL OR last_seen_at < ?",
            (f"{day.isoformat()} 12:00:00", f"{day.isoformat()} 12:00:00"),
        )
        day += timedelta(days=1)

    return total


# ---------------------------------------------------------------------------
# 供应商报价：10-26 新增一轮
# ---------------------------------------------------------------------------
def insert_quotes(conn: sqlite3.Connection) -> int:
    conn.row_factory = sqlite3.Row
    base_rows = conn.execute(
        """
        SELECT q.supplier_id, q.product_id, s.supplier_code, q.price_cents,
               q.shipping_cents, q.tax_cents, q.other_fees_cents,
               q.shipping_included, q.tax_included, q.price_basis,
               q.minimum_order_quantity, q.available_quantity, q.lead_time_days,
               q.availability
        FROM supplier_quotes q
        JOIN suppliers s ON s.id = q.supplier_id
        WHERE date(q.observed_at) = '2026-10-13'
        """
    ).fetchall()

    total = 0
    for row in base_rows:
        tilt = QUOTE_TILT.get(row["supplier_code"], 1.0)
        price = int(round(row["price_cents"] * tilt * RNG.uniform(0.975, 1.025)))
        price = max(100, price)
        availability = row["availability"]
        if row["supplier_code"] == "DEMO-IMPORTER-04" and RNG.random() < 0.2:
            availability = "out_of_stock"
        conn.execute(
            """
            INSERT INTO supplier_quotes
                (supplier_id, product_id, price_cents, currency, shipping_cents, tax_cents,
                 other_fees_cents, shipping_included, tax_included, price_basis,
                 minimum_order_quantity, available_quantity, lead_time_days, availability,
                 quote_valid_until, observed_at, recorded_via, source_reference)
            VALUES (?, ?, ?, 'CNY', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-11-15', ?, 'manual', ?)
            """,
            (row["supplier_id"], row["product_id"], price, row["shipping_cents"],
             row["tax_cents"], row["other_fees_cents"], row["shipping_included"],
             row["tax_included"], row["price_basis"], row["minimum_order_quantity"],
             row["available_quantity"], row["lead_time_days"], availability,
             "2026-10-26 10:00:00", f"demo-2w/quote/{row['supplier_code']}"),
        )
        total += 1
    return total


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def verify(conn: sqlite3.Connection, result: dict) -> list[str]:
    problems: list[str] = []
    conn.row_factory = sqlite3.Row

    days = {row["d"]: row["c"] for row in conn.execute(
        "SELECT substr(order_time,1,10) d, COUNT(*) c FROM sales_orders GROUP BY d"
    )}
    for offset in range(DAYS):
        day = (START + timedelta(days=offset)).isoformat()
        if days.get(day, 0) == 0:
            problems.append(f"{day} 没有订单")

    neg = conn.execute("SELECT COUNT(*) c FROM inventory WHERE on_hand < 0 OR reserved > on_hand").fetchone()["c"]
    if neg:
        problems.append(f"{neg} 个仓位 on_hand/reserved 越界")

    # 分配合计 = 明细数量（只对已预留的订单）
    bad_alloc = conn.execute(
        """
        SELECT COUNT(*) c FROM (
            SELECT i.id, i.quantity, COALESCE(SUM(a.quantity), 0) AS alloc
            FROM sales_order_items i
            JOIN sales_orders o ON o.id = i.order_id
            LEFT JOIN sales_order_item_allocations a ON a.order_item_id = i.id
            WHERE o.status NOT IN ('pending', 'cancelled')
              AND o.order_no LIKE 'DEMO-2W-%'
            GROUP BY i.id
            HAVING alloc <> i.quantity
        )
        """
    ).fetchone()["c"]
    if bad_alloc:
        problems.append(f"{bad_alloc} 条明细的仓库分配数量与订单数量不一致")

    future = conn.execute(
        "SELECT COUNT(*) c FROM (SELECT created_at FROM stock_movements "
        "UNION ALL SELECT order_time FROM sales_orders) WHERE created_at > '2026-10-29 16:30:00'"
    ).fetchone()["c"]
    if future:
        problems.append(f"{future} 条记录的时间超过当前时刻")

    # 新流水余额与 inventory 期末值一致
    mismatch = 0
    for pos in result["positions"]:
        row = conn.execute(
            """
            SELECT balance_after FROM stock_movements
            WHERE product_id = ? AND warehouse_id = ? AND created_at >= '2026-10-23'
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (pos["pid"], pos["wid"]),
        ).fetchone()
        current = conn.execute(
            "SELECT on_hand FROM inventory WHERE product_id = ? AND warehouse_id = ?",
            (pos["pid"], pos["wid"]),
        ).fetchone()["on_hand"]
        if row and row["balance_after"] is not None and row["balance_after"] != current:
            mismatch += 1
    if mismatch:
        problems.append(f"{mismatch} 个仓位的最后一条新流水余额与 inventory 不一致")

    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"数据库不存在：{DB_PATH}")
        return 1

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA busy_timeout = 8000")
    conn.execute("PRAGMA foreign_keys = ON")

    state = load_state(conn)
    print(f"目标库：{DB_PATH}")
    print(f"窗口：{START} ~ {END}（{DAYS} 天）")
    print(f"仓位 {len(state['positions'])} 个，商品 {len(state['products'])} 个\n")

    if args.dry_run:
        print("--dry-run：只读预览，不写库")
        conn.close()
        return 0

    try:
        result = simulate(conn, state)
        snapshots = insert_snapshots(conn, state)
        quotes = insert_quotes(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    problems = verify(conn, result)
    print("写入完成：")
    print(f"  订单      {result['orders']} 单")
    print(f"  明细      {result['items']} 行")
    print(f"  仓库分配  {result['allocations']} 条")
    print(f"  库存流水  {result['movements']} 条")
    print(f"  价格快照  {snapshots} 条")
    print(f"  供应商报价 {quotes} 条")

    print("\n期末库存（低于安全线标 *）：")
    for pos in sorted(result["positions"], key=lambda p: p["sku"]):
        key = (pos["pid"], pos["wid"])
        available = result["on_hand"][key] - result["reserved"][key]
        flag = " *" if available < result["safety"][key] else ""
        print(f"  {pos['sku']:14s} {pos['wh']:5s} 现货{result['on_hand'][key]:4d} "
              f"预留{result['reserved'][key]:3d} 在途{result['in_transit'][key]:4d} "
              f"可用{available:4d} 安全{result['safety'][key]:3d}{flag}")

    if problems:
        print("\n校验发现问题：")
        for item in problems:
            print("  -", item)
        conn.close()
        return 2

    print("\n校验通过：每日都有订单、无负库存、分配与明细一致、无未来时间戳")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
