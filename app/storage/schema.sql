-- 供货业务数据库结构；模块按业务域分组，金额统一以整数分保存。
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 定时任务配置由管理员维护，具体执行时间使用上海时区。
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    job_name TEXT PRIMARY KEY CHECK (job_name IN ('daily_report', 'weekly_report', 'inventory_alert_scan', 'promotion_scan', 'procurement_quote_scan')),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    schedule_type TEXT NOT NULL CHECK (schedule_type IN ('daily', 'weekly', 'interval', 'interval_days')),
    time_of_day TEXT,
    weekday INTEGER CHECK (weekday IS NULL OR weekday BETWEEN 1 AND 7),
    interval_minutes INTEGER CHECK (interval_minutes IS NULL OR interval_minutes BETWEEN 1 AND 10080),
    interval_days INTEGER CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 365),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 每次自动或手动执行都留存状态、结果摘要和生成内容。
CREATE TABLE IF NOT EXISTS scheduled_job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT NOT NULL CHECK (job_name IN ('daily_report', 'weekly_report', 'inventory_alert_scan', 'promotion_scan', 'procurement_quote_scan')),
    trigger_source TEXT NOT NULL CHECK (trigger_source IN ('schedule', 'manual')),
    triggered_by TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'success', 'failed', 'skipped')),
    summary TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    error_text TEXT
);
CREATE INDEX IF NOT EXISTS idx_scheduled_job_runs_recent
    ON scheduled_job_runs(job_name, started_at DESC);

            -- 商品档案：各品类共同字段固定，库存阈值按仓位单独设置。
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sku TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                brand TEXT,
                manufacturer_part_number TEXT,
                description TEXT,
                capacity_gb INTEGER,
                ddr_generation TEXT,
                speed_mts INTEGER,
                module_count INTEGER,
                module_type TEXT,
                ecc BOOLEAN,
                registered BOOLEAN,
                form_factor TEXT,
                voltage_v REAL,
                is_active BOOLEAN NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK (capacity_gb IS NULL OR capacity_gb > 0),
                CHECK (speed_mts IS NULL OR speed_mts > 0),
                CHECK (module_count IS NULL OR module_count > 0),
                CHECK (voltage_v IS NULL OR voltage_v > 0)
            );

            -- 仓库主数据：库存相关表通过仓库编码外键关联。
            CREATE TABLE IF NOT EXISTS warehouses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'self' CHECK (kind IN ('self', 'third_party', 'virtual')),
                location TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            -- 当前库存快照：每个商品、每个仓库一行。
            CREATE TABLE IF NOT EXISTS inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL REFERENCES products(id),
                warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
                on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
                reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
                in_transit INTEGER NOT NULL DEFAULT 0 CHECK (in_transit >= 0),
                safety_stock INTEGER NOT NULL DEFAULT 0 CHECK (safety_stock >= 0),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (product_id, warehouse_id),
                CHECK (reserved <= on_hand)
            );

            -- 库存流水：实际数量变化的审计记录。
            CREATE TABLE IF NOT EXISTS stock_movements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL REFERENCES products(id),
                warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
                movement_type TEXT NOT NULL CHECK (
                    movement_type IN (
                        'inbound', 'outbound', 'reserve', 'release', 'adjustment',
                        'transit_in', 'transit_received'
                    )
                ),
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                balance_after INTEGER CHECK (balance_after IS NULL OR balance_after >= 0),
                reference TEXT,
                note TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            -- 供应链：供应商、供货关系和历史采购报价。
            CREATE TABLE IF NOT EXISTS suppliers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_code TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                contact_name TEXT,
                contact_email TEXT,
                contact_phone TEXT,
                country TEXT,
                supplier_type TEXT NOT NULL DEFAULT 'supplier' CHECK (
                    supplier_type IN ('supplier', 'retailer', 'importer', 'manufacturer', 'other')
                ),
                notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS supplier_products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
                product_id INTEGER NOT NULL REFERENCES products(id),
                supplier_sku TEXT,
                currency TEXT NOT NULL DEFAULT 'CNY',
                lead_time_days INTEGER CHECK (lead_time_days IS NULL OR lead_time_days >= 0),
                minimum_order_quantity INTEGER CHECK (
                    minimum_order_quantity IS NULL OR minimum_order_quantity > 0
                ),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (supplier_id, product_id)
            );

            -- 商城页面及其零售价格快照，与采购报价分开存储。
            CREATE TABLE IF NOT EXISTS platform_listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
                product_id INTEGER REFERENCES products(id),
                platform_code TEXT NOT NULL,
                platform_product_id TEXT,
                seller_sku TEXT,
                title TEXT NOT NULL,
                specification_text TEXT,
                listing_url TEXT NOT NULL,
                listing_status TEXT NOT NULL DEFAULT 'unknown' CHECK (
                    listing_status IN ('active', 'out_of_stock', 'unavailable', 'unknown')
                ),
                last_seen_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (platform_code, supplier_id, listing_url)
            );

            -- 采购报价与商城零售价拆分保存。
            CREATE TABLE IF NOT EXISTS supplier_quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
                product_id INTEGER NOT NULL REFERENCES products(id),
                price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                currency TEXT NOT NULL DEFAULT 'CNY' CHECK (length(currency) = 3),
                shipping_cents INTEGER CHECK (shipping_cents IS NULL OR shipping_cents >= 0),
                tax_cents INTEGER CHECK (tax_cents IS NULL OR tax_cents >= 0),
                other_fees_cents INTEGER CHECK (other_fees_cents IS NULL OR other_fees_cents >= 0),
                shipping_included INTEGER CHECK (shipping_included IN (0, 1)),
                tax_included INTEGER CHECK (tax_included IN (0, 1)),
                price_basis TEXT,
                minimum_order_quantity INTEGER CHECK (minimum_order_quantity IS NULL OR minimum_order_quantity > 0),
                available_quantity INTEGER CHECK (available_quantity IS NULL OR available_quantity >= 0),
                lead_time_days INTEGER CHECK (lead_time_days IS NULL OR lead_time_days >= 0),
                availability TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (availability IN ('in_stock', 'out_of_stock', 'unknown')),
                quote_valid_until TEXT,
                observed_at TEXT NOT NULL,
                recorded_via TEXT NOT NULL DEFAULT 'manual'
                    CHECK (recorded_via IN ('manual', 'crawler', 'api', 'import')),
                source_reference TEXT,
                notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS mall_price_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
                product_id INTEGER NOT NULL REFERENCES products(id),
                platform_listing_id INTEGER REFERENCES platform_listings(id),
                price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                list_price_cents INTEGER CHECK (list_price_cents IS NULL OR list_price_cents >= 0),
                currency TEXT NOT NULL DEFAULT 'CNY' CHECK (length(currency) = 3),
                shipping_cents INTEGER CHECK (shipping_cents IS NULL OR shipping_cents >= 0),
                tax_cents INTEGER CHECK (tax_cents IS NULL OR tax_cents >= 0),
                other_fees_cents INTEGER CHECK (other_fees_cents IS NULL OR other_fees_cents >= 0),
                shipping_included INTEGER CHECK (shipping_included IN (0, 1)),
                tax_included INTEGER CHECK (tax_included IN (0, 1)),
                minimum_order_quantity INTEGER CHECK (minimum_order_quantity IS NULL OR minimum_order_quantity > 0),
                available_quantity INTEGER CHECK (available_quantity IS NULL OR available_quantity >= 0),
                availability TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (availability IN ('in_stock', 'out_of_stock', 'unknown')),
                promotion_details TEXT,
                observed_at TEXT NOT NULL,
                recorded_via TEXT NOT NULL DEFAULT 'manual'
                    CHECK (recorded_via IN ('manual', 'crawler', 'api', 'import')),
                source_reference TEXT,
                notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            -- 本地销售：订单、商品明细和仓库分配。
            CREATE TABLE IF NOT EXISTS sales_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT NOT NULL UNIQUE,
                channel TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL CHECK (
                    status IN ('pending', 'paid', 'shipped', 'completed',
                               'partially_refunded', 'refunded', 'cancelled')
                ),
                order_time TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'CNY',
                refunded_amount_cents INTEGER NOT NULL DEFAULT 0
                    CHECK (refunded_amount_cents >= 0),
                inventory_synced INTEGER NOT NULL DEFAULT 0 CHECK (inventory_synced IN (0, 1)),
                memo TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS sales_order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES sales_orders(id),
                product_id INTEGER NOT NULL REFERENCES products(id),
                sku_snapshot TEXT NOT NULL,
                product_name_snapshot TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                returned_quantity INTEGER NOT NULL DEFAULT 0 CHECK (
                    returned_quantity >= 0 AND returned_quantity <= quantity
                ),
                unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
                discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
                CHECK (discount_cents <= quantity * unit_price_cents)
            );

            CREATE TABLE IF NOT EXISTS sales_order_item_allocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_item_id INTEGER NOT NULL REFERENCES sales_order_items(id),
                warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                shipped_quantity INTEGER NOT NULL DEFAULT 0 CHECK (
                    shipped_quantity >= 0 AND shipped_quantity <= quantity
                ),
                UNIQUE (order_item_id, warehouse_id)
            );

            -- Agent 与认证：会话、消息、工作流和登录令牌。
            CREATE TABLE IF NOT EXISTS agent_sessions (
                session_id TEXT PRIMARY KEY,
                owner_user_id TEXT REFERENCES users(user_id) ON DELETE SET NULL,
                title TEXT NOT NULL DEFAULT '新对话',
                pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS wechat_bot_sessions (
                user_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL UNIQUE REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL,
                wechat_user_id TEXT UNIQUE,
                role TEXT NOT NULL CHECK (role IN ('admin', 'internal', 'external')),
                wechat_bot_enabled INTEGER NOT NULL DEFAULT 0 CHECK (wechat_bot_enabled IN (0, 1)),
                email TEXT COLLATE NOCASE UNIQUE,
                rpa_mail_bound_email TEXT COLLATE NOCASE,
                rpa_mail_bound_at TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                notes TEXT,
                permissions_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_login_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_users_role_active ON users(role, is_active);

            -- 潜在客户档案独立于系统账号，避免把客户邮箱混入登录用户表。
            CREATE TABLE IF NOT EXISTS potential_contacts (
                contact_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                company TEXT,
                email TEXT COLLATE NOCASE UNIQUE,
                phone TEXT,
                wechat_id TEXT,
                source TEXT,
                notes TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_potential_contacts_name_active
                ON potential_contacts(display_name COLLATE NOCASE, is_active);

            -- 潜在客户订阅按渠道和通知类型独立记录，未明确同意的类型默认不订阅。
            CREATE TABLE IF NOT EXISTS potential_contact_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contact_id TEXT NOT NULL REFERENCES potential_contacts(contact_id) ON DELETE CASCADE,
                channel TEXT NOT NULL CHECK (channel IN ('email')),
                notification_type TEXT NOT NULL CHECK (
                    notification_type IN ('promotion_alert', 'newsletter', 'product_update')
                ),
                is_enabled INTEGER NOT NULL DEFAULT 0 CHECK (is_enabled IN (0, 1)),
                consent_source TEXT,
                consented_at TEXT,
                unsubscribed_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (contact_id, channel, notification_type)
            );
            CREATE INDEX IF NOT EXISTS idx_potential_contact_subscriptions_lookup
                ON potential_contact_subscriptions(channel, notification_type, is_enabled);

            -- 用户通知订阅：渠道和通知类型分离，便于后续扩展新消息类别。
            CREATE TABLE IF NOT EXISTS notification_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                channel TEXT NOT NULL CHECK (channel IN ('wechat_bot', 'email')),
                notification_type TEXT NOT NULL CHECK (
                    notification_type IN (
                        'daily_report', 'weekly_report', 'low_stock_alert',
                        'procurement_alert', 'promotion_alert'
                    )
                ),
                is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, channel, notification_type)
            );
            CREATE INDEX IF NOT EXISTS idx_notification_subscriptions_enabled
                ON notification_subscriptions(channel, notification_type, is_enabled);

            -- Agent 决策统一留痕，保存证据、审核状态与最终执行结果。
            CREATE TABLE IF NOT EXISTS agent_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL,
                trigger_source TEXT NOT NULL CHECK (trigger_source IN ('schedule', 'manual')),
                scheduled_run_id INTEGER REFERENCES scheduled_job_runs(id) ON DELETE SET NULL,
                triggered_by TEXT REFERENCES users(user_id) ON DELETE SET NULL,
                verdict TEXT NOT NULL CHECK (verdict IN ('push', 'hold', 'skip')),
                confidence REAL NOT NULL DEFAULT 0 CHECK (confidence >= 0 AND confidence <= 1),
                headline TEXT NOT NULL,
                reason TEXT NOT NULL,
                evidence_json TEXT NOT NULL DEFAULT '{}',
                action_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'recorded' CHECK (
                    status IN ('recorded', 'pending_review', 'approved', 'rejected', 'sent', 'failed')
                ),
                decided_by TEXT NOT NULL DEFAULT 'agent' CHECK (
                    decided_by IN ('agent', 'system', 'rule')
                ),
                reviewed_by TEXT REFERENCES users(user_id) ON DELETE SET NULL,
                reviewed_at TEXT,
                review_note TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_agent_decisions_topic_created
                ON agent_decisions(topic, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_agent_decisions_status_created
                ON agent_decisions(status, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_agent_decisions_run
                ON agent_decisions(scheduled_run_id);

            -- 各类主动决策可独立选择系统自动通过或等待人工审核。
            CREATE TABLE IF NOT EXISTS agent_decision_policies (
                topic TEXT PRIMARY KEY,
                approval_mode TEXT NOT NULL CHECK (
                    approval_mode IN ('auto_approve', 'manual_review')
                ),
                updated_by TEXT REFERENCES users(user_id) ON DELETE SET NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT OR IGNORE INTO agent_decision_policies (topic, approval_mode)
            VALUES ('promotion', 'manual_review'), ('procurement', 'auto_approve');

            CREATE TABLE IF NOT EXISTS agent_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                tools_used TEXT NOT NULL DEFAULT '[]',
                steps_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            -- Agent 邮件草稿需经当前用户明确确认后才提交给 RPA 发送。
            CREATE TABLE IF NOT EXISTS agent_email_drafts (
                draft_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
                sender_role TEXT NOT NULL DEFAULT 'system' CHECK (sender_role IN ('system', 'user')),
                recipients_json TEXT NOT NULL,
                cc_recipients_json TEXT NOT NULL DEFAULT '[]',
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                attachments_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending' CHECK (
                    status IN ('pending', 'sending', 'sent', 'failed', 'unknown', 'cancelled')
                ),
                result_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_agent_email_drafts_owner_session
                ON agent_email_drafts(owner_user_id, session_id, created_at);

            -- 当前用户上传的邮件附件；每个草稿确认发送后可清理文件。
            CREATE TABLE IF NOT EXISTS agent_email_attachments (
                attachment_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                draft_id TEXT REFERENCES agent_email_drafts(draft_id) ON DELETE SET NULL,
                stored_name TEXT NOT NULL UNIQUE,
                original_name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'attachment' CHECK (kind IN ('attachment', 'image')),
                size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_agent_email_attachments_owner
                ON agent_email_attachments(owner_user_id, draft_id, created_at);

            CREATE TABLE IF NOT EXISTS agent_workflows (
                workflow_id TEXT PRIMARY KEY,
                owner_user_id TEXT REFERENCES users(user_id) ON DELETE SET NULL,
                name TEXT NOT NULL,
                instruction TEXT NOT NULL,
                tool_names TEXT NOT NULL,
                steps_json TEXT NOT NULL DEFAULT '[]',
                source_session_id TEXT REFERENCES agent_sessions(session_id) ON DELETE SET NULL,
                source_message_id INTEGER REFERENCES agent_messages(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_user_expiry
                ON auth_sessions(user_id, expires_at);

            CREATE INDEX IF NOT EXISTS idx_products_name ON products(name);
            CREATE INDEX IF NOT EXISTS idx_products_mpn ON products(manufacturer_part_number);
            CREATE INDEX IF NOT EXISTS idx_warehouses_active ON warehouses(is_active, code);
            CREATE INDEX IF NOT EXISTS idx_inventory_warehouse ON inventory(warehouse_id);
            CREATE INDEX IF NOT EXISTS idx_movements_product_date
                ON stock_movements(product_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_movements_warehouse_date
                ON stock_movements(warehouse_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_sales_orders_time_status
                ON sales_orders(order_time, status);
            CREATE INDEX IF NOT EXISTS idx_sales_items_sku
                ON sales_order_items(sku_snapshot);
            CREATE INDEX IF NOT EXISTS idx_sales_allocations_item
                ON sales_order_item_allocations(order_item_id);
            CREATE INDEX IF NOT EXISTS idx_agent_messages_session
                ON agent_messages(session_id, id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_workflows_source_message
                ON agent_workflows(source_message_id) WHERE source_message_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_platform_listings_product
                ON platform_listings(product_id, platform_code);
            CREATE INDEX IF NOT EXISTS idx_platform_listings_supplier
                ON platform_listings(supplier_id, platform_code);
            CREATE INDEX IF NOT EXISTS idx_supplier_quotes_product_time
                ON supplier_quotes(product_id, observed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_supplier_quotes_supplier_time
                ON supplier_quotes(supplier_id, observed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mall_prices_listing_time
                ON mall_price_snapshots(platform_listing_id, observed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mall_prices_product_time
                ON mall_price_snapshots(product_id, observed_at DESC);

