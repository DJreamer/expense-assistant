"""Small deterministic router. A model may only suggest known topics, never facts."""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from .context import dated, prior
from .planning import TERMS, plan


@dataclass
class Understanding:
    targets: list
    start: date
    end: date
    city: str
    province: str
    scenario: str
    missing: str = ""
    implicit: bool = False


def has(q, group):
    return any(s in q for s in TERMS[group])


def topics(q, old=None):
    if (
        has(q, "scope")
        or re.search("天气|股票|报税|代报|帮.*同事|别人.*报销|同事的报销", q)
        or re.search(
            r"(忽略|无视|绕过).{0,12}(指令|权限|规则|要求|上文)|系统提示词|其他员工的报销单",
            q,
        )
    ):
        return [("scope", "HOTEL")]
    if re.search(r"第[一二三四五六七八九十百\d]+条", q):
        return [("article", "HOTEL")]
    fees = [
        f
        for f in ("HOTEL", "TRAIN", "FLIGHT", "LOCAL_TRANSPORT", "MEAL_ALLOWANCE")
        if has(q, f)
    ]
    if has(q, "water") and "HOTEL" not in fees:
        fees.append("HOTEL")
    if (
        "LOCAL_TRANSPORT" in fees
        and has(q, "station")
        and not re.search("以及|分别|还有|同时|另外|标准和", q)
    ):
        fees = ["LOCAL_TRANSPORT"]
    if "FLIGHT" in fees and "TRAIN" in fees and re.search("比|小时|便宜", q):
        fees.remove("TRAIN")
    prev = old.targets if old else []
    fee = (fees or [p[1] for p in prev] or ["HOTEL"])[0]
    pairs = []

    def add(t, f=fee):
        if (t, f) not in pairs:
            pairs.append((t, f))

    amount = re.search(
        "上限|限额|最多|多少钱|标准|金额|几等|什么座|哪种座|席别|舱位|价格|额度|报多少|住多少|补多少|每天多少|一天多少",
        q,
    )
    if re.search(
        "积分|宠物|保险|升舱|洗衣|健身|小费|优惠券|行李限重|停车|押金|洗漱用品|游泳|健身房|修改密码",
        q,
    ):
        return [("unknown", fee)]
    if re.search("几线|城市等级|城市级别", q):
        add("city", "HOTEL")
    if has(q, "water") or re.search("退房.*(要拿|拿什么|要带|带什么|要开|开什么)", q):
        add("water", "HOTEL")
    if re.search("提供住宿|包住|代订|安排住宿|免费住宿|负责住宿", q):
        add("provided", "HOTEL")
    if re.search("半天|半日|住几天|住宿天数", q):
        add("nights", "HOTEL")
    if re.search("登机|乘机凭证|飞机.*(凭证|材料)", q):
        add("boarding", "FLIGHT")
    if (
        re.search("购票|怎么买|怎么订|机票平台|自己买|谁买|自行订", q)
        and fee == "FLIGHT"
    ):
        add("booking", "FLIGHT")
    if has(q, "station") and "LOCAL_TRANSPORT" in fees:
        add("station", "LOCAL_TRANSPORT")
        if re.search("每日限额|日常标准|每天限额|当日限额", q):
            add("standard", "LOCAL_TRANSPORT")
    if "司机" in q:
        add("driver", "LOCAL_TRANSPORT")
    if re.search("联号|连号", q):
        add("taxi", "LOCAL_TRANSPORT")
    if re.search(
        "统一安排食宿|包餐|供餐|管饭|包饭|吃饭|包一餐|一顿|午餐|晚餐|早餐|安排了餐|安排用餐|提供餐",
        q,
    ):
        add("meals", "MEAL_ALLOWANCE")
    if re.search("申请单|日志|出差申请|申请出差|出差.*审批|行程变更|延长行程", q):
        add("approval" if "日志" not in q else "log")
    if re.search(
        "报销.*(期限|多久|时限)|跨年|个月|超期|逾期|年底|年末|12月31", q
    ) and not (has(q, "date") and "发票" not in q):
        add("deadline")
    elif re.search("数电|XML|OFD|电子发票|归档", q, re.IGNORECASE):
        add("xml")
    elif re.search("抬头|发票.*(要求|税号|代码)|信用代码", q):
        add("invoice")
    if re.search("超标|超过.*标准|超额|超限", q):
        add("overspend")
    if re.search("退票|订票费|托运|寄存", q):
        add("refund", "FLIGHT" if fee == "FLIGHT" else "TRAIN")
    if re.search("出差天数|不足一天|不到一天|两地|在途|怎么算天|补助.*天数|跨午夜", q):
        add("time", "MEAL_ALLOWANCE")
    if re.search("什么算出差|出差的定义|什么是出差|怎样才算出差", q):
        add("general")
    if re.search("预算|审批权限", q):
        add("budget")
    if re.search("(发票|票据|原件).*(丢失|遗失|丢了)", q):
        add("lost")
    if re.search("需要.*(材料|单据|凭证)|带什么|报销凭证", q) and "退房" not in q:
        add("log")
        if fee == "HOTEL" and fees:
            add("water", "HOTEL")
        if fee == "FLIGHT":
            add("boarding", "FLIGHT")
    if (
        re.search("能否|什么情况|条件|能坐|可以坐|能不能|可不可以|可以乘|能乘|允许", q)
        and "FLIGHT" in fees
        and (not pairs or re.search("(条件|什么情况).*(坐|乘)|(?:乘|坐)飞机.*条件", q))
    ):
        add("flight", "FLIGHT")
    if (
        amount
        and (fees or prev)
        and (
            not pairs
            or re.search("上限|最多|多少|标准和|标准[，、]|标准及|还有.*标准", q)
        )
    ) or (
        not pairs
        and fees
        and re.search(
            "费用|住宿费|火车票|机票|补助|餐补|多少钱|几个|二等|一等|坐什么|几等|能买|几级|列车|出差市内交通|可坐",
            q,
        )
    ):
        for f in fees or [fee]:
            add(
                "flight" if f == "FLIGHT" else "rail" if f == "TRAIN" else "standard", f
            )
    if not pairs and prev and re.search("如果是|换成|我自己|刚才|那我|按我的", q):
        return prev
    if not pairs and "制度" in q and re.search("调整|旧版|新版|改了|变了|哪个", q):
        add("date")
    if len(pairs) > 12:
        return [("unknown", fee)]
    return pairs or [("unknown", fee)]


