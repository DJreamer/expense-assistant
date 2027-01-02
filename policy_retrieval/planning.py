from .config import resource
from .domain import Target

TERMS = resource("synonyms.json")
STRUCTURED = {"standard", "flight", "city", "rail"}
SEARCH_TERMS = {
    "water": "水单",
    "provided": "提供住宿",
    "nights": "住宿天数",
    "boarding": "登机牌",
    "booking": "机票平台",
    "station": "机场",
    "driver": "司机",
    "meals": "统一安排食宿",
    "log": "出差日志",
    "approval": "出差申请单",
    "deadline": "完成报销",
    "xml": "XML",
    "invoice": "发票",
    "overspend": "超出标准",
    "refund": "退票费",
    "taxi": "出租车",
    "time": "不足一天",
    "general": "出差",
    "lost": "原始票据",
    "grade": "职级",
    "budget": "预算",
}


def plan(pairs, question):
    # Resolve exact facts first. A failed optional text lookup cannot mask them.
    pairs = sorted(pairs, key=lambda p: p[0] not in STRUCTURED)
    combined = any(t in STRUCTURED for t, _ in pairs) and len(pairs) > 1
    informal = any(w in question for w in TERMS["colloquial"])
    return [
        Target(
            topic,
            fee,
            question,
            "STRUCTURED"
            if topic in STRUCTURED
            else "COMBINED"
            if combined
            else "HYBRID"
            if informal or topic == "unknown"
            else "LEXICAL",
        )
        for topic, fee in pairs
    ]
