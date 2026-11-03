# 邮件能力接入方案（AgentRpa邮件系统 → 供货应用Agent）

> 目标：把 **低库存预警** 与 **优惠推送给潜在客户** 的邮件发送，接到同级目录的 `AgentRpa邮件系统` 上。
> 本文只做设计与盘点，**未改动 AgentRpa 的任何代码**。

---

## 一、结论先说

**推荐「事件出站表 + 任务接口 + RPA 执行器」三段式，分三阶段落地。**

- 供货端只负责：**算出该发什么、发给谁**，写进本地 `mail_outbox` 表；
- AgentRpa 负责：**收单 → 审批 → 调 RPA 发送 → 回写结果**；
- RPA 负责：打开 QQ 邮箱网页把信发出去（它已经在跑，能发）。

关键判断：**AgentRpa 现在「能发单封」，但「不能接外部系统的批量任务」**。
它缺的不是发送能力，而是**执行器**（审批通过后没人去发）和**外部收件人模型**（表结构只允许内部员工）。
这两点决定了必须分阶段：先打通链路，再补正规队列。

---

## 二、AgentRpa 现状盘点

| 模块 | 位置 | 完成度 | 能复用什么 |
| --- | --- | --- | --- |
| 邮件发送（RPA） | `robot/mail.robot` + `resources/*.resource` | ✅ 可用 | 发送 / 存草稿 / 读草稿 / 定时发送，8 个 Task |
| 发送工具层 | `agent/agentTools.py` | ✅ 可用 | `send_mail` / `schedule_mail` / `save_mail_as_draft` / `get_all_drafts` |
| 对话 Agent | `agent/agentConfig.py` + `api_server.py` | ✅ 可用 | 自然语言转邮件任务，工具调用强制人工审批 |
| 通讯录 MCP | `agent/MCPServer.py` + `MCPTools.py` | ✅ 可用 | 按部门/关键字查**内部员工**邮箱（数据权限过滤） |
| 任务与审批 | `MailTaskController` / `MailTaskServiceImpl` / `mail_task.sql` | ⚠️ **半成品** | 建单 → 审批 → 拒绝，状态机只到 `APPROVED` |
| 任务执行 | —— | ❌ **没有** | 审批通过后没有任何代码去调 RPA |
| 前端 | `views/mail/{task,directory,assistant}` | ✅ 页面在 | 任务列表、通讯录、对话助手 |
| 外部收件人 | `mail_task_recipient.user_id NOT NULL` | ❌ **不支持** | 只认若依 `sys_user`，写不进"潜在客户" |

### 三个必须知道的实现细节

1. **发送是同步阻塞的**：`send_mail` 内部 `subprocess.run(robot ...)`，一封跑完才返回。
2. **必须有桌面和登录态**：`browser.resource` 里 `headless=false`、`channel=msedge`、`userDataDir=runtime/browser-profile/{账号}`，
   走 QQ 邮箱「快捷登录」（依赖此前已登录过的浏览器 profile）。**没有桌面会话 / 登录态过期就发不出去。**
3. **正文只能是纯文本**：`Fill Text` 往 `div[aria-label="输入正文"]` 里写字符串，
   不支持 HTML。图片和附件在 robot 层支持，但 `write_json` 把 `IMAGE_PATH` / `ATTACHMENTS_PATH` 写死成空数组，
   **工具层发不了附件**。

---

## 三、两个用途的差异（决定了要不要分开设计）

| | 低库存预警 | 优惠推送 |
| --- | --- | --- |
| 收件人 | **内部**（老板、采购） | **外部**（潜在客户） |
| 收件人来源 | 供货端 `users` + `notification_subscriptions` | 供货端需要新建 `customers` 表 |
| 频次 | 每天 1 次汇总 | 按活动，一批几十封 |
| 是否要审批 | 可免审（内部提醒） | **必须人工审批**（对外营销） |
| 失败容忍度 | 高（微信端还有一条通道） | 低（客户名单不能泄露、不能重复骚扰） |
| 现有基础 | ✅ 订阅表里已有 `email` 渠道和 `low_stock_alert` 类型，**只是没有实现** | ❌ v4 没有客户表和活动表 |

