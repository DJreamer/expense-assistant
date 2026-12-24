"""直接调用主服务的业务层，只写临时数据，不访问网络。"""

import argparse
import json
import multiprocessing
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock

HERE = Path(__file__).resolve().parent
SERVICE = HERE.parent / "service"
sys.path.insert(0, str(SERVICE))
from ledger import initialize, Lab, Problem
from runtime import Runtime


def check(ok, diagnostic):
    if not ok:
        raise AssertionError(diagnostic)


def setup(root):
    initialize(root, "normal")
    app = Lab(root)
    raw = (SERVICE / "samples" / "training.pdf").read_bytes()
    refs = {part: app.upload(part, raw)["file_id"] for part in ("invoice", "folio_a", "folio_b")}
    first = Runtime(app).execute(
        dict(client_id="p1", intent="prepare", invoice=refs["invoice"], folio=refs["folio_a"])
    )["task"]
    check(first["state"] == "WAIT_CONFIRM" and first["revision"] == 1, first)
    return refs


def count_submit(app, calls, guard):
    # 在调用端计数，不能从去重后的 orders 行数倒推调用数。
    submit = app.finance.submit

    def observe(key, snapshot, fault):
        with guard:
            calls.append(key)
        return submit(key, snapshot, fault)

    app.finance.submit = observe


def race(root):
    """让两次确认都通过首次检查，在复验结束后同时竞争本地登记。"""
    setup(root)
    gate = Barrier(2, timeout=12)
    guard = Lock()
    calls = []

    def click(_):
        app = Lab(root)
        count_submit(app, calls, guard)
        original = app.verify

        def verify(*args):
            result = original(*args)
            gate.wait()
            return result

        app.verify = verify
        return app.confirm(1, 1)["request_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(click, range(2)))
    app = Lab(root)
    row = dict(
        confirmations=len(ids),
        different_keys=len(set(ids)),
        actions=app.state()["counts"]["actions"],
        submit_calls=len(calls),
        orders=app.finance.count(),
    )
    check(
        ids == [calls[0]] * 2 and all(v == 1 for k, v in row.items() if k != "confirmations"), row
    )
    return row


def edit_in_flight(root):
    """旧确认查完 v1，在复验结束和第二次读取之间，把房费 400+400 改成 450+350。"""
    refs = setup(root)
    app = Lab(root)
    edit, resume = Event(), Event()
    calls = []
    count_submit(app, calls, Lock())
    verify = app.verify

    def pause(*args):
        result = verify(*args)
        check(result["state"] == "CHECKED", result)
        edit.set()
        check(resume.wait(timeout=12), "等待修改超时")
        return result

    app.verify = pause
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(app.confirm, 1, 1)
        try:
            check(edit.wait(timeout=12), "未进入复验")
            new = Runtime(Lab(root)).execute(
                dict(client_id="p2", intent="prepare", task_id=1, revision=1, folio=refs["folio_b"])
            )["task"]
        finally:
            resume.set()
        try:
            pending.result(timeout=12)
        except Problem as ex:
            rejected = ex.code
        else:
            rejected = "CONFIRMED"
    row = dict(
        revision=new["revision"],
        state=new["state"],
        old_card=rejected,
        actions=app.state()["counts"]["actions"],
        submit_calls=len(calls),
        orders=app.finance.count(),
    )
    check(tuple(row.values()) == (2, "FINANCE_REVIEW", "STALE_CARD", 0, 0, 0), row)
    return row


def child(root, sent):
    """子进程在两个事务之间按指定位置退出。不更改库中的状态。"""
    app = Lab(root)
    submit = app.finance.submit

    def interrupt(key, snapshot, fault):
        if sent:
            check(submit(key, snapshot, fault) == "R1", "模拟端未成功建单")
            raise SystemExit(32)
        raise SystemExit(31)

    app.finance.submit = interrupt
    app.confirm(1, 1)


def stopped(root, sent):
    setup(root)
    process = multiprocessing.get_context("spawn").Process(target=child, args=(root, sent))
    process.start()
    process.join(30)
    if process.is_alive():
        process.terminate()
        process.join()
        raise TimeoutError("子进程未退出")
    check(process.exitcode == (32 if sent else 31), process.exitcode)
    process.close()
    app = Lab(root)
    original = app.state()["tasks"][0]
    result = app.reconcile(1)
    row = dict(
        on_reopen=original["state"],
        after_lookup=result["state"],
        receipt=result["receipt"],
        orders=app.finance.count(),
    )
    expected = (
        ("SUBMITTING", "SUBMITTED", "R1", 1) if sent else ("SUBMITTING", "RECONCILING", None, 0)
    )
    check(tuple(row.values()) == expected and original["request_id"] == result["request_id"], row)
    return row


def main():
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--rounds", type=int, default=10, help="并发实验重复次数，1 至 100")
    cmd.add_argument("--write", type=Path, help="可选，另存 JSON 记录")
    args = cmd.parse_args()
    if not 1 <= args.rounds <= 100:
        cmd.error("--rounds 取值为 1 至 100")
    with TemporaryDirectory() as folder:
        root = Path(folder)
        runs = [race(root / str(i)) for i in range(args.rounds)]
        edited = edit_in_flight(root / "edit")
        before = stopped(root / "before", False)
        saved = stopped(root / "saved", True)
    print(f"同一版双击确认，{len(runs)} 轮均为 2 次确认、1 次模拟财务调用、1 张单。")
    print("确认途中换水单", edited)
    print("登记后、调用财务前退出", before)
    print("财务落单后、应用回填前退出", saved)
    if args.write:
        report = dict(concurrent=runs, edit=edited, before=before, saved=saved)
        args.write.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    main()
