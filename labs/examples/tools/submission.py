"""用户确认入口和模拟财务系统。两份 SQLite 数据库之间没有共享事务。"""
from business import transaction, require


class Finance:
    def __init__(self, path):
        self.path = path
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS orders(
                row_id INTEGER PRIMARY KEY, request_id TEXT UNIQUE, payload TEXT)""")

    def submit(self, key, payload, *, fault=None):
        if fault == "before":
            raise TimeoutError("模拟请求没有到达财务端")
        with transaction(self.path) as db:
            db.execute("INSERT OR IGNORE INTO orders(request_id,payload) VALUES(?,?)", (key,payload))
            row = db.execute("SELECT * FROM orders WHERE request_id=?", (key,)).fetchone()
            require(row["payload"] == payload, "KEY_PAYLOAD_CONFLICT")
        if fault == "lost":
            raise TimeoutError("财务端已提交事务，但回执丢失")
        return "R" + str(row["row_id"])

    def lookup(self, key, payload):
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM orders WHERE request_id=?", (key,)).fetchone()
            if not row:
                return None
            require(row["payload"] == payload, "KEY_PAYLOAD_CONFLICT")
            return "R" + str(row["row_id"])

    def count(self):
        with transaction(self.path) as db:
            return db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]


def request_key(row):
    return f"{row['owner']}:{row['task']}:D17:v{row['version']}:submit"


def view(db, row):
    key = request_key(row)
    item = db.execute("SELECT receipt FROM actions WHERE request_id=?", (key,)).fetchone()
    require(item is not None, "MISSING_REQUEST")
    return {"state":row["state"], "request_id":key, "receipt":item["receipt"]}


def record(flow, key, receipt):
    """同一业务请求的迟到超时不能把已提交状态改回待核实。"""
    with transaction(flow.path) as db:
        row = flow.load(db)
        require(request_key(row) == key, "STALE_REQUEST")
        if row["state"] == "SUBMITTED":
            return view(db, row)
        require(row["state"] in {"SUBMITTING", "RECONCILING"}, "NOT_PENDING")
        if receipt:
            db.execute("UPDATE actions SET receipt=? WHERE request_id=?", (receipt, key))
        state = "SUBMITTED" if receipt else "RECONCILING"
        if state != row["state"]:
            db.execute("UPDATE tasks SET state=?,revision=revision+1 WHERE task='T17'", (state,))
        return view(db, flow.load(db))


def confirm(flow, finance, draft_id, version, *, fault=None):
    """只接受模拟界面发来的用户事件。此函数没有注册到模型的工具表。"""
    # 第一个事务只处理本地检查、占用唯一请求号、状态迁移。
    with transaction(flow.path) as db:
        row = flow.load(db)
        require(row["can_submit"] and row["intent"] == "prepare", "SUBMIT_DENIED")
        payload = flow.checked_draft(db, row, draft_id, version)
        if row["state"] in {"SUBMITTING", "RECONCILING", "SUBMITTED"}:
            return view(db, row)  # 并发点击或重复投递，不再调用 submit
        require(row["state"] == "WAIT_CONFIRM", "NOT_CONFIRMABLE")
        key = request_key(row)
        db.execute("INSERT INTO actions(request_id,payload) VALUES(?,?)", (key, payload))
        db.execute("UPDATE tasks SET state='SUBMITTING',revision=revision+1 WHERE task='T17'")

    # 退出事务之后才访问独立的财务端。网络超时只代表应用没收到答复。
    try:
        receipt = finance.submit(key, payload, fault=fault)
    except TimeoutError:
        return record(flow, key, None)
    return record(flow, key, receipt)


def reconcile(flow, finance):
    """演示进程重启后的查单。未查到时保留待核实状态，不新建业务请求。"""
    with transaction(flow.path) as db:
        row = flow.load(db)
        if row["state"] == "SUBMITTED":
            return view(db, row)
        require(row["state"] in {"SUBMITTING", "RECONCILING"}, "NOT_PENDING")
        key = request_key(row)
        item = db.execute("SELECT payload FROM actions WHERE request_id=?", (key,)).fetchone()
        require(item is not None, "MISSING_REQUEST")
        payload = item["payload"]
    return record(flow, key, finance.lookup(key, payload))
