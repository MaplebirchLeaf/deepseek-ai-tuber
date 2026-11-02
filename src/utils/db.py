import sqlite3
from contextlib import contextmanager
from datetime import datetime


class SQLiteDB:
    """按操作建连、用完即关。

    这里曾经有个连接池，但 execute/fetch_all 都各自新建连接，池里的 5 条从来没人取用也从不关闭，
    数据分析页每次刷新图表都新建一个实例，等于每次泄漏 5 个句柄，所以删掉了。
    """

    def __init__(self, db_file):
        self.db_file = db_file

    @contextmanager
    def connection(self):
        """Share the close guarantee with operations needing a transaction."""
        conn = sqlite3.connect(self.db_file)
        try:
            yield conn
        finally:
            conn.close()

    def execute(self, query, args=None):
        with self.connection() as conn:
            conn.cursor().execute(query, args or ())
            conn.commit()

    def fetch_all(self, query, args=None):
        with self.connection() as conn:
            return conn.cursor().execute(query, args or ()).fetchall()


if __name__ == "__main__":
    db = SQLiteDB('data/test.db')

    # 创建表
    create_table_sql = '''
    CREATE TABLE IF NOT EXISTS danmu (
        username TEXT,
        content TEXT,
        ts DATETIME
    )
    '''
    db.execute(create_table_sql)

    # 插入数据
    insert_data_sql = '''
    INSERT INTO danmu (username, content, ts) VALUES (?, ?, ?)
    '''
    db.execute(insert_data_sql, ('user1', 'test1', datetime.now()))

    # 查询数据
    select_data_sql = '''
    SELECT * FROM danmu
    '''
    data = db.fetch_all(select_data_sql)
    print(data)
