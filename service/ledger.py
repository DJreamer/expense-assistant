"""业务状态由服务端维护。申请状态优先取 actions，未提交时才取 tasks.phase。"""

import json, sqlite3, uuid
from io import BytesIO
from pathlib import Path
from pypdf import PdfReader
from checks import OWNER, ORG, MockRegistry, precheck
from documents import DATA, Review, load_json, read_fields, read_ocr, ocr_words, digest
from storage import Finance, dumps, transaction

HERE = Path(__file__).parent
SAMPLE_SHA = load_json("text.json")["sha256"]
SCAN_SHA = load_json("ocr.json")["sha256"]
PARTS = {"invoice": 0, "folio_a": 1, "folio_b": 2, "scan": None}


class Problem(Exception):
    def __init__(self, code, status=409):
        self.code = code
        self.status = status
        super().__init__(code)


def require(ok, code="CONFLICT", status=409):
    if not ok:
        raise Problem(code, status)


def event(db, task, step, detail):
    db.execute("INSERT INTO events(task,step,detail) VALUES(?,?,?)", (task, step, detail))


def initialize(root, scenario):
    root.mkdir(parents=True, exist_ok=False)
    Finance(root)
    db = sqlite3.connect(root / "application.sqlite")
    try:
        db.executescript((HERE / "schema.sql").read_text("utf-8"))
        db.execute("INSERT INTO settings VALUES(?)", (scenario,))
        db.commit()
    finally:
        db.close()


def snapshot(db, task_id):
    t = db.execute(
        """SELECT t.*,a.status,a.request_id,a.receipt FROM tasks t
                  LEFT JOIN actions a ON a.task=t.id WHERE t.id=? AND t.owner=?""",
        (task_id, OWNER),
    ).fetchone()
    require(t, "TASK_NOT_FOUND", 404)
    return dict(
        task_id=t["id"],
        revision=t["revision"],
        state=t["status"] or t["phase"],
        invoice=t["invoice"],
        folio=t["folio"],
        request_id=t["request_id"],
        receipt=t["receipt"],
        **json.loads(t["summary"]),
    )


def fetch(db, file_id, allowed):
    row = db.execute("SELECT * FROM files WHERE id=? AND owner=?", (file_id, OWNER)).fetchone()
    require(row and row["part"] in allowed, "FILE_NOT_AVAILABLE", 404)
    return dict(row)


def extract(file):
    part = file["part"]
    raw = file["content"]
    key = SCAN_SHA if part == "scan" else SAMPLE_SHA
    require(file["sha"] == key == digest(raw), "FILE_CHANGED")
    if part == "scan":
        return read_ocr(ocr_words())
    text = PdfReader(BytesIO(raw)).pages[PARTS[part]].extract_text()
    return read_fields(text) if part == "invoice" else text


