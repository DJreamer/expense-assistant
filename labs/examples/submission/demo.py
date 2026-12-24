"""所有案例使用临时目录和模拟数据，不访问网络。"""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from crash import POINTS, restart
from finance import Finance
from race import race
from recovery import tick
from submission import Service

NAMES = {
    "race": "两台设备同时确认同一版草稿",
    "lost": "财务端已建单，回执丢失",
    "before": "请求没送到，默认只查单",
    "resend": "请求没送到，允许按原号补发",
    "hidden": "财务端已建单，前两次查单暂时不可见",
    "unguarded": "查询暂时不可见，财务端不支持去重",
    "offline": "财务端已建单，连续三次查单超时",
    "restart": "进程在不同位置中断",
}


def compare():
    print("  本地策略      财务去重    本地记录   发出提交   财务建单    两次点击返回")
    for first in (False, True):
        for dedupe in (False, True):
            with TemporaryDirectory() as folder:
                r = race(Path(folder), claim_first=first, dedupe=dedupe)
            title = "先登记再发" if first else "先查后发  "
            print(f"  {title}    {'有' if dedupe else '无'}          {r['local']} 条"
                  f"       {r['sends']} 次       {len(r['receipts'])} 张"
                  f"        {' / '.join(r['replies'])}")


def show(now, service, item, *, counters=True):
    downstream = service.finance
    extra = (f" | 累计发送 {len(downstream.sent)} 次 | 累计查询 {len(downstream.queries)} 次"
             if counters else "")
    print(f"  t={now:2d}s | {item['status']:13} | {item['last_event']:15} | "
          f"本地回执 {item['receipt'] or '--'}{extra} | 财务端 {len(downstream.receipts())} 张")


def recover_case(case, folder):
    hidden = case in ("hidden", "unguarded")
    lookups = ("hidden", "hidden") if hidden else (("offline",) * 3 if case == "offline" else ())
    finance = Finance(folder / "finance.db", dedupe=case != "unguarded", lookups=lookups)
    service = Service(folder / "app.db", finance)
    fault = "before" if case in ("before", "resend") else "lost"
    allow = case in ("resend", "hidden", "unguarded", "offline")
    item = service.confirm(fault=fault)
    print("  原请求号", item["request_id"])
    show(0, service, item)
    for now in (5, 15, 35):
        item = tick(service, now, allow_replay=allow)
        show(now, service, item)
        if item["status"] in {"SUBMITTED", "MANUAL_REVIEW"}:
            break


def restart_case():
    for point in POINTS:
        with TemporaryDirectory() as folder:
            print("  中断点", "本地已登记，尚未发送" if point == "after_claim"
                  else "财务已建单，应用尚未保存回执")
            service = restart(Path(folder), point)
            show(0, service, service.view(), counters=False)
            for now in (5, 15, 35):
                item = tick(service, now, allow_replay=True)
                show(now, service, item, counters=False)
                if item["status"] == "SUBMITTED":
                    break


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    options = cli.add_mutually_exclusive_group()
    options.add_argument("--case", choices=NAMES, default="race")
    options.add_argument("--all", action="store_true")
    args = cli.parse_args()
    for name in NAMES if args.all else (args.case,):
        print(f"\n离线案例 {name} · {NAMES[name]}")
        if name == "race":
            compare()
        elif name == "restart":
            restart_case()
        else:
            with TemporaryDirectory() as folder:
                recover_case(name, Path(folder))


if __name__ == "__main__":
    main()
