# 供货业务数据库与只读查询 API

项目使用 SQLite，当前规范化结构保存在项目目录下的 `data/supply_v4.db`；旧版 `data/supply.db` 不会自动迁移或覆盖。路径按项目位置计算，不依赖某台电脑的用户目录或绝对路径。应用启动时会自动创建数据库表；也可以手动运行 `python init_db.py` 初始化。

## 数据结构

代码按职责放在 `app` 下：`api.py` 定义 HTTP 接口，`services/` 放商品、库存、订单和报表业务逻辑，`storage/` 放 SQLite 连接及表结构。日报与低库存检查封装在 `services/reporting.py`，只生成结果，不负责 Agent 决策、定时或消息发送。`database.py` 是兼容入口，旧脚本仍可通过原导入路径访问数据库功能。

- `products`：统一商品目录。内存条的品牌、厂商型号、容量、DDR 代数、传输速率、套条数量、模组类型、ECC、寄存式属性、外形规格和电压分别存储。
- `warehouses`：仓库主档；库存、库存流水和销售分仓通过 `warehouse_id` 外键关联，接口仍使用仓库编码输入和展示。
- `inventory`：按商品和仓库记录现货、预留、在途及 `safety_stock` 警戒线；可用库存定义为 `on_hand - reserved`，在途库存不计入当前可用量。警戒线为 `0` 表示该仓位未启用预警。
- `stock_movements`：记录入库、出库、预留、释放和盘点调整的流水；盘点流水单独保存盘点后的现货余额 `balance_after`。
- `suppliers`：商家基本资料，并区分普通供应商、零售商、进口商、制造商和其他类型。
- `supplier_products`：供应商商品映射及币种、交期和起订量；每次价格变化只记入报价历史表。
- `platform_listings`：一个商家在一个平台上的具体商品页面；可关联 `products` 中的统一 SKU，也可先不匹配。页面标题、链接、页面规格和上下架状态存于此表，价格历史不存于此表。
- `supplier_quotes`：供应商采购报价历史；`mall_price_snapshots`：商城零售价格历史。两类记录独立保存，金额及运费、税费等均以整数分存储，接口返回两位小数的元金额。
- `sales_orders`、`sales_order_items` 和 `sales_order_item_allocations`：销售订单、商品明细及仓库分配，保留商品名称和 SKU 快照；金额以整数分存储，接口以人民币元展示。

所有商品通过内部 `sku` 关联。推荐将单条内存条与套条视为不同商品，并用 `module_count` 分别记录套条数量，例如两条 16GB 组成的套条记录为 `capacity_gb=16`、`module_count=2`，名称可以写成“32GB 套条（2x16GB）”。`capacity_gb` 表示单根容量，避免把套装总容量与单根容量混淆。

## 在新电脑上启动

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python init_db.py
uvicorn app.api:app --host 127.0.0.1 --port 9000
```

macOS/Linux 激活虚拟环境时使用 `source .venv/bin/activate`，其余命令相同。请从项目根目录运行命令。

迁移代码时复制整个项目目录即可；不要复制 `.venv`，在新电脑上按上面的步骤重新安装依赖。`.env` 和数据库文件属于本机配置与数据，默认不会纳入 Git。若需要迁移已有业务数据，在停止服务后单独复制当前配置的数据库文件（默认 `data/supply_v4.db`）到新电脑项目的 `data` 目录；若只迁移代码，运行初始化脚本会在新电脑自动创建空数据库。

接口文档地址：`http://127.0.0.1:9000/docs`。

轻量本地操作页面：`http://127.0.0.1:9000/ui/`。页面导航、数据加载与写入表单按账号的模块权限显示；外部用户登录后进入 Agent 页面。前端使用原生 HTML/CSS/JavaScript，不需要额外安装或构建前端依赖。

业务 Agent 页面：`http://127.0.0.1:9000/agent`。页面采用三栏布局：左侧会话记录、中间聊天区、右侧用户保存的可复用流程和本会话查询记录。某条助手回答实际调用过只读查询工具时，可点击回答下方的“保存为可复用流程”，设置名称和目标；系统从该回答记录真实工具步骤。保存后，用户可直接说“执行流程名”，Agent 会把该流程作为动态工具调用；也可展开右侧流程卡片并点击“执行流程”。运行时只开放该流程记录过的只读查询工具，并根据本轮请求补充商品、日期等参数。流程与会话保存在 SQLite 中，迁移配置的 SQLite 数据库文件时会一起迁移。Agent 不提供修改业务数据的能力。Agent 使用 OpenAI 兼容的 Chat Completions 服务，在项目根目录 `.env` 中配置 `AGENT_LLM_BASE_URL`、`AGENT_LLM_API_KEY` 和 `AGENT_MODEL` 后重启服务；密钥不会发送到浏览器。未配置模型时页面仍可打开，但无法生成回答。若业务 API 不在本机 9000 端口，可配置 `SUPPLY_API_BASE_URL`。

