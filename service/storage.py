"""独立的本地应用库、模拟财务库与 SQLite 短事务。"""

import json, sqlite3
from pathlib import Path
from contextlib import contextmanager
from checks import ORG, OWNER, TRIP, result


def dumps(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def transaction(path):
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


class Finance:
    """独立的模拟下游只按请求号去重，无法识别不同草稿上的同一票。"""

    def __init__(self, root):
        self.path = Path(root) / "finance.sqlite"
        with transaction(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, req TEXT UNIQUE, snapshot TEXT NOT NULL)"
            )

    def lookup(self, key, snap):
        with transaction(self.path) as db:
            row = db.execute("SELECT id,snapshot FROM orders WHERE req=?", (key,)).fetchone()
            if not row:
                return None
            if row["snapshot"] != snap:
                raise ValueError("RECEIPT_CONFLICT")
            return "R" + str(row["id"])

    def submit(self, key, snap, fault):
        if fault == "before":
            raise TimeoutError()
        with transaction(self.path) as db:
            db.execute(
                "INSERT INTO orders(req,snapshot) VALUES(?,?) ON CONFLICT(req) DO NOTHING",
                (key, snap),
            )
        if fault == "lost":
            raise TimeoutError()
        return self.lookup(key, snap)

    def count(self):
        with transaction(self.path) as db:
            return db.execute("SELECT count(*) FROM orders").fetchone()[0]
