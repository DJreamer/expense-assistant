"""独立的模拟财务端。每次连接使用自己的事务，和报销助手没有共享连接。"""
import sqlite3
from contextlib import contextmanager
from threading import Lock


class Rejected(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


@contextmanager
def transaction(path, *, write=True):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


class Finance:
    """每个实验使用新的文件。dedupe=True 表示整个实验期间都支持原号去重。"""
    def __init__(self, path, *, dedupe=True, lookups=()):
        self.path = path
        self.dedupe = dedupe
        self.lookups = iter(lookups)
        self.sent = []
        self.queries = []
        self._log_lock = Lock()  # 只用于测试日志和故障序列，放开锁后才做业务操作
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS orders(
                id INTEGER PRIMARY KEY, request_id TEXT NOT NULL, payload TEXT NOT NULL)""")
            if dedupe:
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS by_key ON orders(request_id)")
            actual = any(r["name"] == "by_key" for r in db.execute("PRAGMA index_list(orders)"))
            require(actual == dedupe, "USE_A_FRESH_DATABASE")

    def submit(self, key, payload, *, fault=None):
        with self._log_lock:
            self.sent.append((key, payload))
        if fault == "before":
            raise TimeoutError("请求未送达")
        with transaction(self.path) as db:
            if self.dedupe:
                db.execute("""INSERT INTO orders(request_id, payload) VALUES (?, ?)
                              ON CONFLICT(request_id) DO NOTHING""", (key, payload))
                row = db.execute("SELECT * FROM orders WHERE request_id=?", (key,)).fetchone()
                require(row["payload"] == payload, "KEY_PAYLOAD_CONFLICT")
                order_id = row["id"]
            else:
                order_id = db.execute("INSERT INTO orders(request_id, payload) VALUES (?, ?)",
                                      (key, payload)).lastrowid
        if fault == "lost":
            raise TimeoutError("财务端已建单，回执丢失")
        return f"R{order_id}"

    def lookup(self, key, payload):
        with self._log_lock:
            self.queries.append(key)
            fault = next(self.lookups, None)
        if fault == "offline":
            raise TimeoutError("本次查单超时")
        if fault == "hidden":
            return None  # 模拟财务端查询视图更新滞后
        with transaction(self.path, write=False) as db:
            rows = db.execute("SELECT * FROM orders WHERE request_id=?", (key,)).fetchall()
        if not rows:
            return None
        require(len(rows) == 1, "MULTIPLE_ORDERS")
        require(rows[0]["payload"] == payload, "KEY_PAYLOAD_CONFLICT")
        return f"R{rows[0]['id']}"

    def receipts(self):
        with transaction(self.path, write=False) as db:
            return [f"R{r['id']}" for r in db.execute("SELECT id FROM orders ORDER BY id")]
