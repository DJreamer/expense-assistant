"""第 8、9 步。写入 SQLite、抽查后提交。这里只演示已知字段的精确查询。"""
import sqlite3
from chunking import day, validate, check_dates
from parse_pdf import Review, check

SCHEMA = """
CREATE TABLE IF NOT EXISTS editions(
    doc_id TEXT NOT NULL, version TEXT NOT NULL, title TEXT NOT NULL,
    file TEXT NOT NULL, sha256 TEXT NOT NULL,
    valid_from TEXT NOT NULL, valid_to TEXT,
    PRIMARY KEY(doc_id, version)
);
CREATE TABLE IF NOT EXISTS parts(
    chunk_id TEXT PRIMARY KEY NOT NULL, doc_id TEXT NOT NULL, version TEXT NOT NULL,
    page INTEGER NOT NULL, chapter TEXT NOT NULL, article TEXT NOT NULL, locator TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('clause','limit')),
    city TEXT, role TEXT, amount_yuan INTEGER, unit TEXT, note TEXT, text TEXT NOT NULL,
    FOREIGN KEY(doc_id,version) REFERENCES editions(doc_id,version),
    UNIQUE(doc_id,version,locator),
    UNIQUE(doc_id,version,city,role)
);
CREATE INDEX IF NOT EXISTS by_night ON editions(doc_id,valid_from,valid_to);
CREATE INDEX IF NOT EXISTS by_limit ON parts(doc_id,city,role,version);
CREATE VIEW IF NOT EXISTS chunks AS
    SELECT parts.*,editions.title,editions.valid_from,editions.valid_to,editions.file
    FROM parts JOIN editions USING(doc_id,version);
"""

def connect(path=":memory:"):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    return db


class NoEvidence(LookupError):
    """用户缺少条件或当前库没有依据，不能猜一个金额。"""


def one(db, night, where, params):
    if not night:
        raise NoEvidence("请补充住宿夜的开始日期")
    day(night)
    # where 由下面两个函数提供固定 SQL，外部参数全部通过占位符传入。
    rows = db.execute("""SELECT * FROM chunks WHERE doc_id='TRAVEL'
                         AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)
                         AND """ + where, (night, night, *params)).fetchall()
    if not rows:
        raise NoEvidence("没有匹配的有效依据，请核对日期、城市与岗位或联系财务")
    check(len(rows) == 1, "存在多个匹配依据，暂停回答")
    return dict(rows[0])


def limit(db, night, city, role):
    if not city or not role:
        raise NoEvidence("请补充住宿城市和出差时的岗位类别")
    return one(db, night, "kind='limit' AND city=? AND role=?", (city, role))


def clause(db, night, locator):
    return one(db, night, "kind='clause' AND locator=?", (locator,))


def publish(db, manifest, chunks):
    """一个事务内完成整批写入、回读和抽查。任一失败会回滚本次写入。"""
    validate(manifest, chunks)
    doc = manifest["doc_id"]
    before = db.total_changes
    with db:
        db.execute("BEGIN IMMEDIATE")
        for v in manifest["versions"]:
            expected = dict(doc_id=doc, title=manifest["title"], **v)
            db.execute("""INSERT INTO editions VALUES
                       (:doc_id,:version,:title,:file,:sha256,:valid_from,:valid_to)
                       ON CONFLICT(doc_id,version) DO NOTHING""", expected)
            old = db.execute("SELECT * FROM editions WHERE doc_id=? AND version=?",
                             (doc, v["version"])).fetchone()
            check(dict(old) == expected, "同版来源或有效期已改变，禁止静默覆盖")
        check_dates(db.execute("SELECT * FROM editions WHERE doc_id=?", (doc,)).fetchall())
        db.executemany("""INSERT INTO parts VALUES
                    (:chunk_id,:doc_id,:version,:page,:chapter,:article,:locator,:kind,
                     :city,:role,:amount_yuan,:unit,:note,:text)
                    ON CONFLICT(chunk_id) DO NOTHING""", chunks)
        for c in chunks:
            actual = db.execute("SELECT * FROM chunks WHERE chunk_id=?", (c["chunk_id"],)).fetchone()
            check(actual and dict(actual) == c, "同一块已存在不同内容或回读校验失败")
        # 人工核定的样本只用于验收，查询函数不会读取这些答案。
        for night, city, role, version, amount in manifest["checks"]:
            try:
                row = limit(db, night, city, role)
            except NoEvidence as ex:
                raise Review("抽查未找到依据") from ex
            check((row["version"], row["amount_yuan"]) == (version, amount),
                  f"抽查失败，未发布 {night} {city} {role}")
    return db.total_changes - before


def assess(db, city, role, items):
    """业务程序逐晚算金额。样例假定一人入住，实付金额按分传入。"""
    check(items and len({night for night, _ in items}) == len(items), "需要完整且不重复的住宿夜")
    bills = []
    for night, paid_fen in items:
        check(type(paid_fen) is int and paid_fen >= 0, "实付金额应为非负整数分")
        fact = limit(db, night, city, role)
        bills.append(dict(night=night, paid_fen=paid_fen, evidence=fact,
                          excess_fen=max(0, paid_fen - fact["amount_yuan"] * 100),
                          date_basis=clause(db, night, "A02")["chunk_id"],
                          review_basis=clause(db, night, "A03")["chunk_id"]))
    return ("REVIEW" if any(b["excess_fen"] for b in bills) else "CHECKED"), bills
