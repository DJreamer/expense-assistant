"""Read-only contract. Pin one release per request; never select a draft."""

import json

from . import indexing
from .db import check, current, digest, rows
from .domain import FEES, Standard


def evidence(conn, release, entry, scope):
    data = rows(
        conn,
        """SELECT b.page,b.kind,b.box,b.ordinal,x.locator,b.original,b.grid,
        v.version,d.code,d.title,c.path FROM policy_release_item i
        JOIN policy_chunk c ON c.id=i.chunk_id JOIN policy_chunk_source x ON x.chunk_id=c.id
        JOIN policy_source_block b ON b.id=x.block_id JOIN policy_version v ON b.version_id=v.id
        JOIN policy_document d ON v.document_id=d.id
        WHERE i.release_id=:r AND i.id=:e AND (i.scope='*' OR i.scope=:scope)
        ORDER BY x.pos""",
        r=release,
        e=entry,
        scope=scope,
    )
    check(data, "没有该依据的访问权限或记录不存在", 404)
    for b in data:
        loc = b["locator"]
        grid = b.pop("grid")
        if grid:
            b["original"] = next(
                (
                    x["value"]
                    for x in grid["cells"]
                    if (x["row"], x["col"]) == (loc.get("row"), loc.get("col"))
                ),
                "表格请向财务核实",
            )
        else:
            b["original"] = b["original"][loc.get("start", 0) : loc.get("end")]
        b["box"] = loc.get("box") or b["box"]
    return data


def valid(conn, rid, scope, day):
    return rows(
        conn,
        """SELECT i.id AS entry_id,i.item_key AS key,c.tags,c.path,c.body,t.spec,
        c.id AS chunk_id,v.version,d.code,i.change_id,
        CASE WHEN old.id IS NOT NULL THEN
            jsonb_build_object('release_id',old.release_id,'entry_id',old.id) END AS replaced_basis,
        COALESCE((SELECT jsonb_agg(l.target_key ORDER BY l.target_key) FROM policy_chunk_relation l
            WHERE l.chunk_id=c.id),'[]') AS related
        FROM policy_release_item i JOIN policy_chunk c ON i.chunk_id=c.id
        JOIN ingestion_snapshot s ON s.id=c.snapshot_id JOIN policy_version v ON v.id=s.version_id
        JOIN policy_document d ON d.id=v.document_id
        LEFT JOIN policy_change a ON i.change_id=a.chunk_id LEFT JOIN policy_standard t ON t.chunk_id=c.id
        LEFT JOIN policy_release_item old ON old.release_id=s.baseline AND old.chunk_id=a.target_chunk_id
            AND old.scope=i.scope AND old.validity @> v.starts
        WHERE i.release_id=:rid AND (i.scope='*' OR i.scope=:scope)
        AND i.validity @> CAST(:day AS date) AND COALESCE(a.confirmed->>'action','')<>'REPEAL'
        ORDER BY i.item_key""",
        rid=rid,
        scope=scope,
        day=day,
    )


_CURRENT = object()


