"""一次 tick 执行一次到期检查。示例用虚拟秒推进时间，避免真实等待。"""
from finance import Rejected, transaction
from submission import action, business_key

MAX_CHECKS = 3


def take_due(service, now):
    """本地先登记检查次数和下次时间，避免同时到达的两名工作进程重复查单。"""
    with transaction(service.path) as db:
        row = db.execute("""SELECT * FROM actions WHERE next_at<=?
                            AND status IN ('SUBMITTING','RECONCILING')
                            ORDER BY next_at LIMIT 1""", (now,)).fetchone()
        if not row:
            return None
        key = row["request_id"]
        if row["checks"] >= MAX_CHECKS:  # 最后一轮检查期间服务中断
            db.execute("""UPDATE actions SET status='MANUAL_REVIEW',next_at=NULL,
                          last_event='CHECK_INTERRUPTED' WHERE request_id=?""", (key,))
            return None
        turn = row["checks"] + 1
        delay = 10 if turn == 1 else 20
        db.execute("""UPDATE actions SET checks=?, next_at=?, status='RECONCILING',
                      last_event='CHECKING' WHERE request_id=?""", (turn, now + delay, key))
        return action(db, key), row["last_event"]


def reserve_replay(service, item):
    """仅第二次连续查空可能到这里。登记一次补发机会，重新核对原始授权与快照。"""
    key = item["request_id"]
    with transaction(service.path) as db:
        draft = db.execute("SELECT * FROM drafts WHERE confirmed_key=?", (key,)).fetchone()
        if not (draft and draft["can_submit"] and business_key(draft) == key
                and draft["payload"] == item["payload"]):
            return False
        cur = db.execute("""UPDATE actions SET replays=1, last_event='REPLAY_RESERVED'
                            WHERE request_id=? AND status='RECONCILING'
                            AND checks=2 AND replays=0""", (key,))
        return cur.rowcount == 1


def tick(service, now, *, allow_replay=False, replay_fault=None):
    """默认只查单。补发还须显式启用，且财务端在整个恢复窗口内按原号去重。"""
    due = take_due(service, now)
    if not due:
        return service.view()
    item, previous = due
    key, payload, turn = item["request_id"], item["payload"], item["checks"]
    finance = service.finance
    event = "LOOKUP_TIMEOUT"
    try:
        receipt = finance.lookup(key, payload)
        if receipt:
            return service.record(key, receipt, "FOUND")
        event = "NOT_FOUND"
        if (turn == 2 and previous == "NOT_FOUND" and allow_replay and finance.dedupe
                and reserve_replay(service, item)):
            event = "REPLAY_TIMEOUT"
            receipt = finance.submit(key, payload, fault=replay_fault)
            return service.record(key, receipt, "REPLAY_ACK")
    except TimeoutError:
        pass  # 保留不确定状态，等待下一轮核实或转人工
    except Rejected as error:
        return service.record(key, None, str(error), manual=True)
    return service.record(key, None, event, check=turn, manual=turn >= MAX_CHECKS)
