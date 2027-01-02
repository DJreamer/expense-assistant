"""Report explicit denominators. A scenario with missing turns cannot pass."""

from collections import Counter
from math import ceil


def summary(records):
    total = len(records)
    passes = sum(r["ok"] for r in records)
    failures = [r["id"] for r in records if not r["ok"]]
    duration = sorted(r["ms"] for r in records)
    counts = Counter(r["group"] for r in records)
    scores = {
        g: {"passed": sum(r["ok"] for r in records if r["group"] == g), "total": n}
        for g, n in counts.items()
    }
    text = [r for r in records if r.get("keys")]
    retrieval = {}
    for k in (1, 3, 5):
        ratios = [
            len(set(r.get("ranked", [])[:k]) & set(r["keys"])) / len(set(r["keys"]))
            for r in text
        ]
        if ratios:
            retrieval[k] = {
                "n": len(text),
                "hits": sum(x > 0 for x in ratios),
                "all": sum(x == 1 for x in ratios),
                "recall": sum(ratios) / len(ratios),
            }
    reciprocal = [
        next(
            (1 / i for i, key in enumerate(r.get("ranked", []), 1) if key in r["keys"]),
            0,
        )
        for r in text
    ]
    unready = [
        (r, index)
        for r in records
        for index, expected in enumerate(r.get("expected", []))
        if expected != "READY"
    ]
    return {
        "passed": passes,
        "total": total,
        "failures": failures,
        "groups": scores,
        "retrieval": retrieval,
        "cited_all": {
            "n": len(text),
            "hits": sum(set(r["keys"]) <= set(r.get("final", [])) for r in text),
        },
        "false_ready": {
            "n": len(unready),
            "errors": sum(
                not r.get("error") and r["observed"][i] == "READY" for r, i in unready
            ),
        },
        "mrr": sum(reciprocal) / len(reciprocal) if reciprocal else None,
        "basis_lines": sum(
            len(r.get("checks", [])) for r in records if r["group"] == "BASIS"
        ),
        "basis_lines_passed": sum(
            sum(r.get("checks", [])) for r in records if r["group"] == "BASIS"
        ),
        "scenario_ms": {
            str(k): duration[ceil(total * k / 100) - 1] for k in (50, 95, 99)
        }
        if total
        else {},
    }
