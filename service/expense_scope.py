"""增加一个费用范围检查。只用于已选中住宿制度工具的场景。"""
import re
from evidence import answer

# 费用科目和交通背景分开。单说“坐高铁”与明确询问“高铁票”含义不同。
OTHER_FEE=re.compile(
    r"车票|机票|飞机票|船票|火车票|高铁票|登机费|改签费|交通费|差旅交通"
    r"|燃油费|加油费|里程费|油费|过路费|过桥费|通行费|停车费|租车费|打车费|出租车费"
    r"|餐费|餐饮|早餐|早饭|午餐|午饭|晚餐|晚饭|伙食|餐补|招待费|通讯费|快递费|办公费"
    r"|签证费|培训费|会务费|行李托运|托运费|出差补贴|出差补助")
TRIP=re.compile(r"坐车|高铁|动车|航班|飞机|出租车|火车|网约车|打车|巴士|公交|地铁|吃饭|用餐")
LODGING=re.compile(r"住宿|宾馆|酒店|客房|房价|房费|订房|住店|入住|水单|民宿|旅馆|旅店|住一晚|住一宿|住几晚")
# 明确排除的费用只在简单短句中忽略。未覆盖的表达可能误判，保持转人工或澄清的路径。
OMIT=re.compile(r"(?:不算|不含|不问|不包含|排除|除去|不计|不考虑)(?:这笔|当天的)?(?:"+OTHER_FEE.pattern+r")")
def route(text):
    short=OMIT.sub("",text)
    hotel=bool(LODGING.search(short))
    specific=bool(OTHER_FEE.search(short))
    if specific and hotel:
        return "CLARIFY"
    if specific or (TRIP.search(short) and not hotel):
        return "ABSTAIN"
    return "ALLOW"

def guarded_answer(q, selected):
    # 不传入测试标签、题号、预期状态、标准答案。ALLOW 也不表示必定能回答。
    decision=route(q["question"])
    if decision=="ALLOW":return answer(q,selected)
    if decision=="ABSTAIN":
        return {"status":decision,"claims":[],"message":"这套制度只覆盖差旅住宿，无法确认其他费用的标准。"}
    return {"status":decision,"claims":[],"message":"这次查询包含住宿和其他费用。请单独说明需要核对的住宿项目。"}
