"""在独立 Python 进程运行各组测试，避免同名模块冲突。"""
import os,sys,subprocess
from pathlib import Path
base=Path(__file__).resolve().parent
for sub in [".","examples/loop","examples/state","examples/tools","examples/submission","examples/ingestion"]:
    print("\n==",sub,"==",flush=True)
    subprocess.run([sys.executable,"-B","-m","unittest","discover","-v"],cwd=base/sub,check=True,
                   env={**os.environ,"PYTHONIOENCODING":"utf-8"})
