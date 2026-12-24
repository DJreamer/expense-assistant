"""本课只演练一个公司、一张正数住宿票、一个行程、两晚全额报销。"""

from datetime import timedelta
from documents import (
    load_json,
    day,
    normalize_invoice,
    statement,
    Review,
    read_fields,
    read_ocr,
    ocr_words,
)

ORG = "DEMO-ORG-A"
OWNER = "E7"
TRIP = dict(id="T17", city="上海", role="普通员工", start="2026-07-01", end="2026-07-03")
POLICY = load_json("policy.json")


class MockRegistry:
    """本地固定记录与故障注入。MATCH 仅表示与本地样例一致。"""

    def __init__(self, mode="normal"):
        self.records = load_json("registry.json")
        self.mode = mode
        self.calls = 0

    def verify(self, invoice):
        self.calls += 1
        if self.mode == "timeout":
            raise TimeoutError
        if self.mode in {"not_found", "mismatch", "reversed"}:
            return self.mode.upper()
        if self.mode != "normal":
            return "UNKNOWN"
        old = self.records.get(invoice["number"])
        if old is None:
            return "NOT_FOUND"
        return "MATCH" if old == invoice else "MISMATCH"


def result(state, reason, **extra):
    return dict(state=state, reason=reason, **extra)


def policy_limit(night, city, role, docs=POLICY):
    vals = [
        d
        for d in docs
        if d["doc_id"] == "TRAVEL"
        and d["kind"] == "limit"
        and d["valid_from"] <= night
        and (not d["valid_to"] or night < d["valid_to"])
        and d["city"] == city
        and d["role"] == role
        and d["unit"] == "元/人/晚"
    ]
    if len(vals) != 1:
        raise Review("POLICY_UNRESOLVED")
    return vals[0]["amount_yuan"] * 100, vals[0]["chunk_id"]


def precheck(fields, folio_page, registry, *, trip=TRIP):
    """在后端对固定表头、独立台账、行程、水单和限额逐项核对。"""
    try:
        invoice = normalize_invoice(fields)
    except Review as exc:
        return result("NEED_REVIEW", str(exc))
    if invoice["buyer_id"] != ORG or invoice["buyer"] != "示例单位甲":
        return result("NEED_REVIEW", "BUYER_CONFLICT")
    if invoice["item"] != "住宿服务":
        return result("NEED_REVIEW", "OTHER_ITEM")
    try:
        state = registry.verify(invoice)
    except TimeoutError:
        return result("VERIFY_PENDING", "TIMEOUT")
    if state in ("NOT_FOUND", "UNKNOWN"):
        return result("VERIFY_PENDING", state)
    if state != "MATCH":
        return result("NEED_REVIEW", state)
    if not folio_page:
        return result("NEED_DETAILS", "MISSING_FOLIO")
    try:
        doc = statement(folio_page)
        expected = (trip["id"], trip["city"], invoice["seller"], trip["start"], trip["end"], "CNY")
        if tuple(doc[x] for x in ("trip", "city", "hotel", "start", "end", "currency")) != expected:
            raise Review("TRIP_CONFLICT")
        nights = doc["nights"]
        start, end = day(trip["start"]), day(trip["end"])
        if (end - start).days != len(nights) or any(
            day(date) != start + timedelta(days=i) for i, (date, _) in enumerate(nights)
        ):
            raise Review("NIGHT_CONFLICT")
        if not (sum(f for _, f in nights) == doc["total_fen"] == invoice["total_fen"]):
            raise Review("FOLIO_TOTAL_CONFLICT")
        rows = []
        for date, paid in nights:
            limit, source = policy_limit(date, trip["city"], trip["role"])
            rows.append(
                dict(night=date, paid_fen=paid, limit_fen=limit, over=paid > limit, source=source)
            )
    except Review as exc:
        return result("NEED_REVIEW", str(exc))
    if any(row["over"] for row in rows):
        return result("FINANCE_REVIEW", "OVER_LIMIT", nights=rows)
    # 这是服务端快照。只有经过筛选的摘要会返回给工具调用者。
    return result(
        "CHECKED",
        "LOCAL_MATCH",
        nights=rows,
        payload=dict(invoice=invoice, trip=dict(trip), folio=doc, checks=rows),
    )
