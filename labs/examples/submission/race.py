"""两条真实 Python 线程、各自独立的数据库连接。把两个请求停在指定位置复现并发。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

from finance import Finance, transaction
from submission import Service, business_key


def unsafe_click(service, both_read):
    """故意写错的对照组。即使最后写入本地唯一键，也已经调用过外部接口。"""
    with transaction(service.path, write=False) as db:
        draft = service._draft(db)
        key = business_key(draft)
        old = db.execute("SELECT * FROM actions WHERE request_id=?", (key,)).fetchone()
        if old:
            return old["receipt"]
    both_read.wait(timeout=10)  # 确保两端都看见“没有记录”才继续
    receipt = service.finance.submit(key, draft["payload"])
    with transaction(service.path) as db:
        db.execute("""INSERT INTO actions(request_id,payload,status,receipt,last_event)
                      VALUES (?,?,'SUBMITTED',?,'ACK') ON CONFLICT(request_id) DO NOTHING""",
                   (key, draft["payload"], receipt))
        db.execute("UPDATE drafts SET confirmed_key=? WHERE task='T17'", (key,))
    return receipt


def race(folder, *, claim_first, dedupe):
    """用新的空目录比较两种顺序。dedupe 只控制模拟财务端。"""
    finance = Finance(folder / "finance.db", dedupe=dedupe)
    service = Service(folder / "app.db", finance)
    barrier = Barrier(2)
    other_returned = Event()

    def pause_first(stage):
        # 人为拉长首次发送前的空隙，让另一个请求稳定读到 SUBMITTING。
        if stage == "after_claim" and not other_returned.wait(timeout=10):
            raise TimeoutError("另一个点击被阻塞")

    def click():
        if not claim_first:
            return unsafe_click(service, barrier)
        barrier.wait(timeout=10)
        item = service.confirm(checkpoint=pause_first)
        other_returned.set()
        return item["receipt"] or item["status"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = sorted(f.result() for f in [pool.submit(click), pool.submit(click)])
    with transaction(service.path, write=False) as db:
        count = db.execute("SELECT COUNT(*) FROM actions").fetchone()[0]
    return dict(local=count, sends=len(finance.sent), receipts=finance.receipts(), replies=replies)
