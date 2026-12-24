"""单任务教学示例。用户确认、应用侧登记、远程调用和本地结果保存。"""
import json

from finance import Rejected, require, transaction

SNAPSHOT = json.dumps(dict(task="T17", owner="E7", draft="D17", version=1,
                           project="A", invoice="I88", total_fen=80000),
                      sort_keys=True, separators=(",", ":"))


def business_key(draft):
    return (f"{draft['owner']}:{draft['task']}:{draft['draft_id']}:"
            f"v{draft['version']}:submit")


def action(db, key):
    row = db.execute("SELECT * FROM actions WHERE request_id=?", (key,)).fetchone()
    require(row, "MISSING_ACTION")
    return dict(row)


class Service:
    """每个场景从一张已经预检、等本人确认的草稿开始。actor 来自模拟登录。"""
    def __init__(self, path, finance, *, actor="E7"):
        self.path, self.finance, self.actor = path, finance, actor
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS actions(
                request_id TEXT PRIMARY KEY NOT NULL,
                payload    TEXT NOT NULL,
                status     TEXT NOT NULL CHECK(status IN
                           ('SUBMITTING','RECONCILING','SUBMITTED','MANUAL_REVIEW')),
                receipt    TEXT,
                checks     INTEGER NOT NULL DEFAULT 0,
                replays    INTEGER NOT NULL DEFAULT 0 CHECK(replays IN (0,1)),
                next_at    INTEGER,
                last_event TEXT NOT NULL,
                CHECK ((status='SUBMITTED') = (receipt IS NOT NULL)),
                CHECK ((status IN ('RECONCILING','SUBMITTING')) = (next_at IS NOT NULL)))""")
            db.execute("""CREATE TABLE IF NOT EXISTS drafts(
                task TEXT PRIMARY KEY NOT NULL, owner TEXT, draft_id TEXT, version INTEGER,
                can_submit INTEGER, payload TEXT NOT NULL, confirmed_key TEXT)""")
            db.execute("""INSERT INTO drafts VALUES('T17','E7','D17',1,1,?,NULL)
                          ON CONFLICT(task) DO NOTHING""", (SNAPSHOT,))

    def _draft(self, db):
        row = db.execute("SELECT * FROM drafts WHERE task='T17'").fetchone()
        require(row["owner"] == self.actor, "NOT_OWNER")
        return row

    def view(self):
        with transaction(self.path, write=False) as db:
            key = self._draft(db)["confirmed_key"]
            return action(db, key) if key else {"status": "WAIT_CONFIRM", "receipt": None}

    def claim(self, draft_id, version, now):
        """事务 A。只允许成功插入记录且事务提交的调用方负责首次发送。"""
        with transaction(self.path) as db:
            draft = self._draft(db)
            require(draft["can_submit"], "SUBMIT_DENIED")
            require(draft["draft_id"] == draft_id and type(version) is int and
                    version == draft["version"], "STALE_DRAFT")
            key = business_key(draft)
            cur = db.execute("""INSERT INTO actions(request_id,payload,status,next_at,last_event)
                                VALUES (?,?,'SUBMITTING',?,'CLAIMED')
                                ON CONFLICT(request_id) DO NOTHING""",
                             (key, draft["payload"], now + 5))
            first = cur.rowcount == 1
            if first:
                updated = db.execute("""UPDATE drafts SET confirmed_key=?
                                        WHERE task=? AND version=? AND confirmed_key IS NULL""",
                                     (key, draft["task"], version))
                require(updated.rowcount == 1, "DRAFT_ALREADY_BOUND")
            else:
                require(draft["confirmed_key"] == key, "INVALID_BINDING")
            item = action(db, key)
            require(item["payload"] == draft["payload"], "KEY_PAYLOAD_CONFLICT")
        return first, item

    def record(self, key, receipt, event, *, check=None, manual=False):
        """事务 B。迟到的超时、查空或旧轮询都不能覆盖已确认的回执。"""
        with transaction(self.path) as db:
            old = action(db, key)
            if old["status"] == "SUBMITTED":
                require(receipt is None or old["receipt"] == receipt, "RECEIPT_CONFLICT")
                return old
            if receipt is not None:
                state = "SUBMITTED"
            else:
                if old["status"] == "MANUAL_REVIEW":
                    return old
                if check is not None and old["checks"] != check:
                    return old
                state = "MANUAL_REVIEW" if manual else "RECONCILING"
            when = old["next_at"] if state == "RECONCILING" else None
            db.execute("""UPDATE actions SET status=?, receipt=?, next_at=?, last_event=?
                          WHERE request_id=?""", (state, receipt, when, event, key))
            return action(db, key)

    def confirm(self, draft_id="D17", version=1, *, now=0, fault=None, checkpoint=None):
        """只有用户的确认事件能调用。checkpoint 和 fault 只用于实验注入故障。"""
        first, item = self.claim(draft_id, version, now)
        if not first:
            return item
        key = item["request_id"]
        if checkpoint:
            checkpoint("after_claim")
        # 此处没有打开任何本地事务。
        try:
            receipt = self.finance.submit(key, item["payload"], fault=fault)
        except TimeoutError:
            return self.record(key, None, "TIMEOUT", check=0)
        except Rejected as error:
            return self.record(key, None, str(error), manual=True)
        if checkpoint:
            checkpoint("after_finance")
        return self.record(key, receipt, "ACK")
