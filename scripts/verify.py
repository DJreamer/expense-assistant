"""Run each suite in a fresh process. Optional HTTP demos never contact external services."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(folder, *args):
    print(f"\n[{folder}] python -B {' '.join(args)}", flush=True)
    subprocess.run(
        [sys.executable, "-B", *args], cwd=ROOT / folder,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=True,
    )


def check_policy():
    """Keep the sample ingestion output, service and evaluation corpus in sync."""
    paths = [
        "labs/examples/ingestion/output/chunks.json",
        "service/samples/policy.json",
        "service/data/chunks.json",
        "service/live/data/chunks.json",
        "labs/eval/data/chunks.json",
        "labs/eval/live/data/chunks.json",
    ]
    reference = json.loads((ROOT / paths[0]).read_text("utf-8"))
    for name in paths[1:]:
        if json.loads((ROOT / name).read_text("utf-8")) != reference:
            raise ValueError(f"Policy mismatch: {name} vs {paths[0]}")
    print(f"Policy snapshots agree ({len(reference)} chunks).", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http", action="store_true", help="Include HTTP restarts and crash probes")
    opts = parser.parse_args()
    check_policy()
    run("service", "-m", "unittest", "discover", "-v")
    run("labs", "verify.py")
    if opts.http:
        for case in ("normal", "lost", "before"):
            run("service", "http_demo.py", "--case", case)
        run("scripts", "probe.py", "--rounds", "3")
    print("\nAll requested checks passed.", flush=True)


if __name__ == "__main__":
    main()
