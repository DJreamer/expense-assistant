"""Question-level proof assembly. Text claims are complete extracts, amounts come from M07."""

import re
from dataclasses import dataclass, field

from knowledge_ingestion.domain import Standard
from knowledge_ingestion.reader import Query

from .domain import PolicyError
from .evidence import checked, expand, located
from .planning import STRUCTURED
from .retrieval import retrieve
from .schemas import AnswerItem, ConversationContext, PolicyAnswerResponse
from .validation import checked_order, cite

MISSING = {
    "city": "请补充出差城市。",
    "verified_city": "请核实城市及所属省份。",
    "grade": "请补充费用发生时的职级。",
    "expense_date": "请提供具体的费用发生日期。",
    "question": "请说明要查询的费用或具体条款。",
}


@dataclass
class Finding:
    status: str
    text: str
    records: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    reason: str | None = None

    def signature(self):
        return (
            self.status,
            self.text,
            sorted(
                (e["key"], e["body"], e["version"], e["code"], str(e["links"]))
                for e in self.records
            ),
        )


def ask(fields):
    return Finding(
        "NEEDS_INPUT",
        "".join(MISSING[k] for k in fields),
        missing=fields,
        reason="CITY_UNVERIFIED"
        if fields[0] == "verified_city"
        else "MISSING_" + fields[0].upper(),
    )


def absent(reason="NO_APPLICABLE_CLAUSE"):
    return Finding("NO_BASIS", "没有足够的有效制度依据，请向财务核实。", reason=reason)


def conflict(records=None):
    return Finding(
        "CONFLICT",
        "适用依据存在冲突，请财务核实。",
        records or [],
        reason="STANDARD_CONFLICT",
    )


def describe(e, city):
    spec = Standard.model_validate(e["spec"])
    if spec.kind == "CITY":
        return (
            f"{city}按"
            + {"T1": "一线", "T2": "二线", "T3": "三线"}[spec.tier]
            + "城市标准。"
        )
    if spec.kind == "SEAT":
        domestic = re.split("国际[：:]|境外[：:]", spec.seat)[0].strip()
        return (
            f"{spec.grade}职级组的"
            + ("火车席别" if spec.expense == "TRAIN" else "境内乘机")
            + "规定为"
            + domestic.rstrip("。")
            + "。"
        )
    name = {
        "HOTEL": "住宿费",
        "MEAL_ALLOWANCE": "用餐补助",
        "LOCAL_TRANSPORT": "出差市内交通费",
    }[spec.expense]
    who = f"{spec.grade}职级组" if spec.grade != "*" else ""
    place = city if spec.expense != "MEAL_ALLOWANCE" else "境内"
    if spec.mode == "ACTUAL":
        return f"{place}{who}{name}按实际支出报销。"
    amount = f"{spec.fen // 100}" + (f".{spec.fen % 100:02d}" if spec.fen % 100 else "")
    return (
        f"{place}{who}{name}"
        + ("限额" if spec.mode == "CAP" else "定额")
        + f"为 {amount} 元/{spec.unit}。"
    )


def relevant_grade(req, u, day):
    if u.scenario:
        return u.scenario
    b = req.business
    if (
        b
        and b.verified
        and b.grade
        and b.expense_date
        and b.expense_date <= day <= (b.end_date or b.expense_date)
    ):
        return b.grade
    return (
        req.trusted_context.employee_grade if day >= req.trusted_context.today else ""
    )