用户档案管理页面：`http://127.0.0.1:9000/user-management`。管理员登录后可新增、查看、编辑、停用/启用用户，重置密码，并维护角色、企业微信成员 ID、邮箱、备注，以及逐用户的业务模块读取/写入权限。未设置逐用户权限时继承角色默认权限；写入自动包含读取。管理员始终拥有全部权限。密码使用加盐 scrypt 哈希保存，查询接口不会返回密码摘要。

登录页面：`http://127.0.0.1:9000/login`。用户账号由管理员维护；系统使用七天有效的 HttpOnly Cookie 登录，数据库仅保存随机令牌摘要。首次没有任何用户时，登录页面会引导创建首个管理员，需要提供 `.env` 中的 `SUPPLY_ADMIN_TOKEN`。会话和可复用流程按登录用户隔离；会话和流程归属由当前数据库中的用户关联决定。角色提供默认权限：管理员全权，普通用户读取内部模块，外部用户读取商品档案和商城零售价格；管理员可在用户编辑窗口为单个账号调整各业务模块的读取和写入权限。Agent 工具会按该账号权限过滤，业务 API 会再次检查权限。HTTPS 部署时应将 `AUTH_COOKIE_SECURE` 设为 `true`；本机 HTTP 测试保持 `false`。

企业微信智能机器人（单人测试）：在 `.env` 配置 `WECHAT_BOT_ID`、`WECHAT_BOT_SECRET` 和唯一允许使用的 `WECHAT_BOT_ALLOWED_USER_ID`，然后重启服务。此接口使用企业微信智能机器人 WebSocket 长连接，无需公网回调地址；仅接受私聊文本，其他成员和群聊会被拒绝。成员 `userid` 来自每条消息回调的 `body.from.userid`；还需在用户管理中将该 userid 绑定到启用的系统账号，Bot 才能调用 Agent。Bot 使用绑定账号的角色权限，其会话归属该用户。网页端保留 Markdown、图表和流式状态；Bot 使用纯文本回答，自动把表格和图表转成短列表，并按 `WECHAT_BOT_MAX_MESSAGE_BYTES`（默认 20000 字节）限制单条回复，超长时尽量按行保留并说明后续内容已省略。`GET /agent/wechat-bot/status` 可查看是否配置及连接状态，不返回密钥或 userid。

本机 RPA 邮件：Robot Framework 流程复制在 `app/integrations/rpa_mail`，常驻 MCP 服务默认监听 `http://127.0.0.1:9010/mcp`。启动供货 API 和 RPA MCP 时分别使用两个终端：

```powershell
# 终端一：启动供货 API
uvicorn app.api:app --host 127.0.0.1 --port 9000

# 终端二：启动常驻邮件 MCP 服务
.\.venv\Scripts\python.exe -m app.mcp.rpa_mail_server
```

邮件先进入串行后台队列，任务状态和失败信息保存在 `data/rpa_mail/tasks`，Robot 运行文件保存在 `data/rpa_mail/runs`。首次部署时，在本项目虚拟环境中安装依赖后，运行一次 `rfbrowser init`，为该环境安装 Robot Framework Browser 所需的浏览器运行依赖；日常发送不需要重复初始化。若重建 `.venv` 或迁移到新电脑，需要在新环境重新执行。Windows PowerShell 可运行 `.\.venv\Scripts\rfbrowser.exe init`；若命令不可用，先激活 `.venv` 再运行 `rfbrowser init`。配置 `.env` 中的 `RPA_MAIL_ACCOUNT` 后启动服务。首次发送时会打开可见浏览器；请在打开的窗口中登录邮箱，登录资料保存在 `data/rpa_mail/browser-profile`。邮件任务超时默认为 600 秒；MCP 地址和端口可通过 `.env` 中的 `RPA_MCP_URL`、`RPA_MCP_PORT` 修改。附件仅允许从 `data/rpa_mail/attachments` 下读取。当前 MCP 邮件工具已供后端定时投递和 Agent 调用。Agent 获得“邮件发送”写入权限后，用户要求发送邮件时会生成待确认卡片，核对收件人、主题和正文后点击“确认并发送”；用户要求保存到邮箱草稿箱时，会直接通过 RPA 写入对应邮箱草稿箱，不发送也不需要审批，之后可在邮箱中手动编辑。日报、周报和低库存邮件仍由定时任务通过 MCP 单独投递。

## 只读接口

