"""Write boundary for file registration, draft corrections and finance decisions."""

import io
import os
import uuid

from . import assist
from .db import (
    audit,
    check,
    current,
    digest,
    enqueue,
    home,
    items,
    one,
    rows,
    run,
    snapshot,
)
from .parse import inspect_pdf

MAX_BYTES = 20 * 1024 * 1024


def file_path(sha):
    return home() / "originals" / (sha + ".pdf")


def register(conn, actor, meta, name, data):
    check(0 < len(data) <= MAX_BYTES, "仅接收 20 MiB 以内的 PDF", 413)
    check(name.lower().endswith(".pdf"), "仅支持文本型 PDF", 422)
    sha = digest(data)
    pages = inspect_pdf(io.BytesIO(data))
    path = file_path(sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    check(digest(path.read_bytes()) == sha, "原件摘要异常")
    run(conn, "SELECT pg_advisory_xact_lock(hashtextextended(:sha,0))", sha=sha)
    run(
        conn,
        """INSERT INTO policy_document(code,title,kind) VALUES(:code,:title,:kind)
        ON CONFLICT(code) DO NOTHING""",
        **meta.model_dump(),
    )
    doc = one(
        conn,
        "SELECT * FROM policy_document WHERE code=:code FOR UPDATE",
        code=meta.code,
    )
    check(
        (doc["title"], doc["kind"]) == (meta.title, meta.kind),
        "同一编号的名称或文件类型不一致",
    )
    old = rows(
        conn,
        "SELECT * FROM policy_version WHERE document_id=:d AND version=:v",
        d=doc["id"],
        v=meta.version,
    )
    if old:
        check(
            old[0]["digest"] == sha
            and all(
                old[0][k] == getattr(meta, k)
                for k in ("starts", "ends", "scope", "base_id")
            ),
            "此版本已有不同原件或登记信息，请核对后新建版本",
        )
        return one(
            conn,
            """SELECT s.id AS snapshot_id,j.id AS job_id,s.version_id,true AS duplicate
            FROM ingestion_snapshot s JOIN ingestion_job j ON j.snapshot_id=s.id
            WHERE s.version_id=:v ORDER BY j.id LIMIT 1""",
            v=old[0]["id"],
        )
    check(
        meta.reuse
        or not run(
            conn, "SELECT 1 FROM policy_version WHERE digest=:d LIMIT 1", d=sha
        ).scalar(),
        "此文件已登记。明确复用原件后方可继续",
    )
    if meta.base_id:
        base = one(
            conn,
            """SELECT v.*,d.kind FROM policy_version v JOIN policy_document d ON d.id=v.document_id
            WHERE v.id=:v""",
            v=meta.base_id,
        )
        check(
            base["kind"] == "BASE"
            and base["scope"] == meta.scope
            and base["starts"] <= meta.starts
            and (not base["ends"] or meta.starts < base["ends"]),
            "请核对基础制度的范围和生效日期",
        )
    vid = run(
        conn,
        """INSERT INTO policy_version(document_id,version,filename,digest,pages,scope,base_id,starts,ends,actor)
        VALUES(:d,:version,:name,:sha,:pages,:scope,:base_id,:starts,:ends,:actor) RETURNING id""",
        d=doc["id"],
        name=name[:255],
        sha=sha,
        pages=pages,
        actor=actor,
        **meta.model_dump(),
    ).scalar_one()
    sid = run(
        conn,
        "INSERT INTO ingestion_snapshot(version_id,baseline) VALUES(:v,:b) RETURNING id",
        v=vid,
        b=current(conn),
    ).scalar_one()
    jid = enqueue(conn, sid, "PARSE", sha)
    audit(conn, sid, actor, "UPLOAD", "登记原件", digest=sha, version=vid, job=jid)
    return {"version_id": vid, "snapshot_id": sid, "job_id": jid, "duplicate": False}


def details(conn, cid, spec, links):
    if spec:
        run(
            conn,
            "INSERT INTO policy_standard(chunk_id,kind,spec) VALUES(:i,:k,:s)",
            i=cid,
            k=spec["kind"],
            s=spec,
        )
    for link in links:
        run(
            conn,
            "INSERT INTO policy_chunk_relation VALUES(:i,:k,:t)",
            i=cid,
            k=link["key"],
            t=link["kind"],
        )


def save_extraction(conn, s, result):
    raw, candidates, notes = result
    ids = {}
    for b in raw:
        ids[b["ordinal"]] = run(
            conn,
            """INSERT INTO policy_source_block(version_id,ordinal,page,kind,original,box,grid)
            VALUES(:v,:ordinal,:page,:kind,:original,:box,:grid) RETURNING id""",
            v=s["version_id"],
            **b,
        ).scalar_one()
    supplement = s["kind"] == "SUPPLEMENT"
    for c in candidates:
        cid = run(
            conn,
            """INSERT INTO policy_chunk(snapshot_id,item_key,path,body,tags,included,issue)
            VALUES(:sid,:item_key,:path,:body,:tags,:included,:issue) RETURNING id""",
            sid=s["id"],
            **c,
        ).scalar_one()
        for pos, (n, locator) in enumerate(c["refs"]):
            run(
                conn,
                "INSERT INTO policy_chunk_source VALUES(:cid,:pos,:bid,:loc)",
                cid=cid,
                pos=pos,
                bid=ids[n],
                loc=locator,
            )
        details(conn, cid, c["spec"], [])
        if supplement:
            suggested = (
                {"action": "REPLACE", "target": c["item_key"]} if c["spec"] else {}
            )
            run(
                conn,
                "INSERT INTO policy_change(chunk_id,proposed) VALUES(:c,:p)",
                c=cid,
                p=suggested,
            )
    auto = assist.configured()
    if not auto:
        notes.append("未配置模型 API，使用程序建议。请人工核对标签、关联和通知目标。")
    run(
        conn,
        "UPDATE ingestion_snapshot SET notes=:n,state=:st WHERE id=:i",
        n=notes,
        st="PARSING" if auto else "REVIEW",
        i=s["id"],
    )
    if auto:
        enqueue(conn, s["id"], "SUGGEST", s["digest"])


def save_suggestions(conn, s, result):
    for cid, value in result.items():
        if value:
            run(
                conn,
                "UPDATE policy_chunk SET suggestion=:v WHERE id=:i",
                v=value,
                i=cid,
            )
            if value.get("change"):
                run(
                    conn,
                    "UPDATE policy_change SET proposed=:p WHERE chunk_id=:c",
                    p=value["change"],
                    c=cid,
                )
        else:
            run(
                conn,
                "UPDATE policy_chunk SET issue=issue||' 模型未返回可核实的证据，请手工确认' WHERE id=:c",
                c=cid,
            )
    run(conn, "UPDATE ingestion_snapshot SET state='REVIEW' WHERE id=:sid", sid=s["id"])


def available(conn, s):
    if s["base_id"] is None:
        return []
    return rows(
        conn,
        """SELECT c.id,c.item_key,c.tags,c.body,t.spec,ri.scope
        FROM policy_release_item ri JOIN policy_chunk c ON c.id=ri.chunk_id
        JOIN ingestion_snapshot cs ON cs.id=c.snapshot_id JOIN policy_version v ON v.id=cs.version_id
        LEFT JOIN policy_standard t ON t.chunk_id=c.id
        WHERE ri.release_id=:r AND ri.scope=:sc AND ri.validity @> CAST(:d AS date)
        AND ri.base_version_id=:base ORDER BY c.id""",
        r=s["baseline"],
        sc=s["scope"],
        d=s["starts"],
        base=s["base_id"],
    )


def reviewable(conn, sid, revision):
    s = snapshot(conn, sid, True)
    check(s["revision"] == revision, "页面已过期，请刷新后重新核对")
    check(s["state"] in ("REVIEW", "REJECTED"), "当前快照不可直接修改，请先创建修订稿")
    return s


def edit(conn, sid, cid, actor, form):
    s = reviewable(conn, sid, form.revision)
    old = one(
        conn,
        """SELECT c.*,t.spec,a.confirmed FROM policy_chunk c
        LEFT JOIN policy_standard t ON t.chunk_id=c.id LEFT JOIN policy_change a ON a.chunk_id=c.id
        WHERE c.id=:i AND c.snapshot_id=:s""",
        i=cid,
        s=sid,
    )
    check(not form.change or s["base_id"], "基础制度不能登记通知操作")
    key = form.spec.key() if form.spec else old["item_key"]
    spec = form.spec.model_dump(exclude_defaults=True) if form.spec else None
    check(
        not old["spec"] or spec or not form.included,
        "不可将结构化标准直接改成无标准正文",
    )
    check(
        not (form.included and "表格缺失" in old["issue"]),
        "请先更换缺失表格的文件或明确排除该项",
    )
    check(
        not (
            form.included
            and not spec
            and old["issue"]
            and old["body"]
            in (
                "缺少行标题",
                "表头或标准单元格未识别",
                "请确认表格费用类型和单位",
                "表格没有可用明细",
            )
        ),
        "不能发布缺失的表格标准。请补齐标准或明确排除该项",
    )
    if s["base_id"]:
        check(not form.included or form.change, "请逐项确认通知的变更方式")
        target = None
        if form.change and form.change.target:
            targets = [
                t for t in available(conn, s) if t["item_key"] == form.change.target
            ]
            check(len(targets) == 1, "目标不在选定的基础版本或已失效")
            target = targets[0]
            if form.change.action == "REPLACE":
                check(
                    bool(target["spec"]) == bool(spec)
                    and (
                        not spec
                        or (
                            key == target["item_key"]
                            and spec.get("unit") == target["spec"].get("unit")
                        )
                    ),
                    "替换时需保留原适用条件和计量单位，并提供新的标准",
                )
            key = target["item_key"]
        run(
            conn,
            "UPDATE policy_change SET confirmed=:v,target_chunk_id=:t WHERE chunk_id=:i",
            i=cid,
            v=form.change.model_dump() if form.change else None,
            t=target["id"] if target else None,
        )
    check(
        not run(
            conn,
            "SELECT 1 FROM policy_chunk WHERE snapshot_id=:s AND id<>:i AND item_key=:k",
            s=sid,
            i=cid,
            k=key,
        ).scalar(),
        "条目键重复，请检查费用和适用范围",
    )
    body = (
        form.spec.describe()
        if form.spec and (spec != old["spec"] or form.body != old["body"])
        else form.body
    )
    run(
        conn,
        """UPDATE policy_chunk SET body=:b,tags=:t,included=:inc,issue='',item_key=:k WHERE id=:c""",
        b=body,
        t=form.tags,
        inc=form.included,
        k=key,
        c=cid,
    )
    run(conn, "DELETE FROM policy_standard WHERE chunk_id=:i", i=cid)
    run(conn, "DELETE FROM policy_chunk_relation WHERE chunk_id=:i", i=cid)
    details(conn, cid, spec, [x.model_dump() for x in form.links])
    run(
        conn,
        "UPDATE ingestion_snapshot SET revision=revision+1,state='REVIEW' WHERE id=:i",
        i=sid,
    )
    audit(
        conn,
        sid,
        actor,
        "EDIT",
        form.reason,
        chunk=cid,
        before={
            k: old[k]
            for k in ("body", "included", "tags", "spec", "confirmed", "issue")
        },
        after={**form.model_dump(), "body": body, "item_key": key},
    )
    return {"revision": form.revision + 1}


def revise(conn, sid, actor, decision):
    s = snapshot(conn, sid, True)
    check(
        s["revision"] == decision.revision
        and s["state"] in ("PUBLISHED", "APPROVED", "READY"),
        "请刷新并选择已批准的快照",
    )
    check(
        not run(
            conn, "SELECT 1 FROM ingestion_snapshot WHERE parent=:sid", sid=sid
        ).scalar(),
        "此快照已有修订稿",
    )
    new = run(
        conn,
        """INSERT INTO ingestion_snapshot(version_id,parent,state,baseline,notes)
        VALUES(:v,:p,'REVIEW',:r,:n) RETURNING id""",
        v=s["version_id"],
        p=sid,
        r=current(conn),
        n=s["notes"],
    ).scalar_one()
    for c in items(conn, sid):
        cid = run(
            conn,
            """INSERT INTO policy_chunk(snapshot_id,item_key,path,body,tags,included,issue,suggestion)
            VALUES(:s,:item_key,:path,:body,:tags,:included,:issue,:suggestion) RETURNING id""",
            s=new,
            **c,
        ).scalar_one()
        run(
            conn,
            "INSERT INTO policy_chunk_source SELECT :c,pos,block_id,locator FROM policy_chunk_source WHERE chunk_id=:old",
            c=cid,
            old=c["id"],
        )
        details(conn, cid, c["spec"], c["links"])
        if s["base_id"]:
            run(
                conn,
                "INSERT INTO policy_change(chunk_id,proposed) VALUES(:c,:p)",
                c=cid,
                p=c["proposed"],
            )
    if s["state"] != "PUBLISHED":
        run(conn, "UPDATE ingestion_snapshot SET state='SUPERSEDED' WHERE id=:s", s=sid)
        run(
            conn,
            "UPDATE ingestion_job SET status='CANCELLED',token=NULL WHERE snapshot_id=:s AND status<>'SUCCESS'",
            s=sid,
        )
    audit(conn, new, actor, "REVISE", decision.reason, parent=sid)
    return {"snapshot_id": new}
