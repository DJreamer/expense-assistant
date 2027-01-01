"""python -m knowledge_ingestion.worker [--once]. Each task commits one checkpoint."""

import argparse
import time
from contextlib import contextmanager
from threading import Event, Thread
from uuid import uuid4

from . import assist, catalog, indexing
from .db import Problem, check, digest, engine, items, rows, run, snapshot
from .parse import extract
from .release import content_hash


def claim(db):
    with db.begin() as conn:
        return (
            run(
                conn,
                """UPDATE ingestion_job SET status='RUNNING',attempts=attempts+1,
            token=:token,lease_until=clock_timestamp()+interval '90 seconds',updated=now(),error=NULL
            WHERE id=(SELECT id FROM ingestion_job WHERE
            (status='PENDING' AND available<=now()) OR (status='RUNNING' AND lease_until<clock_timestamp())
            ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""",
                token=uuid4().hex,
            )
            .mappings()
            .first()
        )


@contextmanager
def renew(db, job):
    done = Event()

    def beat():
        while not done.wait(20):
            with db.begin() as conn:
                count = run(
                    conn,
                    """UPDATE ingestion_job SET lease_until=clock_timestamp()+interval '90 seconds',
                    updated=now() WHERE id=:i AND token=:t AND lease_until>clock_timestamp()""",
                    i=job["id"],
                    t=job["token"],
                ).rowcount
                if not count:
                    return

    thread = Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(timeout=5)


def compute(db, job):
    with db.connect() as conn:
        s = snapshot(conn, job["snapshot_id"])
        if job["stage"] != "PARSE":
            cs = items(conn, s["id"])
        if job["stage"] == "SUGGEST":
            peers = (
                catalog.available(conn, s)
                if s["base_id"]
                else [c for c in cs if c["included"]]
            )
        if job["stage"] == "INDEX":
            check(
                s["approved_hash"] == job["input_hash"] == content_hash(s, cs),
                "审核摘要已经变化",
            )
            cache = {
                r["digest"]: r["v"]
                for r in rows(
                    conn,
                    "SELECT DISTINCT ON(digest) digest, CAST(embedding AS text) AS v FROM policy_embedding WHERE model=:m",
                    m=indexing.MODEL,
                )
            }
    if job["stage"] == "PARSE":
        path = catalog.file_path(s["digest"])
        check(
            path.is_file()
            and digest(path.read_bytes()) == s["digest"] == job["input_hash"],
            "原件丢失或已变化",
        )
        return extract(path, s["code"], bool(s["base_id"]))
    if job["stage"] == "SUGGEST":
        return assist.suggest(cs, peers, bool(s["base_id"]))
    return indexing.build(cs, cache)


def finish(db, job, result):
    with db.begin() as conn:
        s = snapshot(conn, job["snapshot_id"], True)
        valid = run(
            conn,
            """UPDATE ingestion_job SET status='SUCCESS',updated=now(),token=NULL,lease_until=NULL
            WHERE id=:i AND status='RUNNING' AND token=:t AND lease_until>clock_timestamp()""",
            i=job["id"],
            t=job["token"],
        )
        check(valid.rowcount == 1, "任务已被接管")
        if job["stage"] == "PARSE":
            catalog.save_extraction(conn, s, result)
        elif job["stage"] == "SUGGEST":
            catalog.save_suggestions(conn, s, result)
        else:
            check(
                s["state"] == "APPROVED" and s["approved_hash"] == job["input_hash"],
                "审核已失效",
            )
            for cid, sha, terms, vec in result:
                run(
                    conn,
                    "UPDATE policy_chunk SET terms=to_tsvector('simple',:terms) WHERE id=:i",
                    i=cid,
                    terms=terms,
                )
                run(
                    conn,
                    "INSERT INTO policy_embedding VALUES(:i,:m,:d,CAST(:v AS vector))",
                    i=cid,
                    m=indexing.MODEL,
                    d=sha,
                    v=str(vec),
                )
            run(
                conn,
                "UPDATE ingestion_snapshot SET state='READY' WHERE id=:i",
                i=s["id"],
            )


def retry(conn, jid):
    updated = run(
        conn,
        """UPDATE ingestion_job SET status='PENDING',attempts=0,error=NULL,updated=now(),
        available=now() WHERE id=:j AND status='FAILED' AND EXISTS
        (SELECT 1 FROM ingestion_snapshot s WHERE s.id=snapshot_id AND s.state IN ('PARSING','APPROVED'))""",
        j=jid,
    )
    check(updated.rowcount == 1, "只能重试失败且未被取代的任务")
    return {"job_id": jid}


def step(db, raise_errors=False):
    job = claim(db)
    if not job:
        return False
    try:
        with renew(db, job):
            finish(db, job, compute(db, job))
    except Exception as exc:
        temporary = not isinstance(exc, Problem) and job["attempts"] < 3
        reason = (
            str(exc)
            if isinstance(exc, Problem)
            else f"{job['stage']} 异常（{type(exc).__name__}），请检查依赖或输入"
        )
        with db.begin() as conn:
            run(
                conn,
                """UPDATE ingestion_job SET error=:error,status=:status,token=NULL,lease_until=NULL,
                updated=now(),available=now()+interval '5 seconds' WHERE id=:i AND token=:t""",
                i=job["id"],
                t=job["token"],
                error=reason,
                status="PENDING" if temporary else "FAILED",
            )
        if raise_errors:
            raise
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    while True:
        worked = step(engine(), args.once)
        if args.once:
            break
        if not worked:
            time.sleep(2)