def select(
    conn, scope, day, fee, grade="", city="", verified_province="", rid=_CURRENT
):
    """Only a trusted HR/trip adapter may supply verified_province for a verified city."""
    check(fee in FEES, "无效费用类别", 422)
    release = current(conn) if rid is _CURRENT else rid
    result = {
        "release_id": release,
        "day": day,
        "fee": fee,
        "status": "NO_BASIS",
        "clauses": [],
        "standard": None,
    }
    if not release:
        result["basis_hash"] = digest([fee, day, scope, result["status"]])
        return result
    entries = valid(conn, release, scope, day)
    selected = {
        e["key"]: e
        for e in entries
        if not e["spec"] and set(e["tags"]) & {fee, "TRAVEL", "GENERAL"}
    }
    standards = [(e, Standard.model_validate(e["spec"])) for e in entries if e["spec"]]
    wanted = [(e, t) for e, t in standards if t.expense == fee]
    needs_city = fee in ("LOCAL_TRANSPORT", "HOTEL")
    missing = []
    if fee != "MEAL_ALLOWANCE" and not grade:
        missing.append("grade")
    if needs_city and not city:
        missing.append("city")
    tier = ""
    if missing:
        result.update(status="MISSING", missing=missing)
    elif wanted:
        if needs_city:
            exact = [
                (e, t)
                for e, t in standards
                if t.kind == "CITY"
                and t.city == city
                and city != "*"
                and (not verified_province or verified_province == t.province)
            ]
            if not exact and verified_province and city != "*":
                exact = [
                    (e, t)
                    for e, t in standards
                    if t.kind == "CITY"
                    and t.province == verified_province
                    and t.city == "*"
                ]
            if len(exact) == 1:
                result["city_basis"], city_rule = exact[0]
                tier = city_rule.tier
            elif len(exact) > 1:
                result["status"] = "AMBIGUOUS"
            elif not any(t.city and t.city == city for _, t in wanted):
                result.update(status="MISSING", missing=["verified_city"])
        matches = []
        for e, t in wanted:
            if t.grade != "*" and grade not in t.grades and grade != t.grade:
                continue
            if needs_city and not (
                (t.city and t.city == city)
                or (
                    tier
                    and (tier == t.tier or (tier in ("T2", "T3") and t.tier == "OTHER"))
                )
            ):
                continue
            matches.append(e)
        if len(matches) > 1:
            result["status"] = "AMBIGUOUS"
        elif matches and result["status"] == "NO_BASIS":
            result.update(status="OK", standard=matches[0])
    by_key = {e["key"]: e for e in entries}
    walk = list(selected.values()) + (
        [result["standard"]] if result["standard"] else []
    )
    while walk:
        for key in walk.pop()["related"]:
            if key not in selected and key in by_key:
                selected[key] = by_key[key]
                walk.append(by_key[key])
    result["clauses"] = list(selected.values())
    # A new index/release number alone must not invalidate an unrelated pending confirmation.
    proof = [
        e
        for e in [result.get("city_basis"), result["standard"], *result["clauses"]]
        if e
    ]
    result["basis_hash"] = digest(
        [
            fee,
            day,
            scope,
            result["status"],
            sorted(
                (
                    e["key"],
                    digest(
                        [
                            e[k]
                            for k in (
                                "body",
                                "tags",
                                "spec",
                                "related",
                                "version",
                                "code",
                            )
                        ]
                    ),
                )
                for e in proof
            ),
        ]
    )
    return result


def search(conn, scope, day, question, semantic=False):
    rid = current(conn)
    if not rid:
        return {"release_id": None, "hits": []}
    query = (
        "1-(v.embedding <=> CAST(:q AS vector))"
        if semantic
        else "ts_rank_cd(c.terms,plainto_tsquery('simple',:q))"
    )
    value = (
        json.dumps(indexing.vector(question, True))
        if semantic
        else indexing.terms(question)
    )
    results = rows(
        conn,
        """SELECT * FROM (SELECT i.id AS entry_id,c.body,c.path,c.tags,t.spec,
        """
        + query
        + """ AS score FROM policy_release_item i JOIN policy_chunk c ON c.id=i.chunk_id
        JOIN policy_embedding v ON v.chunk_id=c.id JOIN policy_release r ON i.release_id=r.id AND r.model=v.model
        LEFT JOIN policy_change a ON i.change_id=a.chunk_id LEFT JOIN policy_standard t ON t.chunk_id=c.id
        WHERE i.release_id=:r AND (i.scope='*' OR i.scope=:s) AND i.validity @> CAST(:d AS date)
        AND COALESCE(a.confirmed->>'action','')<>'REPEAL') hits WHERE score>0 ORDER BY score DESC,entry_id LIMIT 8""",
        q=value,
        r=rid,
        s=scope,
        d=day,
    )
    return {"release_id": rid, "hits": results}