- `GET /products`：分页查询商品，可按 SKU、名称、厂商型号或品类筛选。
- `GET /products/{sku}`：查询单个商品。
- `GET /inventory`：查询库存，返回现货、预留、在途、可用库存及对应仓位的警戒线。
- `GET /warehouses`、`POST /warehouses`：查询或新增仓库主档。
- `PATCH /inventory/{sku}/{warehouse_code}/safety-stock`：设置指定商品在指定仓库的警戒线。
- `GET /inventory/low-stock`：按各仓位自己的警戒线查询；传 `threshold` 可临时统一覆盖。
- `GET /suppliers`：分页查询供应商。
- `POST /suppliers`：管理员新增商家档案。
- `GET /platform-listings`：按商家、统一商品 SKU、平台和页面状态分页查询平台商品页面。
- `GET /price-history`：按商品、商家、平台页面、报价类型和时间范围查询报价历史。
- `GET /price-history/market-summary/{product_sku}`：汇总该商品各平台页面最新的可售零售价，按币种分别给出最低价、最高价和均价。
- `GET /sales/orders`、`GET /sales/orders/{order_no}`：按条件分页查询订单或查询单笔订单。
- `GET /sales/summary?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`：按日汇总销售额、折扣、退款、净销售额和销量，并返回热销商品。
- `GET /forecast/inventory?days=30&horizon=14&sku=...`：按近 N 个完整自然日的已发货、已完成或部分退款订单估算商品可售天数；需同时拥有库存与销售读取权限。少于 3 个有销量日期时标记样本不足。
- `GET /reports/daily?report_date=YYYY-MM-DD`：预览结构化日报及 Markdown 文本；低库存按各仓位警戒线计算，省略日期时使用上海时区当天，需同时拥有报表、库存和销售读取权限。
- `GET /health`：健康检查。

- `GET /agent/status`：查看模型是否已配置和 Agent 工具列表，不返回密钥。
- `GET /auth/status`、`POST /auth/login`、`POST /auth/logout`、`GET /auth/me`：登录状态、账号密码登录、退出及当前用户信息。
- `POST /auth/bootstrap`：仅在没有用户时，使用管理员令牌创建首个管理员账号。
- `GET /agent/wechat-bot/status`：查看企业微信智能机器人配置和长连接状态，不返回敏感信息。
- `GET /users`、`POST /users`：管理员查询或新增用户档案。
- `PATCH /users/{user_id}`、`PUT /users/{user_id}/password`：管理员更新用户资料/角色/状态或重置密码。
- `GET /agent/workflows`、`POST /agent/workflows`、`DELETE /agent/workflows/{workflow_id}`：列出、从助手回答保存或删除自定义流程；流程仅包含 Agent 已支持的只读查询步骤。
- `GET /agent/sessions`、`POST /agent/sessions`：列出或创建 Agent 会话。
- `GET /agent/sessions/{session_id}`、`PATCH /agent/sessions/{session_id}`、`DELETE /agent/sessions/{session_id}`：读取、重命名或删除某条会话及其记录。
- `POST /agent/chat`：提交自然语言问题和会话 ID，运行只读工具调用。

库存预测使用近 30 个完整自然日的已发货订单仓库分配记录，按商品和仓库分别汇总销量，并与对应仓库可用库存（现货减预留）比较；在途库存不计入可售天数。没有仓库归属的历史订单不会被分摊到各仓，会在结果中标记为数据不完整。至少 3 个有销量的日期才估算，告急阈值为 7 天，默认 14 天内耗尽标记为观察项。预测仅为近期速度外推，跨仓调拨、促销和需求变化会影响实际结果。
- `POST /agent/chat/stream`：使用 SSE 推送思考状态和工具调用开始/完成状态，结束事件包含回答与实际调用工具。

查询接口保持只读；业务数据写入通过独立接口完成，并按用户配置的模块写入权限控制。服务默认只绑定本机地址。

## 首次管理员初始化

首次创建管理员账号时要求请求头 `X-Admin-Token` 与 `.env` 中的 `SUPPLY_ADMIN_TOKEN` 一致。可用 Python 生成随机令牌：

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

将生成的值填入本机 `.env`，不要提交真实令牌。首次初始化后，业务写入由登录用户的模块写入权限控制，不再通过共享管理员令牌判定。Agent 仅提供只读工具，并按当前用户权限过滤可用工具。