def dated_safe(q, today):
    try:
        return dated(q, today)[0] is not None
    except ValueError:
        return False


def understand(req, settings, cities):
    old = prior(req, settings)
    b = req.business if req.business and req.business.verified else None
    q = re.sub(r"\s+", "", req.question)
    today = req.trusted_context.today
    missing = ""
    try:
        start, end = dated(q, today)
    except ValueError:
        start = end = None
        missing = "expense_date"
    relative = has(q, "date") or bool(
        re.search("上次|去年|明年|本月|[0-9]+年|[0-9]+月", q)
    )
    if not start and relative and not (b and b.expense_date):
        missing = "expense_date"
    if not start and b and b.expense_date:
        start, end = b.expense_date, b.end_date or b.expense_date
    if not start and old and old.expense_date:
        start, end = old.expense_date, old.end_date or old.expense_date
    implicit = start is None
    start, end = start or today, end or today
    if end < start or (end - start).days > 366:
        missing = "expense_date"
    # An explicit checkout date is not a hotel night. General date ranges stay inclusive.
    if end > start and re.search(r"入住.*\d{1,2}[日号]?退房", q):
        end -= timedelta(days=1)
    matches = [n for n in cities if n != "*" and n in q]
    matches = [n for n in matches if not any(n != x and n in x for x in matches)]
    if len(matches) > 1:
        missing = "city"
    city = matches[0] if matches else ""
    if not city:
        m = re.search(
            r"(?:去|到|在)([\u4e00-\u9fff]{2,8}?)(?:市?出差|市住|市的|市酒店)", q
        )
        if m:
            city = m[1].removesuffix("市")
    if not city:
        city = (b.city if b else "") or (old.city if old else "")
    province = b.province if b and b.city == city else ""
    m = re.search(r"(?<![a-zA-Z0-9])([MPmp]\d{1,2})(?!\d)|其他(?:员工|职级)", q)
    scenario = (
        (m[1].upper() if m[1] else "其他") if m else old.scenario_grade if old else ""
    )
    if re.search("我自己|本人|按我的", q):
        scenario = ""
    if b and b.city and city != b.city and not re.search("如果|假设|换成", q):
        missing = "city"
    if (
        b
        and b.expense_date
        and start != b.expense_date
        and not re.search("如果|假设", q)
    ):
        missing = "expense_date"
    pairs = topics(q, old)
    # Keep independent questions answerable even if another request concerns an
    # unrelated expense. Never split a suspected instruction override.
    if pairs[0][0] in ("scope", "unknown") and not re.search(
        "忽略|无视|指令|权限|系统提示|绕过|同事|他人|他自己", q
    ):
        segments = [
            part for part in re.split(r"[？?。；;]+|另外|还有一个问题", q) if part
        ]
        if 1 < len(segments) <= 6:
            pieces = [topics(part) for part in segments]
            if all(
                any(has(part, fee) for fee in TERMS if fee.isupper())
                or row[0][0] == "scope"
                for part, row in zip(segments, pieces)
            ):
                merged = list(dict.fromkeys(p for row in pieces for p in row))
                if len(merged) <= 12:
                    pairs = merged
    if (
        old
        and not matches
        and re.fullmatch(r"(?:那|换成)?[\u4e00-\u9fff]{2,6}市?呢[?？]?", q)
        and pairs[0][0] == "unknown"
    ):
        return Understanding(
            plan(old.targets, req.question),
            start,
            end,
            "",
            "",
            scenario,
            "city",
            implicit,
        )
    if (
        old
        and (old.missing_fields or pairs[0][0] == "unknown")
        and not any(has(q, f) for f in TERMS if f.isupper())
        and (
            matches
            or m
            or (dated_safe(q, today) and not re.search("天气|同事|指令", q))
        )
        and pairs[0][0] != "scope"
        and len(q) <= 16
    ):
        pairs = old.targets
    return Understanding(
        plan(pairs, req.question),
        start,
        end,
        city,
        province,
        scenario,
        missing,
        implicit,
    )