class Lab:
    def __init__(self, root):
        self.path = root / "application.sqlite"
        require(self.path.is_file(), "LAB_NOT_FOUND", 404)
        with transaction(self.path) as db:
            self.scenario = db.execute("SELECT scenario FROM settings").fetchone()[0]
        self.finance = Finance(root)

    def upload(self, part, raw):
        sha = digest(raw)
        require(
            part in PARTS and sha == (SCAN_SHA if part == "scan" else SAMPLE_SHA),
            "SAMPLE_ONLY",
            415,
        )
        with transaction(self.path) as db:
            db.execute(
                """INSERT OR IGNORE INTO files(id,owner,part,sha,content)
                       VALUES(?,?,?,?,?)""",
                ("f_" + uuid.uuid4().hex, OWNER, part, sha, raw),
            )
            ref = db.execute(
                "SELECT id FROM files WHERE owner=? AND part=? AND sha=?", (OWNER, part, sha)
            ).fetchone()[0]
            event(db, None, "文件入库", f"files · {part} · {len(raw)} 字节")
            return {"file_id": ref, "part": part}

    def verify(self, invoice, folio):
        with transaction(self.path) as db:
            f = fetch(db, invoice, {"invoice", "scan"})
            h = fetch(db, folio, {"folio_a", "folio_b"}) if folio else None
        mode = "timeout" if self.scenario == "verify_timeout" else "normal"
        registry = MockRegistry(mode)
        try:
            out = precheck(extract(f), extract(h) if h else None, registry)
        except Review as exc:
            out = {"state": "NEED_REVIEW", "reason": str(exc)}
        out["verification_calls"] = registry.calls
        return out

    def confirm(self, task_id, version):
        with transaction(self.path) as db:
            t = snapshot(db, task_id)
            require(version == t["revision"], "STALE_CARD")
            if t["request_id"]:
                event(db, task_id, "重复确认", "复用已有请求，未再次发送")
                return t
            require(t["state"] == "WAIT_CONFIRM", "NOT_CONFIRMABLE")
        # 复验及外部调用均不跨越应用库写事务。
        checked = self.verify(t["invoice"], t["folio"])
        require(checked["state"] == "CHECKED", "RECHECK_FAILED")
        snap = dumps(checked["payload"])
        i = checked["payload"]["invoice"]
        request_id = f"{ORG}:{OWNER}:T{task_id}:v{version}:submit"
        with transaction(self.path) as db:
            current = snapshot(db, task_id)
            require(version == current["revision"], "STALE_CARD")
            if current["request_id"]:
                return current
            require(current["state"] == "WAIT_CONFIRM", "NOT_CONFIRMABLE")
            orig = db.execute(
                "SELECT snap FROM drafts WHERE task=? AND version=?", (task_id, version)
            ).fetchone()
            require(orig and snap == orig["snap"], "SNAPSHOT_CHANGED")
            cur = db.execute(
                """INSERT INTO actions(request_id,org,kind,number,task,version,snap,status)
                         VALUES (?,?,?,?,?,?,?,'SUBMITTING') ON CONFLICT(org,kind,number) DO NOTHING""",
                (request_id, ORG, i["kind"], i["number"], task_id, version, snap),
            )
            if cur.rowcount != 1:
                old = db.execute(
                    "SELECT status FROM actions WHERE org=? AND kind=? AND number=?",
                    (ORG, i["kind"], i["number"]),
                ).fetchone()
                raise Problem("DUPLICATE" if old["status"] == "SUBMITTED" else "IN_USE")
            event(db, task_id, "本人确认", "actions · 登记请求号并占用发票 → SUBMITTING")
        try:
            receipt = self.finance.submit(request_id, snap, self.scenario)
        except TimeoutError:
            receipt = None
        return self.record(task_id, request_id, receipt, "财务提交")

    def record(self, task_id, key, receipt, label):
        with transaction(self.path) as db:
            old = snapshot(db, task_id)
            require(old["request_id"] == key, "STALE_REQUEST")
            if old["receipt"]:
                require(not receipt or old["receipt"] == receipt, "RECEIPT_CONFLICT")
                return old
            status = "SUBMITTED" if receipt else "RECONCILING"
            db.execute(
                "UPDATE actions SET status=?,receipt=? WHERE request_id=?", (status, receipt, key)
            )
            event(
                db,
                task_id,
                label,
                "actions · " + status + (" · " + receipt if receipt else " · 保留原请求号"),
            )
            return snapshot(db, task_id)

    def reconcile(self, task_id):
        with transaction(self.path) as db:
            t = snapshot(db, task_id)
            require(t["request_id"], "NO_PENDING_ACTION")
            if t["receipt"]:
                return t
            snap = db.execute("SELECT snap FROM actions WHERE task=?", (task_id,)).fetchone()[0]
        key = t["request_id"]
        receipt = self.finance.lookup(key, snap)
        return self.record(task_id, key, receipt, "按原号查单")

    def state(self):
        with transaction(self.path) as db:
            tasks = [
                snapshot(db, x[0])
                for x in db.execute("SELECT id FROM tasks WHERE owner=? ORDER BY id", (OWNER,))
            ]
            files = [
                dict(x) for x in db.execute("SELECT id,part FROM files WHERE owner=?", (OWNER,))
            ]
            log = [dict(x) for x in db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT 120")][
                ::-1
            ]
            counts = {
                k: db.execute("SELECT COUNT(*) FROM " + k).fetchone()[0]
                for k in ("files", "tasks", "drafts", "runs", "actions")
            }
        return dict(scenario=self.scenario, files=files, tasks=tasks, events=log, counts=counts)
