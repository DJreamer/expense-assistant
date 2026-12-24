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
if __name__=="__main__":
    from regression import compare,describe
    results,probes=compare()
    describe(results,probes)
    assert all(route_v2(r["question"])==r["route"] for r in results)
    print("补入客运用语后，同一批分流题回归通过",sum(route_v2(r["question"])==r["expected"] for r in probes),"/",len(probes))