async def single(req, u, target, day, item_id, session, settings, trace):
    if target.topic == "scope":
        return Finding(
            "OUT_OF_SCOPE",
            "这里仅处理本人境内常规差旅的制度咨询。其他业务请按相应流程办理。",
            reason="OUT_OF_SCOPE",
        )
    if u.missing and (
        u.missing != "city"
        or target.topic in STRUCTURED
        and target.fee in ("HOTEL", "LOCAL_TRANSPORT")
    ):
        return ask([u.missing])
    if len(target.query) > 160 and target.topic in ("article", "unknown"):
        return ask(["question"])
    if target.topic == "date":
        return ask(["question"])
    if not session.snap.release_id:
        return absent("NO_PUBLICATION")
    grade = relevant_grade(req, u, day)
    query = Query(day, target.fee, grade, u.city, u.province)
    rule = await session.resolve(query)
    catalog = await session.catalogue(day)
    partial = None
    if target.topic in STRUCTURED:
        trace.plans.append({"item_id": item_id, "plan": target.plan, "day": str(day)})
        if target.topic == "city":
            if not u.city:
                return ask(["city"])
            cities = await session.cities(day, u.city, u.province)
            if len(cities) > 1:
                await session.locate(cities)
                return conflict([e for e in cities if located(e, session.locations)])
            picked = cities[0] if cities else rule.get("city_basis")
            if not picked:
                return ask(["verified_city"])
            roots = [picked]
        else:
            if rule["status"] == "MISSING":
                return ask(rule["missing"])
            if rule["status"] == "AMBIGUOUS":
                alternatives = rule.get("conflicts", [])
                await session.locate(alternatives)
                return conflict(
                    [e for e in alternatives if located(e, session.locations)]
                )
            if not rule["standard"]:
                return absent("NO_STANDARD")
            picked = rule["standard"]
            roots = [e for e in (rule.get("city_basis"), picked) if e]
        text = "".join(describe(e, u.city) for e in roots)
    else:
        if target.topic == "unknown":
            if len(target.query) > 160:
                return ask(["question"])
            if not re.search(
                "差旅|补贴|费用|出差|酒店|住宿|火车|飞机|车票|发票|补助|报销|用餐|交通|打车",
                target.query,
            ):
                return Finding(
                    "OUT_OF_SCOPE",
                    "请询问境内常规差旅的五类费用或相关凭证要求。",
                    reason="OUT_OF_SCOPE",
                )
        roots = await retrieve(
            session, target, day, settings, trace, item_id, rule["clauses"]
        )
        if not roots:
            return absent()
        if len({e["key"] for e in roots}) != len(roots):
            await session.locate(roots)
            return conflict([e for e in roots if located(e, session.locations)])
        if target.topic == "article" and len(roots) > 6:
            return ask(["question"])
        text = "\n".join(e["body"].strip() for e in roots)
        if (
            target.topic == "water"
            and checked(roots[0])
            and re.search("截图|照片|复印|替代|代替|补开", target.query)
        ):
            partial = "条文未明确这些材料能否替代酒店水单，请财务核实。"
        if (
            target.topic == "deadline"
            and re.search(
                r"(?<!超)(?:恰|刚|正好|刚好)?满?(?:6|六)个月|12月31", target.query
            )
            and not re.search("超过|大于", target.query)
        ):
            partial = "恰满六个月或 12 月 31 日当天的边界未明确，请财务核实。"
        if target.topic == "time" and re.search(
            "余数|剩下|多出|跨日|跨天", target.query
        ):
            partial = "跨日后不足一天的余数如何计入补助，现有条文未明确，请财务核实。"
        if target.topic == "meals":
            if rule["standard"]:
                roots.append(rule["standard"])
                text = describe(rule["standard"], "") + text
            if not re.search("会议|培训", target.query) or "食宿" not in target.query:
                partial = "上述限制针对会议或培训期间统一安排食宿。普通出差供餐的扣减办法请财务核实。"
    records, issues = expand(catalog, roots)
    if "LINK_CONFLICT" in issues:
        return conflict()
    if issues:
        return absent("MISSING_REQUIRED_LINK")
    await session.locate(records)
    if not all(located(e, session.locations) for e in records):
        return absent("UNVERIFIABLE_SOURCE")
    for e in records:
        if e not in roots:
            text += "\n" + (describe(e, u.city) if e["spec"] else e["body"])
    if partial:
        return Finding(
            "NO_BASIS", text + "\n" + partial, records, reason="UNSPECIFIED_BOUNDARY"
        )
    return Finding("ANSWERED", text, records)


