"""Validate ownership and keep hypothetical query conditions out of business facts."""

import re
from datetime import date, timedelta

from knowledge_ingestion.reader import Query

from .domain import PolicyError


def authorize(req, callers):
    c = req.trusted_context
    b = req.business
    if (
        c.caller not in callers
        or c.employee_id != c.actor_id
        or (b and b.employee_id != c.employee_id)
    ):
        raise PolicyError("FORBIDDEN", 403)
    for field in ("task_id", "trip_id"):
        ref = getattr(req, field, None)
        if ref and (not b or not b.verified or getattr(b, field) != ref):
            raise PolicyError("FORBIDDEN", 403)
    if b and b.source == "FIXTURE" and c.caller != "DEBUG":
        raise PolicyError("FORBIDDEN", 403)


def prior(req, settings):
    old = req.conversation
    if not old:
        return None
    c = req.trusted_context
    if old.employee_id != c.employee_id or old.conversation_id != req.conversation_id:
        raise PolicyError("FORBIDDEN", 403)
    if not old.targets:
        return None
    b = req.business
    if any(getattr(old, f) != getattr(b, f, None) for f in ("trip_id", "task_id")):
        return None
    elapsed = (c.request_time - old.updated_at).total_seconds()
    if not 0 <= elapsed <= settings.history_seconds or re.search(
        "换个行程|新的出差|另一次|重新开始|换一趟", req.question
    ):
        return None
    return old


def dated(text, today):
    values = []
    for m in re.finditer(r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})[日号]?", text):
        values.append(date(int(m[1] or today.year), int(m[2]), int(m[3])))
    if values:
        if len(values) > 2 or values[0] > values[-1]:
            raise ValueError("日期不明确")
        return values[0], values[-1]
    for name, n in (
        ("今天", 0),
        ("今日", 0),
        ("现在", 0),
        ("当前", 0),
        ("昨天", -1),
        ("明天", 1),
        ("后天", 2),
        ("前天", -2),
    ):
        if name in text:
            day = today + timedelta(days=n)
            return day, day
    return None, None


def query_line(line, request):
    def verified(f):
        src = line.fact_sources.get(f)
        return (
            src
            and src.verified
            and (
                src.source in ("HR", "TRIP", "OA", "VERIFIED_CITY", "RECEIPT")
                or (
                    src.source == "FIXTURE"
                    and request.trusted_context.caller == "DEBUG"
                )
            )
        )

    grade = (
        line.grade
        if verified("grade")
        and line.fact_sources["grade"].source in ("HR", "OA", "FIXTURE")
        else ""
    )
    city = line.city if verified("city") or request.purpose == "ESTIMATE" else ""
    province = (
        line.province
        if (
            verified("province")
            and verified("city")
            and line.fact_sources["province"].source
            in ("VERIFIED_CITY", "TRIP", "OA", "FIXTURE")
        )
        else ""
    )
    missing = []
    if request.purpose == "PRECHECK" and not verified("expense_date"):
        missing.append("expense_date")
    return Query(line.expense_date, line.fee, grade, city, province), missing
