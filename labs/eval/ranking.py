"""名次融合与精排。默认复用第十课前 3 名和本课预计算的真实精排分数。"""
from datetime import date
from math import isfinite
from score import load

DOCS = {d["chunk_id"]:d for d in load("chunks.json")}
SAMPLES = {q["id"]:q for q in load("retrieval8.json")}


def eligible(q, doc):
    """两路都已过滤，这里对外部输入再检查一次。表格有适用范围，通用条款没有。"""
    if doc["doc_id"] != "TRAVEL":
        return False
    when = date.fromisoformat(q["night"])
    if when < date.fromisoformat(doc["valid_from"]):
        return False
    if doc["valid_to"] and when >= date.fromisoformat(doc["valid_to"]):
        return False
    return doc["kind"] == "clause" or all(
        not q.get(k) or q[k] == doc[k] for k in ("city","role")
    )


def fuse(dense, lexical, constant=60):
    """等权 Reciprocal Rank Fusion，名次从 1 开始，缺席的一路贡献为 0。"""
    if type(constant) is not int or constant < 1:
        raise ValueError("RRF 平滑常数须为正整数")
    merged = {}
    for route, hits in (("dense", dense), ("lexical", lexical)):
        for rank, hit in enumerate(hits, start=1):
            cid = hit["chunk_id"]
            item = merged.setdefault(cid, dict(chunk_id=cid, dense=None, lexical=None, rrf=0.0))
            if item[route] is not None:
                continue  # 同一路重复命中一个块时保留最高名次
            item[route] = rank
            item["rrf"] += 1 / (constant + rank)
    # 以未舍入分数排序。并列时用块编号保证复现，多路时同样适用。
    return sorted(merged.values(), key=lambda item: (-item["rrf"],item["chunk_id"]))


def rank(q, scorer, *, depth=3, pool=8, keep=5, constant=60):
    """每路取 depth，RRF 后最多打分 pool 对，最终返回最多 keep 个备选证据。"""
    if any(type(n) is not int or n < 1 for n in (depth, pool, keep)) or depth>8 or keep>5:
        raise ValueError("每路取 1 至 8 条，精排预算须为正整数，保留 1 至 5 条")
    if not q.get("night") or date.fromisoformat(q["night"]).isoformat()!=q["night"]:
        raise ValueError("需要 YYYY-MM-DD 格式的适用日期")
    fused = fuse(q["dense"][:depth], q["lexical"][:depth], constant)
    for r in fused:
        doc = DOCS.get(r["chunk_id"])
        if doc is None or not eligible(q, doc):
            raise ValueError("候选来源或适用范围不符，拒绝混入当前问题")
    scored = []
    for position,r in enumerate(fused[:pool], 1):
        doc = DOCS[r["chunk_id"]]
        logit = scorer(q["question"], doc["text"])
        if not isfinite(logit):
            raise ValueError("精排分数必须为有限值")
        scored.append(dict(**r, rrf_rank=position, logit=logit))
    scored.sort(key=lambda r:(-r["logit"], r["rrf_rank"]))
    # 引用序号在最终排序之后固定，只在当前问题内有效。
    selected = [dict(**r, ref=i) for i,r in enumerate(scored[:keep], 1)]
    return {"fused":fused, "scored":scored, "selected":selected}