async def answer(req, u, session, model, settings, trace):
    c = req.trusted_context
    days = [u.start]
    if session.snap.release_id and not u.missing and (u.implicit or u.end > u.start):
        days += await session.boundaries(u.start, None if u.implicit else u.end)
    items = []
    claims = []
    refs = {}
    errors = []
    for idx, target in enumerate(u.targets, 1):
        latest = None
        for pos, day in enumerate(days):
            item_id = f"I{idx}" + (f".{pos + 1}" if pos else "")
            try:
                result = await single(
                    req, u, target, day, item_id, session, settings, trace
                )
            except PolicyError as exc:
                trace.warn(exc.code, item_id, True)
                errors.append(exc)
                latest = None
                continue
            sig = result.signature()
            if latest == sig:
                continue
            latest = sig
            if u.implicit and pos and result.status != "ANSWERED":
                if result.reason == "NO_STANDARD":
                    trace.warn("FUTURE_STANDARD_UNAVAILABLE", item_id)
                continue
            ids = []
            for e in result.records:
                i = e["entry_id"]
                if i not in refs:
                    refs[i] = cite(
                        e, session.locations[i], session.snap.release_id, len(refs) + 1
                    )
                ids.append(refs[i].citation_id)
            text = result.text
            if ids:
                prefix = f"{day} 起" if pos else f"{day} 适用"
                if u.scenario:
                    prefix += f"（假设职级 {u.scenario}）"
                text = prefix + "，" + text
            items.append(
                AnswerItem(
                    item_id=item_id,
                    topic=target.topic,
                    status=result.status,
                    answer_text=text,
                    citation_ids=ids,
                    missing_fields=result.missing,
                    reason_code=result.reason,
                    applicable_date=day if ids else None,
                )
            )
            if result.status == "ANSWERED" and target.topic not in STRUCTURED:
                claims.append(
                    {
                        "item_id": item_id,
                        "text": text,
                        "evidence_ids": ["E" + n[1:] for n in ids],
                    }
                )
    states = {i.status for i in items}
    if errors and "ANSWERED" not in states:
        raise errors[0]
    # One verified extract has no alternative ordering. Spend no generation call on it.
    if len(claims) > 1 and not errors:
        response = await model.call("answering", claims, trace)
        ordered = checked_order(claims, response, trace)
        by_id = {item.item_id: item for item in items}
        order = iter(by_id[x["item_id"]] for x in ordered)
        keys = {x["item_id"] for x in claims}
        items = [next(order) if item.item_id in keys else item for item in items]
    if "ANSWERED" in states:
        status = "PARTIAL" if errors or len(states) > 1 else "ANSWERED"
    else:
        status = next(
            s
            for s in ("CONFLICT", "NEEDS_INPUT", "NO_BASIS", "OUT_OF_SCOPE")
            if s in states
        )
    missing = sorted({m for i in items for m in i.missing_fields})
    parts = [i.answer_text + "".join(f"〔{x}〕" for x in i.citation_ids) for i in items]
    if errors:
        parts.append("部分制度查询暂时失败，请稍后重试。")
    if any(i.applicable_date and i.applicable_date > c.today for i in items):
        parts.append("未来日期按目前已发布的规定列示，出行前请复核是否有后续调整。")
    if not session.snap.release_id:
        trace.warn("NO_PUBLICATION")
    update = None
    if req.conversation_id and status != "OUT_OF_SCOPE":
        b = req.business
        update = ConversationContext(
            employee_id=c.employee_id,
            conversation_id=req.conversation_id,
            trip_id=b.trip_id if b else None,
            task_id=b.task_id if b else None,
            updated_at=c.request_time,
            city=u.city,
            scenario_grade=u.scenario,
            expense_date=None if u.implicit else u.start,
            end_date=None if u.implicit else u.end,
            targets=[(t.topic, t.fee) for t in u.targets if t.topic != "scope"],
            missing_fields=missing,
        )
    return PolicyAnswerResponse(
        request_id=c.request_id,
        status=status,
        release_id=session.snap.release_id,
        answer="\n".join(parts),
        items=items,
        citations=list(refs.values()),
        missing_fields=missing,
        clarification="".join(MISSING[m] for m in missing) or None,
        warnings=trace.warnings,
        context_update=update,
    )
