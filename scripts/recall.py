"""用离线评测冻结的两路排名与打分快照重新计算。无需模型权重或外网。"""

import sys
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "labs" / "eval"))
from evaluate import DATA, NAMES, inputs, run, subset
from ranking import rank
from regression import compare


def summary(trials, method):
    top = subset(trials, method, 1)
    rows = [r for r in top if r["expect"] == "ANSWER"]
    targets = [{item[0] for item in r["gold"]} for r in rows]
    hits = [len(set(r["selected"]) & gold) for r, gold in zip(rows, targets, strict=True)]
    macro = mean(h / len(g) for h, g in zip(hits, targets, strict=True))
    ceiling = mean(1 / len(g) for g in targets)
    by_size = []
    for n in (1, 2):
        values = [h for h, g in zip(hits, targets, strict=True) if len(g) == n]
        by_size.append((sum(values), len(values)))
    top5 = subset(trials, method, 5)
    full = sum(r["metrics"]["all"] for r in top5 if r["metrics"])
    passed = sum(r["passed"] for r in top5)
    print(
        f"{NAMES[method]}   单块题命中 {by_size[0][0]}/{by_size[0][1]}   "
        f"双块题命中其一 {by_size[1][0]}/{by_size[1][1]}   "
        f"Recall@1 {macro:.3%}   前五找齐 {full}/{len(rows)}   严格通过 {passed}/{len(top5)}"
    )
    if not (ceiling == 0.875 and len(rows) == 32 and len(top5) == 48):
        raise AssertionError("题集结构改变，请重新计算上界")
    return macro, full, passed


def main():
    trials = run()
    print("仅在 32 道可答题上计算逐题平均召回率，严格判分覆盖全部 48 题。")
    observed = {m: summary(trials, m) for m in ("dense", "lexical", "rrf", "rerank")}
    if (observed["rrf"], observed["rerank"]) != ((0.75, 31, 34), (0.875, 31, 35)):
        raise AssertionError("结果与复盘数据不一致")
    print("Top1 理论上限 = (24 × 1 + 8 × 0.5) / 32 = 87.5%")
    tags, qs, scorer = inputs(DATA)
    tag = next(t for t in tags if t["id"] == "Q32")
    ranking = rank(qs["Q32"], scorer, depth=8, pool=8, keep=5)
    for cid, text in tag["gold"]:
        positions = [
            [c["chunk_id"] for c in ranking[k]].index(cid) + 1 for k in ("fused", "scored")
        ]
        print(f"Q32  {text}  融合第 {positions[0]} → 重排第 {positions[1]}")
    results, _ = compare()
    corrected = [r["id"] for r in results if r["new_pass"] and not r["old_pass"]]
    pre = sum(r["old_pass"] for r in results)
    post = sum(r["new_pass"] for r in results)
    if (pre, post, corrected) != (35, 37, ["Q44", "Q45"]):
        raise AssertionError("回归结果与记录不一致")
    print(
        f"在精排后增加费用类别检查，原 48 题严格通过 {pre} → {post}，改对了 {'、'.join(corrected)}。"
    )


if __name__ == "__main__":
    main()
