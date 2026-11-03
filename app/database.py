"""兼容旧导入路径；数据库实现位于 app.storage.database。"""

from app.storage.database import DATABASE_PATH, connection_scope, get_connection, initialize_database

__all__ = ["DATABASE_PATH", "connection_scope", "get_connection", "initialize_database"]
