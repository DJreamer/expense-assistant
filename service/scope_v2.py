"""第一轮分流测试后补充客运词。同批回归只验证修补。"""
import re
from expense_scope import route,LODGING,guarded_answer
EXTRA=re.compile("大巴|长途汽车|客运班车|长途客车")
def route_v2(text):
    if EXTRA.search(text) and not LODGING.search(text):return "ABSTAIN"
    return route(text)
def answer_v2(q,selected):
    if route_v2(q["question"])!=route(q["question"]):
        return dict(status="ABSTAIN",claims=[],message="本库只覆盖住宿费用，无法确认客运报销标准。")
    return guarded_answer(q,selected)
