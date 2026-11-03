"""SQLite 数据库连接与模块化结构初始化。"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
_database_setting = Path(os.getenv("SUPPLY_DATABASE_PATH", "data/supply_v4.db"))
DATABASE_PATH = (
    _database_setting
    if _database_setting.is_absolute()
    else PROJECT_ROOT / _database_setting
)


def get_connection() -> sqlite3.Connection:
    """打开数据库连接并启用外键约束。"""
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


@contextmanager
def connection_scope() -> Iterator[sqlite3.Connection]:
    """提供自动提交或回滚的数据库连接上下文。"""
    connection = get_connection()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = "18"


def initialize_database() -> None:
    """按独立 SQL 结构创建规范化数据库，并初始化常用仓库档案。"""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with connection_scope() as connection:
        existing_meta = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_meta'"
        ).fetchone()
        existing_tables = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
        ).fetchone()
        if existing_tables and not existing_meta:
            raise RuntimeError(
                "当前数据库没有结构版本标记，不能直接复用旧格式；"
                "请将 SUPPLY_DATABASE_PATH 指向新的数据库文件后重新初始化。"
            )
        if existing_meta:
            version_row = connection.execute(
                "SELECT value FROM app_meta WHERE key = 'schema_version'"
            ).fetchone()
            current_version = version_row["value"] if version_row else None
            if current_version == "4":
                _migrate_v4_to_v5(connection)
            elif current_version not in (
                None, "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15", "16", "17", SCHEMA_VERSION
            ):
                raise RuntimeError(
                    f"数据库结构版本为 {current_version}，当前程序要求 {SCHEMA_VERSION}；"
                    "请将 SUPPLY_DATABASE_PATH 指向新数据库文件后重新初始化。"
                )
            if current_version in {"4", "5", "6"}:
                _migrate_v6_to_v7(connection)
            if current_version is None and connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
            ).fetchone():
                _migrate_v6_to_v7(connection)
        _migrate_v8_to_v9(connection)
        _migrate_v9_to_v10(connection)
        _migrate_v10_to_v11(connection)
        if existing_meta and current_version not in {"17", SCHEMA_VERSION}:
            _migrate_v16_to_v17(connection)
        if existing_meta and current_version != SCHEMA_VERSION:
            _migrate_v17_to_v18(connection)
        if existing_meta and current_version != SCHEMA_VERSION:
            _migrate_scheduled_job_types(connection)
            _migrate_scheduled_interval_units(connection)
        connection.executescript(schema_sql)
        # 新库默认创建五类停用任务；启用和调整时间由管理员在页面完成。
        connection.executemany(
            """
            INSERT OR IGNORE INTO scheduled_jobs
                (job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes)
            VALUES (?, 0, ?, ?, ?, ?)
            """,
            [
                ("daily_report", "daily", "08:30", None, None),
                ("weekly_report", "weekly", "09:00", 1, None),
                ("inventory_alert_scan", "interval", None, None, 60),
                ("promotion_scan", "daily", "10:00", None, None),
                ("procurement_quote_scan", "daily", "10:30", None, None),
            ],
        )
        # 常用仓库预置为主数据；实际业务可以通过仓库接口继续增删维护。
        connection.executemany(
            "INSERT OR IGNORE INTO warehouses (code, name, kind) VALUES (?, ?, ?)",
            [
                ("MAIN", "主仓", "self"),
                ("EAST", "华东仓", "self"),
                ("WEST", "西部仓", "self"),
            ],
        )
        connection.execute(
            "INSERT INTO app_meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (SCHEMA_VERSION,),
        )


def _migrate_v16_to_v17(connection: sqlite3.Connection) -> None:
    """保留原有订阅，并补齐决策记录更新时间字段。"""
    decision_table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_decisions'"
    ).fetchone()
    if decision_table:
        decision_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(agent_decisions)")
        }
        if "updated_at" not in decision_columns:
            connection.execute("ALTER TABLE agent_decisions ADD COLUMN updated_at TEXT")
            connection.execute("UPDATE agent_decisions SET updated_at = created_at WHERE updated_at IS NULL")

    table = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'notification_subscriptions'"
    ).fetchone()
    if table is None or "procurement_alert" in str(table["sql"]):
        return
    connection.execute("DROP INDEX IF EXISTS idx_notification_subscriptions_enabled")
    connection.execute(
        """
        CREATE TABLE notification_subscriptions_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            channel TEXT NOT NULL CHECK (channel IN ('wechat_bot', 'email')),
            notification_type TEXT NOT NULL CHECK (
                notification_type IN (
                    'daily_report', 'weekly_report', 'low_stock_alert',
                    'price_alert', 'promotion_alert'
                )
            ),
            is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, channel, notification_type)
        )
        """
    )
    connection.execute(
        "INSERT INTO notification_subscriptions_new "
        "SELECT id, user_id, channel, notification_type, is_enabled, created_at, updated_at "
        "FROM notification_subscriptions"
    )
    connection.execute("DROP TABLE notification_subscriptions")
    connection.execute("ALTER TABLE notification_subscriptions_new RENAME TO notification_subscriptions")
    connection.execute(
        "CREATE INDEX idx_notification_subscriptions_enabled "
        "ON notification_subscriptions(channel, notification_type, is_enabled)"
    )


def _migrate_v17_to_v18(connection: sqlite3.Connection) -> None:
    """将旧价格提醒订阅统一迁移为采购报价提醒，并合并重复记录。"""
    table = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'notification_subscriptions'"
    ).fetchone()
    if table is None:
        return
    table_sql = str(table["sql"] or "")
    if "procurement_alert" in table_sql and "price_alert" not in table_sql:
        return
    connection.execute("DROP INDEX IF EXISTS idx_notification_subscriptions_enabled")
    connection.execute("ALTER TABLE notification_subscriptions RENAME TO notification_subscriptions_old")
    connection.execute(
        """
        CREATE TABLE notification_subscriptions (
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
        )
        """
    )
    connection.execute(
        """
        INSERT INTO notification_subscriptions
            (id, user_id, channel, notification_type, is_enabled, created_at, updated_at)
        SELECT MIN(id), user_id, channel,
               CASE WHEN notification_type = 'price_alert' THEN 'procurement_alert'
                    ELSE notification_type END,
               MAX(is_enabled), MIN(created_at), MAX(updated_at)
        FROM notification_subscriptions_old
        GROUP BY user_id, channel,
                 CASE WHEN notification_type = 'price_alert' THEN 'procurement_alert'
                      ELSE notification_type END
        """
    )
    connection.execute("DROP TABLE notification_subscriptions_old")
    connection.execute(
        "CREATE INDEX idx_notification_subscriptions_enabled "
        "ON notification_subscriptions(channel, notification_type, is_enabled)"
    )


def _migrate_scheduled_job_types(connection: sqlite3.Connection) -> None:
    """扩展定时任务类型，保留已有配置和执行历史。"""
    existing_job_tables = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('scheduled_jobs', 'scheduled_job_runs')"
        )
    }
    if existing_job_tables != {"scheduled_jobs", "scheduled_job_runs"}:
        return
    job_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'scheduled_jobs'"
    ).fetchone()["sql"]
    run_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'scheduled_job_runs'"
    ).fetchone()["sql"]
    if "procurement_quote_scan" in job_sql and "procurement_quote_scan" in run_sql:
        return

    connection.execute("DROP INDEX IF EXISTS idx_scheduled_job_runs_recent")
    connection.execute("ALTER TABLE scheduled_jobs RENAME TO scheduled_jobs_old")
    connection.execute(
        """
        CREATE TABLE scheduled_jobs (
            job_name TEXT PRIMARY KEY CHECK (
                job_name IN (
                    'daily_report', 'weekly_report', 'inventory_alert_scan',
                    'promotion_scan', 'procurement_quote_scan'
                )
            ),
            enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
            schedule_type TEXT NOT NULL CHECK (schedule_type IN ('daily', 'weekly', 'interval')),
            time_of_day TEXT,
            weekday INTEGER CHECK (weekday IS NULL OR weekday BETWEEN 1 AND 7),
            interval_minutes INTEGER CHECK (interval_minutes IS NULL OR interval_minutes BETWEEN 5 AND 1440),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    connection.execute(
        """
        INSERT INTO scheduled_jobs
            (job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes, updated_at)
        SELECT job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes, updated_at
        FROM scheduled_jobs_old
        """
    )
    connection.execute("DROP TABLE scheduled_jobs_old")

    connection.execute("ALTER TABLE scheduled_job_runs RENAME TO scheduled_job_runs_old")
    connection.execute(
        """
        CREATE TABLE scheduled_job_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_name TEXT NOT NULL CHECK (
                job_name IN (
                    'daily_report', 'weekly_report', 'inventory_alert_scan',
                    'promotion_scan', 'procurement_quote_scan'
                )
            ),
            trigger_source TEXT NOT NULL CHECK (trigger_source IN ('schedule', 'manual')),
            triggered_by TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL DEFAULT 'running' CHECK (
                status IN ('running', 'success', 'failed', 'skipped')
            ),
            summary TEXT NOT NULL DEFAULT '',
            result_json TEXT NOT NULL DEFAULT '{}',
            error_text TEXT
        )
        """
    )
    connection.execute(
        """
        INSERT INTO scheduled_job_runs
            (id, job_name, trigger_source, triggered_by, started_at, finished_at, status,
             summary, result_json, error_text)
        SELECT id, job_name, trigger_source, triggered_by, started_at, finished_at, status,
               summary, result_json, error_text
        FROM scheduled_job_runs_old
        """
    )
    connection.execute("DROP TABLE scheduled_job_runs_old")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduled_job_runs_recent "
        "ON scheduled_job_runs(job_name, started_at DESC)"
    )


