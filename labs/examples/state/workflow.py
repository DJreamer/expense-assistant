"""单 Agent 费用流程。每个 SQLite 文件模拟一笔任务和本地财务回执。

先看 BY_STATE 和 allowed，再读 offer / call，最后看用户事件 confirm。
模拟的身份、授权及业务数据只来自本地样例，未连接任何企业系统。
"""
import json
import sqlite3
from contextlib import contextmanager


READ = {"get_summary", "get_policy"}
BY_STATE = {
    "NEED_DETAILS": READ,
    "READY": READ | {"check_expense"},
    "CHECKED": READ | {"prepare_draft"},
    "REVIEW": READ,
    "WAIT_CONFIRM": READ,
    "SUBMITTED": READ,
    "CANCELLED": READ,
}
BY_INTENT = {
    "check": READ | {"check_expense"},
    "prepare": READ | {"check_expense", "prepare_draft"},
}
DESCRIPTION = {
    "get_summary": "查看当前报销任务的状态、项目和版本。",
    "get_policy": "查询当前任务适用的住宿标准。",
    "check_expense": "根据已核对的票据和每晚住宿明细进行预检。",
    "prepare_draft": "按预检通过的记录生成草稿并等待本人确认。",
}
LIMIT_FEN = 40000
WATER_BILLS = {"equal": (40000, 40000), "over": (45000, 35000)}


class Blocked(Exception):
    """业务拒绝原因由字符串错误码标识。"""


def require(condition, code):
    if not condition:
        raise Blocked(code)


def allowed(row):
    """模型可以请求的动作。确认、改项目、上传和取消另走用户事件入口。"""
    granted = READ | {"check_expense"}
    if row["can_prepare"]:
        granted.add("prepare_draft")
    return BY_STATE[row["state"]] & BY_INTENT[row["intent"]] & granted


