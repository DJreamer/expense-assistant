"""python demo.py --case lost。仅使用 Python 标准库。"""
import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from business import Blocked, Workflow, transaction
from harness import Harness
from submission import Finance, confirm, reconcile


CASES = ("normal","lost","before","repeat","stale","revoke","over","readonly","skip",
         "bad_args","mixed","invented","retry")


def call(cid, name, **kwargs):
    return {"id": cid, "type": "function", "function": {
        "name": name, "arguments": json.dumps(kwargs, ensure_ascii=False)}}


async def demo(base, case):
    app, backend = base/"app.db", base/"finance.db"
    flow = Workflow(app, over=case == "over")
    finance = Finance(backend)
    counter = 0

    async def policy(city):
        nonlocal counter
        counter += 1
        if counter == 1:
            await asyncio.sleep(0.2)
        return {"city":city, "limit_fen":40000}

    h = Harness(flow, policy_service=policy) if case == "retry" else Harness(flow)

    async def send(*calls, scope="prepare"):
        row = flow.get()
        i = len(h.audit)
        result = await h.invoke(list(calls), revision=row["revision"], scope=scope)
        names = [c["function"]["name"] for c in calls]
        print(f"  {row['state']} → {', '.join(names)} → {flow.get()['state']}")
        for event in h.audit[i:]:
            print("    ", *event)
        if "card" in result:
            print("  返回确认卡，模型本轮结束", result["card"])
        elif "messages" in result:
            for msg in result["messages"]:
                print("  回填", msg["tool_call_id"], msg["content"])
        return result

    print("\n离线案例", case)
    if case == "retry":
        return await send(call("q1", "get_policy", city="上海"), scope="query")
    if case == "invented":
        return await send(call("m1", "submit_expense", confirmed=True))
    if case == "mixed":
        return await send(call("m1","check_expense"), call("m2","prepare_draft"))
    if case == "skip":
        return await send(call("m1","prepare_draft"))
    if case == "bad_args":
        return await send(call("m1","check_expense", total_fen=1))
    await send(call("c1", "check_expense"))
    if case == "over":
        print("  超标，暂停自动办理。")
        return
    if case == "readonly":
        return await send(call("c2","prepare_draft"), scope="query")
    await send(call("c2", "prepare_draft"))
    result = await send(call("c3", "request_confirmation"))
    card = result["card"]
    print("  此时财务端单据数", finance.count())
    if case == "stale":
        flow.edit_project(1, "B")
        h = Harness(flow)  # 用户修改了草稿，这是一次新执行
        await send(call("c4","check_expense"))
        await send(call("c5","prepare_draft"))
    if case == "revoke":
        with transaction(app) as db:
            db.execute("UPDATE tasks SET can_submit=0")
    try:
        fault = case if case in ("lost","before") else None
        print("  用户点击确认", confirm(flow, finance, card["draft_id"], card["version"], fault=fault))
        print("  确认后财务端单据数", finance.count())
        if case == "repeat":
            print("  再点一次", confirm(flow, finance, "D17", 1))
        if fault:
            print("  重建对象后按原请求号查单", reconcile(Workflow(app), Finance(backend)))
    except Blocked as problem:
        print("  用户操作被拦截", problem)
    print("  最终状态", flow.get()["state"], "| 财务端单据数", finance.count())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, default="lost")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    for selected in CASES if args.all else (args.case,):
        with tempfile.TemporaryDirectory() as directory:
            asyncio.run(demo(Path(directory), selected))
