"""状态机的精简版。每组演练使用一名员工、一笔任务和一个数据库。"""
import json
import sqlite3
from contextlib import contextmanager


class Blocked(Exception):
    """只把稳定的错误码返回给调用方。"""


def require(ok, code):
    if not ok:
        raise Blocked(code)


@contextmanager
def transaction(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def snapshot(row):
    fields = ("task", "owner", "project", "total_fen", "night1", "night2")
    return json.dumps({k: row[k] for k in fields}, sort_keys=True, separators=(",", ":"))


class Workflow:
    """actor 来自模拟登录会话。模型不提供用户身份、费用金额或业务版本。"""
    def __init__(self, path, actor="E7", *, intent="prepare", over=False, limits=(40000,40000)):
        require(len(limits)==2 and all(type(n) is int and n>0 for n in limits),"INVALID_LIMITS")
        self.limits=tuple(limits)
        self.path, self.actor = path, actor
        require(intent in {"prepare", "check"}, "INVALID_INTENT")
        nights = (45000, 35000) if over else (40000, 40000)
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks(
                task TEXT PRIMARY KEY, owner TEXT, intent TEXT, state TEXT, revision INTEGER,
                version INTEGER, project TEXT, total_fen INTEGER, night1 INTEGER, night2 INTEGER,
                can_prepare INTEGER, can_submit INTEGER)""")
            db.execute("""INSERT OR IGNORE INTO tasks VALUES
                ('T17','E7',?,'READY',0,0,'A',80000,?,?,1,1)""", (intent, *nights))
            db.execute("""CREATE TABLE IF NOT EXISTS drafts(
                draft_id TEXT, version INTEGER, payload TEXT, PRIMARY KEY(draft_id,version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS actions(
                request_id TEXT PRIMARY KEY, payload TEXT, receipt TEXT)""")

    def load(self, db):
        row = dict(db.execute("SELECT * FROM tasks WHERE task='T17'").fetchone())
        require(row["owner"] == self.actor, "NOT_OWNER")
        return row

    def get(self):
        with transaction(self.path) as db:
            return self.load(db)

    @staticmethod
    def guard(row, name, revision, scope):
        # 这里既检查本次请求的范围，又检查数据库中的原始任务授权。
        require(row["revision"] == revision, "STALE_TURN")
        if name in {"get_policy", "get_summary"}:
            return
        require(scope in {"check", "prepare"}, "SCOPE_DENIED")
        if name == "check_expense":
            require(row["state"] == "READY", "NOT_READY")
            return
        require(scope == "prepare" and row["intent"] == "prepare", "SCOPE_DENIED")
        require(row["can_prepare"], "PERMISSION_DENIED")
        if name == "prepare_draft":
            require(row["state"] == "CHECKED", "PRECHECK_REQUIRED")
        elif name == "request_confirmation":
            require(row["state"] == "WAIT_CONFIRM", "NO_CURRENT_DRAFT")
            require(row["can_submit"], "PERMISSION_DENIED")
        else:
            raise Blocked("UNKNOWN_TOOL")

    def apply(self, name, revision, scope):
        """在事务中重读并复核，避免预检查和实际写入之间状态发生变化。"""
        with transaction(self.path) as db:
            row = self.load(db)
            self.guard(row, name, revision, scope)
            if name == "get_summary":
                return {k: row[k] for k in ("state", "version", "project")}
            if name == "check_expense":
                nights = [row["night1"], row["night2"]]
                require(None not in nights and sum(nights) == row["total_fen"], "INVALID_BILL")
                over = [i for i, n in enumerate(nights, 1) if n > self.limits[i-1]]
                state = "REVIEW" if over else "CHECKED"
                db.execute("UPDATE tasks SET state=?, revision=revision+1 WHERE task='T17'", (state,))
                return {"state": state, "over_nights": over}
            if name == "prepare_draft":
                version = row["version"] + 1
                db.execute("INSERT INTO drafts VALUES ('D17',?,?)", (version, snapshot(row)))
                db.execute("""UPDATE tasks SET version=?,state='WAIT_CONFIRM',
                              revision=revision+1 WHERE task='T17'""", (version,))
                return {"draft_id": "D17", "version": version}
            if name == "request_confirmation":
                self.checked_draft(db, row, "D17", row["version"])
                return {"draft_id": "D17", "version": row["version"],
                        "project": row["project"], "total_fen": row["total_fen"]}
            raise Blocked("UNKNOWN_TOOL")

    @staticmethod
    def checked_draft(db, row, draft_id, version):
        require(draft_id == "D17" and type(version) is int and
                version > 0 and version == row["version"], "STALE_DRAFT")
        draft = db.execute("SELECT payload FROM drafts WHERE draft_id=? AND version=?",
                           (draft_id, version)).fetchone()
        require(draft and draft["payload"] == snapshot(row), "SNAPSHOT_CHANGED")
        return draft["payload"]

    def edit_project(self, version, new_project):
        """模拟员工本人在界面上编辑草稿。"""
        with transaction(self.path) as db:
            row = self.load(db)
            require(row["state"] == "WAIT_CONFIRM" and row["version"] == version, "STALE_DRAFT")
            require(row["can_prepare"] and new_project in {"A","B"} and new_project != row["project"],
                    "INVALID_EDIT")
            db.execute("""UPDATE tasks SET project=?, state='READY', revision=revision+1
                          WHERE task='T17'""", (new_project,))
