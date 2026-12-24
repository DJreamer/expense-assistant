"""固定问句可以重放真实检索和打分。可选的实时模式只调用本机 BGE 模型。"""

import json, os, subprocess, sys
from functools import lru_cache
from pathlib import Path
from threading import Lock
from checks import TRIP, POLICY
from ledger import Problem, require
from ranking import SAMPLES, DOCS, rank, fuse
from score import cached_scorer, local_scorer, pair_key, REPO, REV
from scope_v2 import answer_v2
from evidence import validate, cite

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
QUESTIONS = {
    "limit": "上海普通员工住酒店，一晚能报多少钱？",
    "documents": "住宿发票和水单都要带吗？有一晚超标怎么办？",
    "offset": "一晚省下来的住宿额度能补到另一晚吗？",
    "meal": "出差时晚餐限额是多少？",
}
LOCK = Lock()
if list(DOCS.values()) != POLICY:
    raise ValueError("两套制度版本不一致")


@lru_cache(maxsize=1)
def models():
    sys.path.insert(0, str(ROOT / "live"))
    from encode import encoder

    return (
        encoder(Path(os.getenv("EXPENSE_EMBED", MODELS / "embed"))),
        local_scorer(Path(os.getenv("EXPENSE_RERANK", MODELS / "rerank"))),
    )


def live_recall(questions):
    embed, score = models()
    queries = [
        dict(
            id=key,
            question=q,
            night=TRIP["start"],
            city=TRIP["city"],
            role=TRIP["role"],
            features=embed(q, True),
        )
        for key, q in questions.items()
    ]
    payload = json.dumps(queries, ensure_ascii=False).encode()
    out = subprocess.check_output(
        ["node", str(ROOT / "live" / "batch.mjs")], input=payload, timeout=30
    )
    return json.loads(out), score


def search(text, live=False):
    if live:
        try:
            with LOCK:
                batch, score = live_recall({"ask": text})
                q = batch[0]
                rows = rank(q, score, depth=8, pool=8, keep=5)
        except (
            OSError,
            ValueError,
            ImportError,
            subprocess.SubprocessError,
            RuntimeError,
            SystemExit,
        ) as e:
            raise Problem("LIVE_RAG_UNAVAILABLE", 503) from e
    else:
        key = next((k for k, v in QUESTIONS.items() if v == text), None)
        require(key and key in SAMPLES, "USE_DEMO_QUESTION", 422)
        q = SAMPLES[key]
        require(
            q["question"] == text
            and q["night"] == TRIP["start"]
            and q["city"] == TRIP["city"]
            and q["role"] == TRIP["role"],
            "STALE_CACHE",
        )
        rows = rank(q, cached_scorer(), depth=8, pool=8, keep=5)
    a = answer_v2(q, rows["selected"])
    validate(q, rows["selected"], a["claims"])
    return dict(
        status=a["status"],
        message=a["message"],
        evidence=[
            dict(
                quote=c["quote"],
                source=cite(c),
                chunk=c["chunk_id"],
                page=DOCS[c["chunk_id"]]["page"],
                version=DOCS[c["chunk_id"]]["version"],
            )
            for c in a["claims"]
        ],
        rag=dict(
            mode="live" if live else "replay",
            dense=len(q["dense"]),
            lexical=len(q["lexical"]),
            fused=len(rows["fused"]),
            scored=len(rows["scored"]),
            kept=len(rows["selected"]),
        ),
    )


def rebuild():
    batch, scorer = live_recall(QUESTIONS)
    pairs = {}
    for q in batch:
        for item in fuse(q["dense"], q["lexical"])[:8]:
            body = DOCS[item["chunk_id"]]["text"]
            pairs[pair_key(q["question"], body)] = scorer(q["question"], body)
    for f, obj in [
        ("retrieval8.json", batch),
        ("scores.json", dict(model=REPO, revision=REV, output="logits", pairs=pairs)),
    ]:
        (ROOT / "data" / f).write_text(
            json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(len(batch), "questions,", len(pairs), "score pairs")


if __name__ == "__main__":
    rebuild()
