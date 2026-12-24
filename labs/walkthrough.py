"""单任务演示。工具调用与用户点击由脚本模拟，无网络请求或对外提交。"""
import argparse,asyncio,json,sys
from pathlib import Path
from tempfile import TemporaryDirectory
base=Path(__file__).resolve().parent
sys.path[:0]=[str(base/"eval"),str(base/"examples"/"tools")]
from ranking import DOCS, SAMPLES, eligible, rank
from score import cached_scorer
from scope_v2 import answer_v2
from evidence import validate,cite
from harness import Harness
from business import Workflow,Blocked
from submission import Finance,confirm,reconcile

def limits(city,role,nights):
    result=[]
    for night in nights:
        q=dict(city=city,role=role,night=night)
        rows=[d for d in DOCS.values() if d["kind"]=="limit" and eligible(q,d)]
        if not city or not role or len(rows)!=1 or rows[0]["unit"]!="元/人/晚":
            raise ValueError("需人工确认适用标准")
        result.append(rows[0]["amount_yuan"]*100)
    return tuple(result)

async def example(case,root,log=print):
    app,backend=root/"app.db",root/"finance.db"
    q=SAMPLES["Q02"]
    cap=limits(q["city"],q["role"],[q["night"],"2026-07-02"])
    flow=Workflow(app,over=case=="over",limits=cap)
    finance=Finance(backend)
    log("上海 · 普通员工 · 7 月 1 日起住两晚，金额合计 800 元")
    log("逐晚上限（元）",*(n//100 for n in cap))
    async def lookup(city):
        if city!=q["city"]:raise ValueError("演示仅有一条上海行程")
        chosen=rank(q,cached_scorer(),depth=8,pool=8,keep=5)["selected"]
        a=answer_v2(q,chosen)
        validate(q,chosen,a["claims"])
        return {"status":a["status"],"quotes":[[c["quote"],cite(c)] for c in a["claims"]],"message":a["message"]}
    async def tool(h,cid,name,scope="prepare",**args):
        row=flow.get()
        payload=[dict(id=cid,type="function",function=dict(name=name,arguments=json.dumps(args,ensure_ascii=False)))]
        result=await h.invoke(payload,revision=row["revision"],scope=scope)
        if result["next"]=="STOP":raise RuntimeError(result)
        log(" ",row["state"],"→",name,"→",flow.get()["state"])
        return result
    h=Harness(flow)
    await tool(h,"a","check_expense")
    if flow.get()["state"]=="REVIEW":
        log("第一晚超标，转复核。模拟财务端单据",finance.count())
        return "REVIEW",finance.count()
    await tool(h,"b","prepare_draft")
    card=(await tool(h,"c","request_confirmation"))["card"]
    before=flow.get()
    log("确认前插入只读提问",q["question"])
    p=await tool(Harness(flow,policy_service=lookup,timeout=2),"q","get_policy",scope="query",city=q["city"])
    r=json.loads(p["messages"][0]["content"])
    if before!=flow.get() or finance.count()!=0:raise RuntimeError("查询修改了业务数据")
    for text,source in r["quotes"]:log(" ",text,source)
    if r["status"]!="ANSWER" or case=="hold":
        log("等待本人确认，模拟财务端单据",finance.count())
        return flow.get()["state"],finance.count()
    if case=="stale":
        flow.edit_project(card["version"],"B")
        revised=Harness(flow)
        await tool(revised,"x","check_expense")
        await tool(revised,"y","prepare_draft")
        new_card=(await tool(revised,"z","request_confirmation"))["card"]
        log("修改项目后生成了第",new_card["version"],"版草稿，随后点击旧确认卡")
    try:
        a=confirm(flow,finance,card["draft_id"],card["version"],fault=case if case in ("before","lost") else None)
    except Blocked as e:
        if case!="stale" or str(e)!="STALE_DRAFT":raise
        log("模拟用户已修改项目，旧版确认被拒绝",str(e))
        return str(e),finance.count()
    log("模拟本人点击确认",a["request_id"],a["state"])
    second=confirm(flow,finance,card["draft_id"],card["version"])
    log("再次点击，沿用原请求号",second["state"])
    final=reconcile(Workflow(app,limits=cap),Finance(backend))
    log("查原单",final["state"],"回执",final["receipt"] or "暂无","模拟财务端单据",finance.count())
    return final["state"],finance.count()
def play(case,log=print):
    with TemporaryDirectory() as root:
        return asyncio.run(example(case,Path(root),log))
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case",choices=["hold","lost","before","over","normal","stale"],default="lost")
    play(p.parse_args().case)