**结论：两条链路共用同一套出站表和发送接口，但审批策略、收件人来源、限速策略不同。**

---

## 四、目标架构

```
┌───────────────────── 供货应用Agent（FastAPI + SQLite） ─────────────────────┐
│  inventory_alert_scan 任务（已有）        promotions 选品（待建）            │
│            │                                      │                        │
│            └──────────► mail_outbox（新建）◄───────┘                        │
│                          │ 幂等键 / 状态机 / 重试                            │
│                          ▼                                                 │
│                  mail_client（新建，httpx）                                  │
└──────────────────────────┼─────────────────────────────────────────────────┘
                           │ POST /integration/mail/tasks  (X-Integration-Key)
                           ▼
┌───────────────────── AgentRpa邮件系统 ─────────────────────────────────────┐
│  RuoYi 8080：MailTask(PENDING) ──审批──► APPROVED                          │
│                                          │                                 │
│                    mail_task_executor（新增）：轮询/触发                    │
│                                          ▼                                 │
│                    调 robot --test "Send Mail Task"（串行，桌面 Edge）      │
│                                          ▼                                 │
│                    SENT / FAILED + execute_message ──回写──► 供货端 outbox │
└────────────────────────────────────────────────────────────────────────────┘
```

**为什么把 AgentRpa 放在中间而不是供货端直接调 RPA：**

- 审批留痕在它那边（`mail_task` 有 creator / approver / 时间 / 拒绝原因）；
- 发送失败的原因（Robot 的 `output.xml` 解析）它已经实现；
- 将来换成 SMTP 或企业邮箱 API，只改 AgentRpa 一侧，供货端不动。

---

## 五、接口契约

### 5.1 建单（供货端 → AgentRpa，新增）

```http
POST /integration/mail/tasks
X-Integration-Key: <共享密钥，写在两侧 .env>
Content-Type: application/json
```

```json
{
  "source": "supply-agent",
  "biz_type": "low_stock_alert",
  "idempotency_key": "supply:low_stock:2026-10-26",
  "subject": "【库存预警】3 个仓位低于安全线（2026-10-26）",
  "body": "纯文本正文，不传 HTML",
  "send_mode": "separate",
  "recipients": [
    {"email": "buyer@example.com", "name": "采购-小张", "type": "TO"},
    {"email": "boss@example.com", "name": "老板", "type": "CC"}
  ],
  "links": [{"name": "打开库存看板", "url": "http://127.0.0.1:8014"}],
  "callback_url": "http://127.0.0.1:8014/integration/mail/callback"
}
```

应答：

```json
{"task_id": 1024, "status": "PENDING"}
```

- `idempotency_key` 唯一索引，重复提交返回同一个 `task_id`（RPA 不能重复发信）；
- `biz_type` 决定审批策略：`low_stock_alert` 可自动批，`promotion` 必须人工批。

### 5.2 回执（AgentRpa → 供货端，二选一）

- **回调**：`POST {callback_url}`，body `{"task_id":1024,"status":"SENT","message":"...","sent_at":"..."}`；
- **轮询兜底**：`GET /integration/mail/tasks/{task_id}`（RPA 回调不可靠时用）。

### 5.3 供货端 outbox 状态机

```
queued ──submit──► submitted ──PENDING/APPROVED──► sending ──► sent
   │                    │                                        │
   └──submit 失败───────┴──► failed（可重试，attempts+1，上限 3）
```

---

## 六、供货端要补的东西

### 6.1 低库存预警（改动小，能立刻见效）

现有基础已经有一大半：

- `services/scheduler.py` 的 `inventory_alert_scan` 任务已经在跑；
- `_new_or_worsened_low_stock_items()` 已经做了**增量判断**（只报新增或加重的仓位），天然防重复轰炸；
- `notification_subscriptions` 表里 **`channel='email'` 和 `notification_type='low_stock_alert'` 已经定义好**，
  `list_notification_recipients("email", "low_stock_alert")` 能直接拿到"有邮箱 + 订阅了 + 有库存读权限"的人。

