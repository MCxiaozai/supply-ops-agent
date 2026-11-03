# 三个月演示数据（supply_v4.db）

为 `data/supply_v4.db`（当前 v5 schema）生成的一套完整业务数据，覆盖 **2026-07-24 → 2026-10-22（91 天）**。
写入的是旧版应用实际使用的库，`warehouses` / `users` / `app_meta` 原样保留。

## 数据规模

| 表 | 行数 | 说明 |
| --- | ---: | --- |
| products | 16 | 12 个内存条 + 4 个固态硬盘 |
| warehouses | 3 | MAIN / EAST / WEST（原有，未改） |
| inventory | 30 | 16 个商品铺 30 个仓位，含安全库存 |
| sales_orders | 281 | 订单号 `DEMO-3M-YYYYMMDD-NNNN` |
| sales_order_items | 436 | |
| sales_order_item_allocations | 422 | **已补齐**：v4 的按仓预测依赖这张表 |
| stock_movements | 1423 | 预留 422 / 释放 420 / 出库 420 / 在途入 65 / 到货 62 / 期初 30 / 盘点 4 |
| suppliers | 8 | 3 家商城卖家 + 4 家进口批发 + 1 家原厂 |
| supplier_products | 63 | 可采购来源 |
| supplier_quotes | 434 | 每商品 3~5 家、每两周一轮，含税 DDP |
| platform_listings | 41 | 京东 / 淘宝店铺页面 |
| mall_price_snapshots | 1271 | 每页每 3 天一个快照 |

## 经营指标

| 月份 | 订单 | 出库件数 | 净额 | 客单价 |
| --- | ---: | ---: | ---: | ---: |
| 2026-07（8 天） | 17 | 85 | ¥59,051 | ¥3,474 |
| 2026-08 | 85 | 373 | ¥185,393 | ¥2,181 |
| 2026-09 | 89 | 333 | ¥190,651 | ¥2,142 |
| 2026-10（22 天） | 73 | 312 | ¥175,824 | ¥2,409 |

- 期末现货 327 件 / 预留 3 件 / 在途 50 件，季度周转约 3.4 次；
- 售价与最低采购价对比，毛利率 20%~27%；
- 订单状态：completed 217 / partially_refunded 29 / cancelled 14 / shipped 8 / refunded 8 / pending 3 / paid 2。

## 刻意做出来的几种状态

| 形态 | 例子 | 用途 |
| --- | --- | --- |
| 断货 | `DEMO-SSD-001` MAIN、`DEMO-SSD-003` WEST 可用 0 | 低库存预警、预测 urgent |
| 告急（有货但低于安全线） | `DEMO-RAM-006` MAIN 可用 2 / 安全线 4 | 低库存预警的中度形态 |
| 已断货但有在途 | `DEMO-RAM-002` MAIN 可用 2、在途 20 | 采购在途的展示口径 |
| 在途未到 | 期末在途 50 件 | `transit_in` / `transit_received` 两条流水 |
| 盘点差异 | 4 条 adjustment | 盘点流水与备注格式 |
| 部分退款 / 全额退款 | 29 + 8 笔 | 退款金额与退货数量约束 |
| 未发货 | pending 3 / paid 2 | 预留占用、不扣现货 |

按仓预测（30 天窗口 / 14 天展望）：**风险项 8 个**（urgent 4、watch 4），
数据缺口 0（所有有效订单都有分仓归属）。

## 怎么重建 / 回滚

```powershell
# 重建（清空业务表，保留仓库与账号）
.\.venv\Scripts\python.exe data\sample_3m_v4\generate.py --force

# 不加 --force 时：库里已有订单会直接中止，防止误清
.\.venv\Scripts\python.exe data\sample_3m_v4\generate.py
```

- 随机种子固定 `20261023`，重复执行结果一致；
- 生成前已备份：`data/supply_v4.db.bak-20261023-1818`；
- 生成器自带三重校验，任何一条不过都会**整体回滚**：
  1. `stock_movements` 按时间重放 == `inventory` 表；
  2. `SUM(allocations.quantity)` == 明细数量；
  3. 退款不超金额、退货不超数量、无负库存、无未来时间、有效订单必须有分仓归属。

## 写库时必须知道的 v5 语义

1. **仓库是外键**：`inventory` / `allocations` / `stock_movements` 存 `warehouse_id`，不是 `warehouse_code`；
2. **金额统一用「分」**：`price_cents`、`unit_price_cents`、`refunded_amount_cents`；v3 的 `price_amount TEXT` 已废弃；
3. **安全库存按行**：`inventory.safety_stock`，低库存判定是 `on_hand - reserved <= safety_stock`，
   没有全局阈值（传 `threshold` 才是覆盖模式）；
4. **预留只发生在特定状态**：创建订单时只有 `paid/shipped/completed/partially_refunded/refunded` 会 `_reserve_order_item`，
   `pending` 与 `cancelled` 不占库存、也就不写分配记录；
5. **发货 = 出库 + 释放预留两条流水**：`_ship_order` 会同时写 `outbound` 和 `release`，并把 `shipped_quantity` 记满；
6. **盘点流水的 `quantity` 是差额绝对值**，`balance_after` 独立记录盘点后的现货数；备注仅用于阅读说明。

## 其他结构注意事项

1. **`mall_price_snapshots` 无法区分「自营价」和「他店价」。**
   旧版结构有 `is_own_store`，当前结构尚未补回。要判断「我方是否更便宜」只能靠 `supplier_type` 或供应商编码约定，
   数据层面没有硬保证。建议加 `is_own_store INTEGER`（或 `price_role`）。

2. **`products` 的规格字段是内存专用。**
   `ddr_generation / speed_mts / module_count / module_type / ecc / registered` 对固态硬盘只能留空。
   本次 SSD 用了 `capacity_gb + form_factor` 填，其余 NULL。建议改成 `spec_json` 或独立的规格属性表，
   否则每加一个品类就要加一批列。

3. **没有成本字段。**
   `products` 无成本字段，毛利率只能拿「最新报价」近似。报价一断（供应商停报），毛利就算不出来。
   建议加 `standard_cost_cents`（移动平均或最近采购价）并在入库时更新。

4. **报价没有「失效 / 被替代」标记。**
   同一供应商的历史报价全部保留，只能靠 `observed_at` 取最新。一旦补录了一条旧日期的报价，
   最新价就会被旧价覆盖。建议加 `superseded_by` 或 `is_current`。

5. **缺客户与营销侧的表。**
   想做「按价格优势给潜在客户发优惠邮件」，当前结构里没有 `customers` / `promotions`，
   目前只能对内部人员报表。若要保留这个功能，需要补表。

## 文件

- `generate.py` —— 生成器（纯 SQL 写入，不依赖应用代码，可离线重跑）
- `*.csv` —— 12 张业务表的完整导出，便于 Excel 核对或做 diff
