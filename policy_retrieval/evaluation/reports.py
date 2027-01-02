"""Local-only audit output for the fixed, non-production fixtures."""

import csv
import hashlib
import json
import platform
import subprocess
from importlib.metadata import version

from policy_retrieval.config import ROOT


def revision():
    try:

        def git(*args):
            return subprocess.check_output(
                ["git", *args],
                cwd=ROOT,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            ).strip()

        return {
            "commit": git("rev-parse", "HEAD"),
            "dirty": bool(git("status", "--porcelain")),
        }
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None}


def write_reports(folder, report, records):
    folder.mkdir(exist_ok=True, parents=True)

    def save(name, payload):
        (folder / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )

    files = [
        f
        for p in (ROOT, ROOT.parent / "knowledge_ingestion")
        for f in p.rglob("*")
        if not any(part.startswith(".") for part in f.relative_to(p).parts)
        and f.is_file()
        and f.suffix in (".json", ".py", ".md", ".sql", ".jsonl")
        and f.name != "access.json"
    ]
    save(
        "manifest.json",
        {
            **revision(),
            "python": platform.python_version(),
            "os": platform.system(),
            "packages": {
                n: version(n)
                for n in ("onnxruntime", "sqlalchemy", "jieba", "psycopg", "fastapi")
            },
            "sha256": {
                f.relative_to(ROOT.parent).as_posix(): hashlib.sha256(
                    f.read_bytes()
                ).hexdigest()
                for f in sorted(files)
            },
            "setup": "FIN 2025-08-21 + simulated 2026-07-01 hotel adjustment",
            "clock": "2026-06-26",
            "scope": "demo",
        },
    )
    save("summary.json", report)
    with (
        (folder / "cases.jsonl").open("w", encoding="utf8") as stream,
        (folder / "audit.csv").open("w", encoding="utf-8-sig", newline="") as csv_file,
    ):
        writer = csv.writer(csv_file)
        writer.writerow(["id", "group", "ok", "passed_steps", "steps", "ms", "error"])
        for r in records:
            stream.write(json.dumps(r, ensure_ascii=False) + "\n")
            writer.writerow(
                [
                    r["id"],
                    r["group"],
                    r["ok"],
                    sum(r["checks"]),
                    len(r["checks"]),
                    r["ms"],
                    r.get("error", ""),
                ]
            )

    errors = [
        f"- {r['id']}  {r.get('error', '固定断言失败')}" for r in records if not r["ok"]
    ]
    (folder / "errors.md").write_text(
        "# 待查案例\n\n" + "\n".join(errors or ["无失败案例。"]) + "\n", encoding="utf8"
    )
    lines = [
        f"# {report['split']} · {report['strategy']} 固定场景回归",
        "",
        f"通过 {report['passed']} / {report['total']} 个场景，其中依据明细通过 {report['basis_lines_passed']} / {report['basis_lines']} 笔。",
        "以完整场景为单位。采用模拟身份与关闭生成配置。未评估真人语义质量和生产负载。",
        "",
        "| 分组 | 通过 | 总数 |",
        "|---|---:|---:|",
        *[
            f"| {group} | {s['passed']} | {s['total']} |"
            for group, s in report["groups"].items()
        ],
        "",
        "| 原始候选 | 至少一项命中 | 取齐 | 题数 | 宏平均召回率 |",
        "|---|---:|---:|---:|---:|",
        *[
            f"| Top-{k} | {s['hits']} | {s['all']} | {s['n']} | {s['recall']:.4f} |"
            for k, s in report["retrieval"].items()
        ],
    ]
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")
