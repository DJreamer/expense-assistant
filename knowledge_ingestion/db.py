"""SQLAlchemy transactions; only static SQL is passed to run()."""

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

from psycopg.types.json import Jsonb
from sqlalchemy import create_engine, text


class Problem(ValueError):
    def __init__(self, message, status=409):
        self.status = status
        super().__init__(message)


def check(condition, message, status=409):
    if not condition:
        raise Problem(message, status)


def home():
    return Path(
        os.environ.get("M07_HOME", Path.home() / ".expense-assistant" / "m07")
    ).resolve()


def digest(data):
    if not isinstance(data, bytes):
        data = json.dumps(
            data, sort_keys=True, default=str, ensure_ascii=False
        ).encode()
    return hashlib.sha256(data).hexdigest()


@lru_cache
def engine():
    return create_engine(
        os.environ["M07_DATABASE_URL"], pool_pre_ping=True, hide_parameters=True
    )


def run(conn, sql, **kw):
    return conn.execute(
        text(sql),
        {k: Jsonb(v) if isinstance(v, (dict, list)) else v for k, v in kw.items()},
    )


def rows(conn, sql, **kw):
    return [dict(row) for row in run(conn, sql, **kw).mappings()]


def one(conn, sql, **kw):
    row = run(conn, sql, **kw).mappings().one_or_none()
    check(row is not None, "找不到记录", 404)
    return dict(row)


def audit(conn, sid, actor, action, reason, **details):
    run(
        conn,
        """INSERT INTO policy_review(snapshot_id,actor,action,reason,details)
        VALUES(:sid,:actor,:action,:reason,:details)""",
        sid=sid,
        actor=actor,
        action=action,
        reason=reason,
        details=details,
    )


def current(conn):
    return run(conn, "SELECT id FROM policy_release WHERE active").scalar()


def snapshot(conn, sid, lock=False):
    return one(
        conn,
        """SELECT s.*,v.scope,v.base_id,v.starts,v.ends,v.version,v.digest,v.pages,
        d.code,d.title,d.kind,d.id AS document_id FROM ingestion_snapshot s
        JOIN policy_version v ON s.version_id=v.id JOIN policy_document d ON v.document_id=d.id
        WHERE s.id=:sid"""
        + (" FOR UPDATE OF s" if lock else ""),
        sid=sid,
    )


def items(conn, sid):
    return rows(
        conn,
        """SELECT c.id,c.item_key,c.body,c.tags,c.path,c.included,c.issue,c.suggestion,
        t.spec, a.proposed,a.confirmed,a.target_chunk_id,
        COALESCE((SELECT jsonb_agg(jsonb_build_object('key',l.target_key,'kind',l.kind)
        ORDER BY l.target_key,l.kind) FROM policy_chunk_relation l WHERE l.chunk_id=c.id),'[]') AS links,
        (SELECT jsonb_agg(jsonb_build_object('block',b.id,'page',b.page,'locator',cs.locator)
        ORDER BY cs.pos) FROM policy_chunk_source cs JOIN policy_source_block b ON b.id=cs.block_id
        WHERE cs.chunk_id=c.id) AS sources
        FROM policy_chunk c LEFT JOIN policy_standard t ON c.id=t.chunk_id
        LEFT JOIN policy_change a ON a.chunk_id=c.id WHERE c.snapshot_id=:sid ORDER BY c.id""",
        sid=sid,
    )


def enqueue(conn, sid, stage, key):
    return run(
        conn,
        """INSERT INTO ingestion_job(snapshot_id,stage,input_hash)
        VALUES(:sid,:stage,:key) RETURNING id""",
        sid=sid,
        stage=stage,
        key=key,
    ).scalar_one()
