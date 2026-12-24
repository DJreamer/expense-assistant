"""python demo.py --case edit 。所有案例使用独立的临时数据库，离线运行。"""
import argparse
import json
import tempfile
from pathlib import Path
from workflow import Blocked, Workflow


CASES = ("edit", "normal", "over", "check", "cancel", "revoke", "skip", "repeat")


def show(flow, label):
    row, tools = flow.offer()
    names = [t["function"]["name"] for t in tools]
    print(f"\n{label} | {row['state']}  项目 {row['project']}  已生成版本数 {row['version']}")
    print("  本轮工具", ", ".join(names))
    return row, names


def run_agent(flow):
    """一次短执行。脚本模拟模型选择，运行时负责重新加载工具及执行。"""
    for turn in range(1, 5):
        row, names = show(flow, f"本次执行第 {turn} 轮")
        # 本课固定的任务是预检，用户有意生成草稿时再准备草稿。
        name = next((t for t in ("check_expense", "prepare_draft") if t in names), None)
        if not name:
            print("  结束本次执行，保留数据库中的业务状态。")
            return row
        result = flow.call(name, {}, row["revision"])
        print(f"  {name} →", json.dumps(result, ensure_ascii=False))
    raise RuntimeError("教学脚本超出轮次")


def expect_block(action):
    try:
        action()
    except Blocked as error:
        print("  已拦截", error)
        return str(error)
    raise AssertionError("应被拦截的请求意外通过")


def run_case(path, case):
    flow = Workflow(path, intent="check" if case == "check" else "prepare")
    row, _ = show(flow, "已收到 800 元住宿发票，缺少酒店水单")
    limit = flow.call("get_policy", {}, row["revision"])["limit_per_night_fen"]
    print(f"  查询制度 → {limit // 100} 元/晚。缺少明细，等待补充。")
    if case == "skip":
        expect_block(lambda: flow.call("prepare_draft", {}, row["revision"]))
        expect_block(lambda: flow.call("submit_expense", {}, row["revision"]))
        return flow

    # 模拟上次请求结束。新实例只靠数据库恢复状态。
    flow = Workflow(path)
    flow.upload("over" if case == "over" else "equal")
    row = run_agent(flow)
    if case == "over":
        print("  第 1 晚 450 元，超过上限。进入人工复核，不自动提交。")
        return flow
    if case == "check":
        print("  用户只要求预检，模型没有生成草稿的权限。")
        expect_block(lambda: flow.call("prepare_draft", {}, row["revision"]))
        return flow
    if case == "cancel":
        flow.cancel(row["revision"])
        expect_block(lambda: flow.confirm("D17", 1))
        return flow
    if case == "revoke":
        with flow.transaction() as db:
            db.execute("UPDATE task SET can_submit=0 WHERE id='T17'")
        expect_block(lambda: flow.confirm("D17", 1))
        return flow
    if case == "edit":
        print("\n用户将归属项目由 A 改为 B，旧确认立即失效。")
        flow.edit_project(1, "B")
        expect_block(lambda: flow.confirm("D17", 1))
        row = run_agent(flow)
        print("\n旧页面尝试确认 D17 v1")
        expect_block(lambda: flow.confirm("D17", 1))
        print("  当前模拟回执数", flow.receipt_count())

    print(f"\n用户在新请求中确认 D17 v{row['version']}")
    flow = Workflow(path)
    print("  本地回执", flow.confirm("D17", row["version"]))
    if case in ("edit", "repeat"):
        print("  重复点击", flow.confirm("D17", row["version"]))
    return flow


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, default="edit")
    parser.add_argument("--all", action="store_true", help="依次运行所有演练")
    args = parser.parse_args()
    for case_name in CASES if args.all else (args.case,):
        with tempfile.TemporaryDirectory() as tmp:
            print("离线案例", case_name)
            sample = run_case(Path(tmp)/"lesson.sqlite3", case_name)
            show(sample, "案例结束")
            print("  模拟回执数", sample.receipt_count())