所以只需要：

1. 新增 `services/mail_delivery.py`：把 `_render_low_stock_notification()` 的 Markdown 改写成**纯文本**（RPA 只吃纯文本）；
2. 在 `run_job("inventory_alert_scan")` 里，微信推送之后追加一次邮件投递；
3. 幂等键 `supply:low_stock:{日期}` —— **一天最多一封**，即使扫描每 10 分钟跑一次；
4. 没有订阅人时记 `skipped`，不发空信。

> 注意：现有告警文案是 Markdown 表格（`| SKU | 商品 | ... |`），在纯文本邮件里会很难看。
> 建议改成每行一条：`广州仓 / DEMO-SSD-001 / 可用 0 / 安全线 5`。

### 6.2 优惠推送（要新建两张表）

v4 里没有客户，也没有活动。最小模型：

```sql
CREATE TABLE customers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT,
    company       TEXT,
    tags          TEXT,                             -- 逗号分隔：行业/区域/偏好
    source        TEXT NOT NULL DEFAULT 'manual',   -- manual/import/order
    consent       INTEGER NOT NULL DEFAULT 0,       -- 是否同意接收营销邮件
    status        TEXT NOT NULL DEFAULT 'active',   -- active/unsubscribed/bounced
    last_contacted_at TEXT,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX ux_customers_email ON customers(email)
    WHERE email IS NOT NULL AND email <> '';

CREATE TABLE promotions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    subject       TEXT NOT NULL,
    body_text     TEXT NOT NULL,                    -- 纯文本，给 RPA 用
    items_json    TEXT NOT NULL DEFAULT '[]',       -- sku / 我方价 / 竞品最低 / 优势%
    audience_json TEXT NOT NULL DEFAULT '[]',       -- customer id 列表
    threshold_pct REAL NOT NULL DEFAULT 8.0,
    status        TEXT NOT NULL DEFAULT 'draft',    -- draft/approved/sending/sent/failed
    created_by    TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    approved_by   TEXT, approved_at TEXT, sent_at TEXT,
    remote_task_ids TEXT NOT NULL DEFAULT '[]',     -- AgentRpa 任务号
    stats_json    TEXT NOT NULL DEFAULT '{}'
);
```

外加通用的 `mail_outbox`：

```sql
CREATE TABLE mail_outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    business_type   TEXT NOT NULL,          -- low_stock_alert / promotion
    business_id     TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    subject         TEXT NOT NULL,
    body_text       TEXT NOT NULL,
    recipients_json TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'queued',
    remote_task_id  INTEGER,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    submitted_at    TEXT, finished_at TEXT,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```

### 6.3 「我方价」这个坑要先定口径

优惠推送的前提是「我们比别家便宜」，但 v4 的 `platform_listings` 里**全是零售店的页面，没有自营页**
（v3 有 `is_own_store`，v4 去掉了）。可选三种口径：

| 口径 | 来源 | 精度 | 代价 |
| --- | --- | --- | --- |
| A. 最近成交价 | `sales_order_items.unit_price_cents` 近 30 天中位数 | 中（含折扣、批量单） | 零成本，现在就能跑 |
| B. 自营页面 | 给 `platform_listings` 加 `is_own_store`，维护几条自营页快照 | 高 | 要加字段 + 手工维护 |
| C. 报价成本 + 目标毛利 | `supplier_quotes` 最低价 × (1+目标毛利) | 低（是"应卖价"不是"在卖价"） | 零成本，但营销话术站不住 |

**建议先 A，同时把 B 的字段补上**（和我在数据 README 里提的第 2 条不足是同一件事）。

---

## 七、分三阶段落地

