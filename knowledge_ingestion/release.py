"""Build a complete next release in memory. Never UPDATE a historical interval."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from itertools import combinations

from .catalog import reviewable
from .db import audit, check, current, digest, enqueue, items, one, rows, run, snapshot
from .domain import Standard
from .indexing import MODEL


@dataclass(frozen=True)
class Entry:
    key: str
    scope: str
    start: date
    end: date | None
    cid: int
    base: int
    family: int
    notice: int | None
    removed: bool = False
    operation: str = ""
    expiry: str = ""

    def covers(self, d):
        return self.start <= d and (self.end is None or d < self.end)


def prior(conn, rid):
    result = rows(
        conn,
        """SELECT i.item_key AS key,i.scope,lower(i.validity) AS start,
        upper(i.validity) AS end,i.chunk_id AS cid,i.base_version_id AS base,
        b.document_id AS family,
        CASE WHEN v.base_id IS NOT NULL THEN v.id END AS notice,
        coalesce(a.confirmed->>'action'='REPEAL',false) AS removed,
        coalesce(a.confirmed->>'action','') AS operation,
        coalesce(a.confirmed->>'expiry','') AS expiry
        FROM policy_release_item i JOIN policy_chunk c ON c.id=i.chunk_id
        JOIN ingestion_snapshot s ON s.id=c.snapshot_id JOIN policy_version v ON v.id=s.version_id
        JOIN policy_version b ON b.id=i.base_version_id LEFT JOIN policy_change a ON a.chunk_id=i.change_id
        WHERE i.release_id=:rid""",
        rid=rid,
    )
    return [Entry(**r) for r in result]


def live_after(e, d):
    return not e.end or d < e.end


def until(entries, day):
    return [
        replace(e, end=day) if live_after(e, day) else e
        for e in entries
        if e.start < day
    ]


def notices(old, s):
    return sorted(
        {
            str(e.notice)
            for e in old
            if e.notice
            and e.family == s["document_id"]
            and e.scope == s["scope"]
            and live_after(e, s["starts"])
        }
    )


def overlay(entries, item, operation, restore):
    overlaps = [
        e
        for e in entries
        if e.key == item.key
        and e.scope == item.scope
        and live_after(e, item.start)
        and (not item.end or item.end > e.start)
    ]
    if operation == "ADD":
        check(not overlaps, "新增项与已有标准冲突：" + item.key)
        return entries + [item]
    check(
        len(overlaps) == 1 and overlaps[0].covers(item.start),
        "替换范围存在空档或多份通知冲突：" + item.key,
    )
    orig = overlaps[0]
    check(
        not orig.end or (item.end and item.end <= orig.end),
        "变更不得超出基础标准的有效期",
    )
    result = [e for e in entries if e != orig] + until([orig], item.start) + [item]
    if item.end and restore and live_after(orig, item.end):
        result.append(replace(orig, start=item.end))
    return result


def base_plan(old, s, active):
    start = s["starts"]
    scope = s["scope"]
    selected = [e for e in old if e.family == s["document_id"] and e.scope == scope]
    remaining = [e for e in old if e not in selected] + until(selected, start)
    check(
        set(s["decisions"]) == set(notices(old, s)), "请分别确认已有补充通知的处理方式"
    )
    check(
        not any(
            e.start > start and not e.notice and e.base != s["version_id"]
            for e in selected
        ),
        "已有更晚的整版制度，请核对换版顺序",
    )
    next_items = [
        Entry(
            c["item_key"],
            scope,
            start,
            s["ends"],
            c["id"],
            s["version_id"],
            s["document_id"],
            None,
        )
        for c in active
    ]
    for e in sorted(selected, key=lambda x: x.start):
        if not e.notice or not live_after(e, start):
            continue
        if s["decisions"][str(e.notice)] == "KEEP":
            kept = replace(e, start=max(start, e.start), base=s["version_id"])
            check(
                not s["ends"] or kept.end and kept.end <= s["ends"],
                "通知超过新版制度的有效期，请核对",
            )
            # A replacement with a missing target must not become an addition.
            next_items = overlay(next_items, kept, e.operation, e.expiry != "END")
    return remaining + next_items


def supplement_plan(conn, old, s, active):
    start = s["starts"]
    base = s["base_id"]
    basic = one(conn, "SELECT document_id,ends FROM policy_version WHERE id=:v", v=base)
    family = basic["document_id"]
    check(
        not basic["ends"] or s["ends"] and s["ends"] <= basic["ends"],
        "通知超出基础制度有效期",
    )
    check(
        any(e.base == base and e.covers(start) for e in old), "基础版本未生效或已换版"
    )
    intervals = [e for e in old if e.base == base]
    if all(e.end for e in intervals):
        check(
            s["ends"] and s["ends"] <= max(e.end for e in intervals),
            "通知超出基础制度当前适用区间",
        )
    future = [
        e.start
        for e in old
        if not e.notice
        and e.family == family
        and e.base != base
        and e.start > start
        and e.scope == s["scope"]
    ]
    check(
        not future or (s["ends"] and s["ends"] <= min(future)),
        "通知跨越整版更新，请分段确认",
    )
    plan = old
    for c in active:
        decision = c["confirmed"]
        check(decision, "请先逐条确认补充通知的变更建议")
        op = decision["action"]
        if s["ends"] and op != "ADD":
            check(decision.get("expiry"), "限时通知需要选择到期后恢复或终止")
        if op != "ADD":
            check(
                any(
                    e.cid == c["target_chunk_id"]
                    and e.base == base
                    and e.covers(start)
                    and e.scope == s["scope"]
                    and e.key == c["item_key"]
                    for e in plan
                ),
                "目标已变动，请重新确认条目",
            )
        new = Entry(
            c["item_key"],
            s["scope"],
            start,
            s["ends"],
            c["id"],
            base,
            family,
            s["version_id"],
            op == "REPEAL",
            op,
            decision.get("expiry", ""),
        )
        plan = overlay(plan, new, op, decision.get("expiry") == "RESTORE")
    return plan


def verify_standards(conn, entries, ids):
    """Different group names can include the same employee, e.g. M3、P5 and P5."""
    specs = {
        x["chunk_id"]: Standard.model_validate(x["spec"])
        for x in rows(
            conn,
            "SELECT chunk_id,spec FROM policy_standard WHERE chunk_id=ANY(CAST(:ids AS bigint[]))",
            ids=ids,
        )
    }
    groups = defaultdict(list)
    for e in entries:
        spec = specs.get(e.cid)
        if not spec or e.removed:
            continue
        check(spec.key() == e.key, "结构化标准与业务键不符：" + e.key)
        if spec.kind == "CITY":
            continue
        for tier in ["T2", "T3"] if spec.tier == "OTHER" else [spec.tier]:
            groups[spec.expense, spec.city, tier].append((e, spec.grades))
    for candidates in groups.values():
        for (a, g), (b, h) in combinations(candidates, 2):
            if (
                (a.scope == b.scope or "*" in {a.scope, b.scope})
                and live_after(a, b.start)
                and live_after(b, a.start)
            ):
                check(
                    not (g & h or "*" in g or "*" in h),
                    "职级或适用范围交叉：" + a.key + " / " + b.key,
                )


def verify_plan(conn, entries):
    groups = defaultdict(list)
    by_id = {}
    for e in entries:
        groups[e.key].append(e)
        by_id[e.cid] = e
    for key, group in groups.items():
        for a, b in combinations(group, 2):
            if a.scope == b.scope or "*" in {a.scope, b.scope}:
                check(
                    not (live_after(a, b.start) and live_after(b, a.start)),
                    "适用范围交叉：" + key,
                )
    ids = "{" + ",".join(map(str, by_id)) + "}"
    verify_standards(conn, entries, ids)
    # A required reference must cover the entire referring interval, including a switch of target.
    links = rows(
        conn,
        "SELECT * FROM policy_chunk_relation WHERE chunk_id=ANY(CAST(:ids AS bigint[]))",
        ids=ids,
    )
    for link in links:
        for origin in (
            e for e in entries if not e.removed and e.cid == link["chunk_id"]
        ):
            check(link["target_key"] != origin.key, "条目不能引用自身")
            cursor = origin.start
            for t in sorted(groups[link["target_key"]], key=lambda x: x.start):
                if cursor is None:
                    break
                if (
                    not t.removed
                    and t.scope in ("*", origin.scope)
                    and t.covers(cursor)
                ):
                    cursor = t.end
            check(
                cursor is None or (origin.end and cursor >= origin.end),
                "条款关联存在缺口：" + link["target_key"],
            )


def plan(conn, s, cs, stop=None):
    old = prior(conn, s["baseline"])
    if stop:
        check(stop >= s["starts"], "停用日不能早于生效日")
        part = [
            e for e in old if (e.notice if s["base_id"] else e.base) == s["version_id"]
        ]
        check(any(live_after(e, stop) for e in part), "指定日期后没有该版本的适用条目")
        new = [e for e in old if e not in part] + until(part, stop)
    else:
        active = [c for c in cs if c["included"]]
        check(active, "至少需要一条已收录内容")
        for c in active:
            check(not c["issue"], f"请处理条目 {c['id']} 的问题：" + c["issue"])
            check(
                c["tags"] and c["sources"] and c["body"].strip(), "缺少标签、原文或出处"
            )
        new = (
            supplement_plan(conn, old, s, active)
            if s["base_id"]
            else base_plan(old, s, active)
        )
    verify_plan(conn, new)
    return new


def rebase(conn, sid, actor, decision):
    s = reviewable(conn, sid, decision.revision)
    new = current(conn)
    if s["base_id"]:
        run(
            conn,
            """UPDATE policy_change SET confirmed=NULL,target_chunk_id=NULL WHERE
            chunk_id IN (SELECT id FROM policy_chunk WHERE snapshot_id=:s)""",
            s=sid,
        )
    run(
        conn,
        "UPDATE ingestion_snapshot SET baseline=:r,revision=revision+1 WHERE id=:i",
        r=new,
        i=sid,
    )
    audit(conn, sid, actor, "REBASE", decision.reason, old=s["baseline"], new=new)
    return {"revision": s["revision"] + 1}


def content_hash(s, cs):
    return digest([s["baseline"], s["digest"], s["decisions"], cs])


def decide(conn, sid, actor, decision, approve):
    s = reviewable(conn, sid, decision.revision)
    if not approve:
        run(
            conn,
            "UPDATE ingestion_snapshot SET state='REJECTED',revision=revision+1 WHERE id=:i",
            i=sid,
        )
        audit(conn, sid, actor, "REJECT", decision.reason)
        return {"state": "REJECTED"}
    check(current(conn) == s["baseline"], "在用批次已更新，请先刷新基准并重新比对")
    cs = items(conn, sid)
    s["decisions"] = decision.carry
    plan(conn, s, cs)
    sha = content_hash(s, cs)
    run(
        conn,
        """UPDATE ingestion_snapshot SET state='APPROVED',approved_hash=:h,decisions=:d,
        revision=revision+1 WHERE id=:s""",
        h=sha,
        d=s["decisions"],
        s=sid,
    )
    job = enqueue(conn, sid, "INDEX", sha)
    audit(
        conn,
        sid,
        actor,
        "APPROVE",
        decision.reason,
        approved_hash=sha,
        carry=s["decisions"],
    )
    return {"state": "APPROVED", "job_id": job}


def publish(conn, sid, actor, req):
    # Also guards the first publication, when there is no active row to lock yet.
    run(conn, "SELECT pg_advisory_xact_lock(7100726)")
    action = "STOP" if req.stop_from else "PUBLISH"
    duplicate = rows(
        conn, "SELECT * FROM policy_release WHERE request_id=:r", r=req.request_id
    )
    if duplicate:
        prev = duplicate[0]
        check(
            (
                prev["actor"],
                prev["snapshot_id"],
                prev["action"],
                prev["reason"],
                prev["previous_id"],
            )
            == (actor, sid, action, req.reason, req.expected_release),
            "请求号已用于不同操作",
        )
        recorded = one(
            conn,
            "SELECT details FROM policy_review WHERE snapshot_id=:s AND action=:a AND details->>'request_id'=:r",
            s=sid,
            a=action,
            r=req.request_id,
        )
        check(
            recorded["details"] == req.model_dump(mode="json", exclude={"reason"}),
            "请求内容已改变",
        )
        return {"release_id": prev["id"], "duplicate": True}
    s = snapshot(conn, sid, True)
    rid = current(conn)
    check(rid == req.expected_release, "发布基准已更新，请重新比对")
    if req.stop_from:
        check(s["state"] == "PUBLISHED", "只能停用已发布制度")
        latest = one(
            conn,
            """SELECT id FROM ingestion_snapshot WHERE version_id=:v AND state='PUBLISHED'
                            ORDER BY id DESC LIMIT 1""",
            v=s["version_id"],
        )
        check(latest["id"] == sid, "请使用最新的已发布修订稿停用")
        s["baseline"] = rid
        cs = []
    else:
        check(
            s["state"] == "READY" and rid == s["baseline"],
            "索引未完成或发布基准已变化，请重新核对",
        )
        cs = items(conn, sid)
        check(s["approved_hash"] == content_hash(s, cs), "内容与审核版本不一致")
    new = plan(conn, s, cs, req.stop_from)
    run(conn, "UPDATE policy_release SET active=false WHERE active")
    release = run(
        conn,
        """INSERT INTO policy_release(previous_id,snapshot_id,request_id,action,actor,reason,model)
        VALUES(:r,:s,:q,:a,:u,:reason,:m) RETURNING id""",
        r=rid,
        s=sid,
        q=req.request_id,
        a=action,
        u=actor,
        reason=req.reason,
        m=MODEL,
    ).scalar_one()
    for e in new:
        run(
            conn,
            """INSERT INTO policy_release_item(release_id,item_key,scope,validity,chunk_id,base_version_id,change_id)
            VALUES(:r,:k,:sc,daterange(:lo,:hi,'[)'),:c,:base,:ch)""",
            r=release,
            k=e.key,
            sc=e.scope,
            lo=e.start,
            hi=e.end,
            c=e.cid,
            base=e.base,
            ch=e.cid if e.notice else None,
        )
    missing = run(
        conn,
        """SELECT count(*) FROM policy_release_item i JOIN policy_chunk c ON c.id=i.chunk_id
        LEFT JOIN policy_embedding v ON c.id=v.chunk_id AND v.model=:m
        WHERE i.release_id=:r AND (c.terms IS NULL OR v.chunk_id IS NULL OR
        NOT EXISTS(SELECT 1 FROM policy_chunk_source b WHERE b.chunk_id=c.id))""",
        r=release,
        m=MODEL,
    ).scalar_one()
    check(not missing, "发布结果缺少向量、词项或引用")
    run(conn, "UPDATE ingestion_snapshot SET state='PUBLISHED' WHERE id=:i", i=sid)
    audit(
        conn,
        sid,
        actor,
        action,
        req.reason,
        **{k: v for k, v in req.model_dump(mode="json").items() if k != "reason"},
    )
    return {"release_id": release, "duplicate": False}