class Workflow:
    def __init__(self, path, actor="E7", *, intent="prepare"):
        require(intent in BY_INTENT, "UNKNOWN_INTENT")
        self.path, self.actor = path, actor  # 真实接入时从登录会话取得 actor
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS task(
                id TEXT PRIMARY KEY, owner TEXT, intent TEXT, state TEXT,
                revision INTEGER, version INTEGER, project TEXT, total_fen INTEGER,
                night1 INTEGER, night2 INTEGER, can_prepare INTEGER, can_submit INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS drafts(
                id TEXT, version INTEGER, snapshot TEXT, PRIMARY KEY(id, version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(
                task_id TEXT PRIMARY KEY, version INTEGER, receipt_id TEXT, snapshot TEXT)""")
            db.execute("""INSERT OR IGNORE INTO task VALUES(
                'T17','E7',?,'NEED_DETAILS',0,0,'A',80000,NULL,NULL,1,1)""", (intent,))

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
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

    def current(self, db):
        row = dict(db.execute("SELECT * FROM task WHERE id='T17'").fetchone())
        require(row["owner"] == self.actor, "NOT_OWNER")
        return row

    @staticmethod
    def snapshot(row):
        return {k: row[k] for k in ("id", "project", "total_fen", "night1", "night2")}

    @staticmethod
    def summary(row):
        return {k: row[k] for k in ("state", "project", "revision", "version", "total_fen")}

    def offer(self):
        """每次请求模型前重新读取数据库。revision 由后端保存，不让模型填写。"""
        with self.transaction() as db:
            row = self.current(db)
            tools = [{"type": "function", "function": {
                "name": name, "description": DESCRIPTION[name], "strict": True,
                "parameters": {"type": "object", "properties": {},
                               "required": [], "additionalProperties": False}
            }} for name in sorted(allowed(row))]
            return self.summary(row), tools

    def call(self, name, arguments, revision):
        """模型唯一的分发入口。工具不接收身份、金额和目标状态等自报值。"""
        with self.transaction() as db:
            row = self.current(db)
            require(name in allowed(row), "TOOL_NOT_ALLOWED")
            require(row["revision"] == revision, "STALE_TURN")
            require(arguments == {}, "INVALID_ARGUMENTS")
            if name == "get_summary":
                return self.summary(row)
            if name == "get_policy":
                return {"city": "上海", "limit_per_night_fen": LIMIT_FEN}
            if name == "check_expense":
                nights = (row["night1"], row["night2"])
                require(None not in nights and sum(nights) == row["total_fen"], "INVALID_BILL")
                over = [i for i, n in enumerate(nights, 1) if n > LIMIT_FEN]
                target = "REVIEW" if over else "CHECKED"
                db.execute("UPDATE task SET state=?, revision=revision+1 WHERE id='T17'", (target,))
                return {"state": target, "over_nights": over}
            if name == "prepare_draft":
                v = row["version"] + 1
                snap = self.snapshot(row)
                db.execute("INSERT INTO drafts VALUES ('D17',?,?)", (v, json.dumps(snap)))
                db.execute("""UPDATE task SET state='WAIT_CONFIRM', version=?,
                              revision=revision+1 WHERE id='T17'""", (v,))
                return {"state": "WAIT_CONFIRM", "draft_id": "D17", "version": v, **snap}
            raise Blocked("UNKNOWN_TOOL")

    # 以下事件由模拟业务界面触发，不出现在模型的工具表里。
    def upload(self, bill):
        """用已验证的样例水单补充明细。"""
        with self.transaction() as db:
            row = self.current(db)
            require(row["state"] in {"NEED_DETAILS", "REVIEW"}, "NOT_COLLECTING")
            require(bill in WATER_BILLS, "UNKNOWN_BILL")
            db.execute("""UPDATE task SET night1=?, night2=?, state='READY',
                          revision=revision+1 WHERE id='T17'""", WATER_BILLS[bill])

    def edit_project(self, version, project):
        with self.transaction() as db:
            row = self.current(db)
            require(row["state"] == "WAIT_CONFIRM" and row["version"] == version, "STALE_DRAFT")
            require(row["can_prepare"] and project in {"A", "B"} and project != row["project"],
                    "INVALID_PROJECT")
            # 先使旧确认失效。新一轮检查通过并生成快照后才出现 v2。
            db.execute("""UPDATE task SET project=?, state='READY',
                          revision=revision+1 WHERE id='T17'""", (project,))

    def cancel(self, revision):
        with self.transaction() as db:
            row = self.current(db)
            require(row["revision"] == revision, "STALE_TURN")
            require(row["state"] not in {"SUBMITTED", "CANCELLED"}, "CLOSED")
            db.execute("UPDATE task SET state='CANCELLED', revision=revision+1 WHERE id='T17'")

    def confirm(self, draft_id, version):
        """模拟用户点击某一版确认卡片。本地回执与任务状态在同一数据库事务内写入。"""
        with self.transaction() as db:
            row = self.current(db)
            require(row["can_submit"] and row["intent"] == "prepare", "SUBMIT_DENIED")
            require(draft_id == "D17" and type(version) is int and
                    version > 0 and row["version"] == version, "STALE_DRAFT")
            require(row["state"] in {"WAIT_CONFIRM", "SUBMITTED"}, "NOT_CONFIRMABLE")
            item = db.execute("SELECT snapshot FROM drafts WHERE id=? AND version=?",
                              (draft_id, version)).fetchone()
            require(item and json.loads(item["snapshot"]) == self.snapshot(row), "SNAPSHOT_CHANGED")
            if row["state"] == "SUBMITTED":
                old = db.execute("SELECT * FROM receipts WHERE task_id='T17'").fetchone()
                require(old and old["version"] == version, "RECEIPT_MISMATCH")
                return {"receipt": old["receipt_id"], "reused": True}
            db.execute("INSERT INTO receipts VALUES('T17',?,'R52',?)", (version, item["snapshot"]))
            db.execute("UPDATE task SET state='SUBMITTED', revision=revision+1 WHERE id='T17'")
            return {"receipt": "R52", "reused": False}

    def receipt_count(self):
        with self.transaction() as db:
            self.current(db)
            return db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