def _migrate_scheduled_interval_units(connection: sqlite3.Connection) -> None:
    """为定时任务增加天间隔，并保留原有分钟和固定时间配置。"""
    exists = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'scheduled_jobs'"
    ).fetchone()
    if exists is None:
        return
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(scheduled_jobs)")}
    if "interval_days" in columns and "interval_days" in exists["sql"]:
        return

    connection.execute("ALTER TABLE scheduled_jobs RENAME TO scheduled_jobs_old")
    connection.execute(
        """
        CREATE TABLE scheduled_jobs (
            job_name TEXT PRIMARY KEY CHECK (
                job_name IN (
                    'daily_report', 'weekly_report', 'inventory_alert_scan',
                    'promotion_scan', 'procurement_quote_scan'
                )
            ),
            enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
            schedule_type TEXT NOT NULL CHECK (
                schedule_type IN ('daily', 'weekly', 'interval', 'interval_days')
            ),
            time_of_day TEXT,
            weekday INTEGER CHECK (weekday IS NULL OR weekday BETWEEN 1 AND 7),
            interval_minutes INTEGER CHECK (
                interval_minutes IS NULL OR interval_minutes BETWEEN 1 AND 10080
            ),
            interval_days INTEGER CHECK (interval_days IS NULL OR interval_days BETWEEN 1 AND 365),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    connection.execute(
        """
        INSERT INTO scheduled_jobs
            (job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes,
             interval_days, updated_at)
        SELECT job_name, enabled, schedule_type, time_of_day, weekday, interval_minutes,
               NULL, updated_at
        FROM scheduled_jobs_old
        """
    )
    connection.execute("DROP TABLE scheduled_jobs_old")


def _migrate_v4_to_v5(connection: sqlite3.Connection) -> None:
    """为库存流水增加盘点后余额，并从已有演示备注回填可识别的值。"""
    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(stock_movements)")
    }
    if "balance_after" not in columns:
        connection.execute(
            "ALTER TABLE stock_movements ADD COLUMN balance_after INTEGER "
            "CHECK (balance_after IS NULL OR balance_after >= 0)"
        )

    rows = connection.execute(
        "SELECT id, quantity, reference, note FROM stock_movements "
        "WHERE movement_type = 'adjustment' AND balance_after IS NULL"
    ).fetchall()
    for row in rows:
        target = None
        if row["note"]:
            match = re.search(r"现货调整为\s*(\d+)", row["note"])
            if match:
                target = int(match.group(1))
        # 初始库存导入的调整流水，其数量就是导入后的现货余额。
        if target is None and row["reference"] == "opening-import":
            target = int(row["quantity"])
        if target is not None:
            connection.execute(
                "UPDATE stock_movements SET balance_after = ? WHERE id = ?",
                (target, row["id"]),
            )


def _migrate_v6_to_v7(connection: sqlite3.Connection) -> None:
    """将旧企业微信 Bot 白名单迁入用户档案，并由新结构创建订阅表。"""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
    if "wechat_bot_enabled" in columns:
        return
    connection.execute(
        "ALTER TABLE users ADD COLUMN wechat_bot_enabled INTEGER NOT NULL DEFAULT 0 "
        "CHECK (wechat_bot_enabled IN (0, 1))"
    )
    # 首次升级时接管旧环境变量白名单，之后 Bot 权限只读取用户档案。
    allowed_user_ids = {
        item.strip()
        for item in os.getenv("WECHAT_BOT_ALLOWED_USER_ID", "").split(",")
        if item.strip()
    }
    if allowed_user_ids:
        placeholders = ", ".join("?" for _ in allowed_user_ids)
        connection.execute(
            "UPDATE users SET wechat_bot_enabled = 1 "
            f"WHERE wechat_user_id IN ({placeholders})",
            tuple(allowed_user_ids),
        )


def _migrate_v8_to_v9(connection: sqlite3.Connection) -> None:
    """为邮件上传文件增加正文图片与普通附件的用途标记。"""
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_email_attachments'"
    ).fetchone()
    if not exists:
        return
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(agent_email_attachments)")}
    if "kind" not in columns:
        connection.execute(
            "ALTER TABLE agent_email_attachments ADD COLUMN kind TEXT NOT NULL DEFAULT 'attachment' "
            "CHECK (kind IN ('attachment', 'image'))"
        )


def _migrate_v9_to_v10(connection: sqlite3.Connection) -> None:
    """为邮件草稿保存发件身份，确认发送时再由后端解析邮箱账号。"""
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_email_drafts'"
    ).fetchone()
    if not exists:
        return
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(agent_email_drafts)")}
    if "sender_role" not in columns:
        connection.execute(
            "ALTER TABLE agent_email_drafts ADD COLUMN sender_role TEXT NOT NULL DEFAULT 'system' "
            "CHECK (sender_role IN ('system', 'user'))"
        )


def _migrate_v10_to_v11(connection: sqlite3.Connection) -> None:
    """记录个人邮箱对应的已绑定账号，便于绑定后隐藏 Agent 入口。"""
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).fetchone()
    if not exists:
        return
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
    if "rpa_mail_bound_email" not in columns:
        connection.execute("ALTER TABLE users ADD COLUMN rpa_mail_bound_email TEXT COLLATE NOCASE")
    if "rpa_mail_bound_at" not in columns:
        connection.execute("ALTER TABLE users ADD COLUMN rpa_mail_bound_at TEXT")