| 阶段 | 做什么 | 改谁 | 验收标准 |
| --- | --- | --- | --- |
| **P0 打通** | 供货端 `mail_outbox` + 同机直接调 `robot`（跳过 Java） | 只改供货端 | 一封低库存邮件真的发到 QQ 邮箱，`outbox` 记 `sent` |
| **P1 正规化** | AgentRpa 加集成端点 + 执行器 + 外部收件人字段；供货端改成调接口 + 收回调 | 两侧都改 | 审批页点「通过」后自动发出；失败有原因、可重试；重复提交不重发 |
| **P2 营销** | 供货端客户表 + 活动表 + 审批页 + 退订 | 只改供货端 | 选品 → 草稿 → 审批 → 逐封发送 → 每封有结果；退订的人不再收到 |

**P0 为什么值得先做**：它能在一天内回答"这台机器上 QQ 邮箱的登录态到底还能不能用"。
如果 P0 跑不通，P1/P2 做得再正规也没用。

### P1 需要 AgentRpa 侧做的改动（本次不做，列清单）

1. `mail_task` 加列：`source` / `biz_type` / `idempotency_key`(unique) / `send_mode` / `callback_url`；
2. `mail_task_recipient.user_id` 改为可空，加 `source`（internal/external），否则外部客户写不进去；
3. 状态机补 `SENDING` / `SENT` / `FAILED`（现在只到 `APPROVED`）；
4. 新增 `MailTaskExecutor`：查 `APPROVED` 任务 → 复用 `agentTools.write_json` + `subprocess` 调 robot → 回写状态；
   触发方式用若依自带的 Quartz（`sys_job`）每 30 秒扫一次，比新起进程省事；
5. 新增 `/integration/mail/**` 控制器，用共享密钥（`X-Integration-Key`）而不是若依用户 Token；
6. 全局串行锁（同一 QQ 账号同一时刻只能跑一个 RPA 任务，`userDataDir` 会互相踩）。

---

## 八、风险与硬约束（决定这套方案能走多远）

| 风险 | 说明 | 缓解 |
| --- | --- | --- |
| **必须有桌面会话** | `headless=false` + msedge，服务器/无头环境发不出去 | 部署在有人值守的 Windows 机器，或改 `headless=true` 并承担 QQ 风控风险 |
| **登录态会过期** | 快捷登录依赖 profile，QQ 掉登录就整批失败 | 失败信息回传 + 每天早上探活一封自测信 |
| **页面改版就坏** | 全是 CSS 选择器定位 | 选择器集中管理（已在资源文件里），坏了只改一处 |
| **串行且慢** | 一封 20~40 秒，50 封≈半小时 | 分批（单批 ≤ 50）、夜间窗口、失败重排 |
| **QQ 频率风控** | 短时间大量发信容易被限 | 逐封发送 + 间隔 ≥ 30 秒，日上限可配置 |
| **纯文本** | 无 HTML 排版、无图片（工具层不支持附件） | 用纯文本 + `LINKS` 插链接；要图得先改 AgentRpa 的 `write_json` |
| **对外营销合规** | 需可证明"同意接收"，需支持退订 | `consent` 字段 + 退订链接 + 频次上限，缺一不发 |

---

## 九、需要你拍板的四件事

1. **发件通道**：继续用这台机器上的 QQ 邮箱 RPA，还是另外申请企业邮箱 SMTP 走后端直发？
   （RPA 的优点是复用已登录浏览器、不落密码；缺点是离不开桌面、慢、脆。SMTP 稳定但需要授权码。）
2. **低库存邮件要不要审批**？内部提醒建议免审，否则半夜的告警要等到早上点通过才发。
3. **「我方价」用哪个口径**（第四节 6.3）？影响选品结果是否可信。
4. **AgentRpa 和供货端是否同机部署**？RPA 必须和 Edge、登录态同一台机器，跨机就只能走 P1 的接口。

---

## 十、我建议的第一步

先做 **P0 的最小闭环**，只碰供货端：

1. 建 `mail_outbox` 表（含幂等键）；
2. 把低库存扫描的产物压成纯文本，写入 outbox；
3. 写一个 `scripts/mail_probe.py`：拿 outbox 里最新一条，调
   `python -m robot --test "Send Mail Task" --variablefile task.json robot/mail.robot`
   发到自己邮箱，验证登录态和选择器还有效。

这一步跑通，再谈审批、客户表、活动页——顺序反了会白做。