- `POST /products`：新增商品，SKU 必须唯一。
- `PATCH /products/{sku}`：只修改请求中提供的字段。
- `DELETE /products/{sku}`：停用商品，保留库存和历史记录；不是物理删除。
- `POST /inventory/movements`：通过库存业务流水更新现货、预留或在途库存。
- `POST /sales/orders`：录入一笔销售订单及其商品明细；明细可指定 `warehouse_code`，未指定时按仓库编码顺序自动分配。已付款及之后的状态会预留现货，库存不足则拒绝创建。
- `POST /platform-listings`：新增平台商品页面，需关联已有商家；`product_sku` 可暂缺，之后再补匹配。
- `PATCH /platform-listings/{listing_id}`：更新页面资料或补充/调整统一商品匹配；将状态改为 `unavailable` 可保留页面历史并标记不可用。
- `POST /price-history`：追加一条零售价格或采购报价快照。价格历史是追加式记录，不提供覆盖更新；零售价格可关联平台页面，进口商报价可不关联页面。
- `PATCH /sales/orders/{order_no}`：更新订单状态、退款金额或备注；取消订单使用 `cancelled` 状态，不物理删除。
- `GET /imports/templates/sales-orders.csv`：获取销售订单 CSV 模板表头。
- `POST /sales/orders-csv`：按 CSV 批量导入订单；每行对应一个订单商品明细，任一行失败时整批回滚。
- `GET /inventory/movements`：按 SKU 或仓库查询库存变化流水。
- `GET /imports/templates/products.csv`：获取商品 CSV 表头模板。
- `POST /imports/products-csv`：原子导入商品；重复 SKU 或任一行校验失败时整批不写入。
- `GET /imports/templates/opening-inventory.csv`：获取初始库存 CSV 表头模板，可设置 `safety_stock`。
- `POST /imports/opening-inventory-csv`：导入初始现货和在途库存；已有商品仓库记录不会被覆盖。

库存操作类型包括 `inbound` 入库、`outbound` 出库、`reserve` 预留、`release` 释放预留、`adjustment` 盘点调整、`transit_in` 转为在途、`transit_received` 在途到货。除盘点外填写正整数 `quantity`；盘点填写实际现货 `counted_on_hand`，流水会将盘点后现货数写入 `balance_after`，其 `quantity` 仍表示差额绝对值。可用库存为现货减预留。出库和预留会拒绝超过可用库存的操作；在途到货会拒绝超过现有在途数量的操作。每次有效变更都会在同一事务中更新库存并写入流水。

商品 CSV 必须使用英文列名：`sku,name,category,brand,manufacturer_part_number,description,capacity_gb,ddr_generation,speed_mts,module_count,module_type,ecc,registered,form_factor,voltage_v`。初始库存 CSV 使用 `sku,warehouse_code,on_hand,in_transit`。布尔值可填 `true/false`、`是/否` 或 `1/0`；容量和速率分别按单根容量 GB 与传输速率 MT/s 记录。Excel 文件可另存为 UTF-8 CSV 后导入。

销售订单 CSV 使用 `order_no,channel,status,order_time,currency,refunded_amount,sku,warehouse_code,quantity,returned_quantity,unit_price,discount_amount,memo`。`warehouse_code` 可留空；填写时会把该订单商品归属到对应仓库，历史导入不会调整库存。每一行代表一个订单商品；同一订单的多行必须填写相同订单信息。日期时间使用 ISO 格式，例如 `2026-10-20T10:30:00`。可用状态为 `pending`、`paid`、`shipped`、`completed`、`partially_refunded`、`refunded`、`cancelled`。汇总排除未支付和已取消订单，退款金额目前按订单记录，热销商品金额暂未分摊订单级退款。CSV 按历史数据导入，不自动调整库存；通过订单 API 创建的实时订单会同步预留和扣减。

价格历史区分 `retail` 平台零售价和 `procurement` 采购报价，分别写入 `mall_price_snapshots` 和 `supplier_quotes`。金额、标价、运费、税费和其他费用统一以整数分保存；API 与页面使用两位小数的元金额，不进行币种换算。价格快照只追加，不覆盖旧记录。

实时订单状态联动：创建为 `pending` 时不预留；若指定仓库，会先记录仓库分配；创建或更新为 `paid` 时按指定仓库预留，未指定则自动分配；改为 `shipped` 时扣减现货并释放预留；付款前取消不改库存，付款后取消会释放预留。发货后不可取消。退款状态只记录退款金额，不自动推断实物退货；实际退货入库应另行提交 `inbound` 库存流水。订单和库存、流水在同一 SQLite 事务内更新。

可在 `http://127.0.0.1:9000/docs` 交互调用接口；业务接口需要登录 Cookie，写操作还需该用户拥有对应模块的写入权限。更新库存不要直接改数据库数量，应提交库存操作并填写业务参考号，系统会一起记下流水。企业微信 Bot 仅接受白名单成员，并要求其企业微信 ID 绑定到有效系统账号；Agent 查询会按绑定账号的权限执行。

可通过项目根目录的 `.env` 文件中的 `SUPPLY_DATABASE_PATH` 指定数据库路径。相对路径以项目根目录为基准，例如 `data/supply_v4.db`，因此复制项目后仍可直接使用。`.env.example` 是可迁移的配置模板，不应在其中保存密码或密钥。
