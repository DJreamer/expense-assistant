"""在独立的教学子进程中中断一次确认。父进程会重新打开同一对临时数据库。"""
import os
from pathlib import Path
import subprocess
import sys

from finance import Finance
from submission import Service

STOP_CODE = 23
POINTS = ("after_claim", "after_finance")


def restart(folder, point):
    if point not in POINTS:
        raise ValueError(point)
    child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                            str(folder), point], timeout=20)
    if child.returncode != STOP_CODE:
        raise RuntimeError(f"子进程退出码异常 {child.returncode}")
    return Service(folder / "app.db", Finance(folder / "finance.db"))


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[2] not in POINTS:
        raise SystemExit("请通过 python demo.py --case restart 运行")
    directory, stage = Path(sys.argv[1]), sys.argv[2]

    def stop_here(point):
        if point == stage:
            os._exit(STOP_CODE)  # 仅退出当前演练子进程，模拟突然中断

    app = Service(directory / "app.db", Finance(directory / "finance.db"))
    app.confirm(checkpoint=stop_here)
