"""初始化供货业务 SQLite 数据库。"""

from app.storage.database import DATABASE_PATH, initialize_database


if __name__ == "__main__":
    initialize_database()
    print(f"数据库已初始化：{DATABASE_PATH}")
