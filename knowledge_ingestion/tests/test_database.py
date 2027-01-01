"""Opt-in PostgreSQL tests. Each test owns a new schema in a dedicated *_test database."""

import json
import os
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from knowledge_ingestion import catalog, indexing, published, release, worker
from knowledge_ingestion.db import Problem, current, items, run, snapshot
from knowledge_ingestion.domain import Decision, Edit, Registration, ReleaseRequest
from knowledge_ingestion.samples import base, notice
from knowledge_ingestion.web import create_app

URL = os.getenv("M07_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set M07_TEST_DATABASE_URL")
START = date(2026, 1, 1)
DAY = date(2026, 7, 1)


@pytest.fixture
def db(tmp_path, monkeypatch):
    assert make_url(URL).database.endswith("_test")
    schema = "m07_" + uuid4().hex
    master = create_engine(URL)
    with master.begin() as c:
        c.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
        c.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        c.exec_driver_sql(f"CREATE SCHEMA {schema}")
    db = create_engine(URL, connect_args={"options": f"-csearch_path={schema},public"})
    monkeypatch.setenv("M07_HOME", str(tmp_path))
    monkeypatch.delenv("M07_LLM_KEY", raising=False)
    if not os.getenv("M07_MODEL_DIR"):
        monkeypatch.setattr(indexing, "vector", lambda *args: [1.0] + [0.0] * 511)
    try:
        with db.begin() as c:
            c.exec_driver_sql(
                (
                    Path(__file__).parents[1] / "migrations/versions/0001_policy.sql"
                ).read_text("utf8")
            )
        yield db
    finally:
        db.dispose()
        with master.begin() as c:
            c.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        master.dispose()


def upload(db, doc=None, **kw):
    with db.begin() as c:
        sup = bool(kw.get("base_id"))
        meta = Registration(
            **(
                {
                    "code": "N" if sup else "F",
                    "version": "V1",
                    "title": "通知" if sup else "制度",
                    "kind": "SUPPLEMENT" if sup else "BASE",
                    "starts": DAY if sup else START,
                }
                | kw
            )
        )
        return catalog.register(c, "test", meta, "mock.pdf", doc or base())


def step(db):
    assert worker.step(db, True)


def approve(db, sid, carry=None):
    with db.begin() as c:
        release.decide(
            c,
            sid,
            "test",
            Decision(
                revision=snapshot(c, sid)["revision"],
                reason="检查完成",
                carry=carry or {},
            ),
            True,
        )
    step(db)


def apply(db, sid, stop=None):
    with db.begin() as c:
        req = ReleaseRequest(
            request_id=uuid4().hex,
            reason="确认",
            expected_release=current(c),
            stop_from=stop,
        )
        r = release.publish(c, sid, "test", req)
        assert release.publish(c, sid, "test", req)["duplicate"]
        return r["release_id"]


def first(db, **kw):
    x = upload(db, **kw)
    step(db)
    sid = x["snapshot_id"]
    approve(db, sid)
    return x, apply(db, sid)


def find(db, day=DAY, grade="其他", city="杭州", rid=None, org="demo"):
    with db.connect() as c:
        return published.select(
            c, org, day, "HOTEL", grade, city, rid=rid or current(c)
        )


def edit(db, sid, op=None, target="", expiry="", **kw):
    with db.begin() as c:
        x = items(c, sid)[0]
        form = Edit(
            **(
                {
                    "revision": snapshot(c, sid)["revision"],
                    "body": x["body"],
                    "included": True,
                    "tags": x["tags"],
                    "reason": "已对照原件",
                    "spec": x["spec"],
                    "change": {"action": op, "target": target, "expiry": expiry}
                    if op
                    else None,
                }
                | kw
            )
        )
        return catalog.edit(c, sid, x["id"], "test", form)


def test_duplicate_lease_and_stale_revision(db):
    job = upload(db)
    assert upload(db)["duplicate"]
    with pytest.raises(Problem):
        upload(db, base("555"))
    initial = worker.claim(db)
    assert worker.claim(db) is None
    with db.begin() as c:
        c.exec_driver_sql(
            "UPDATE ingestion_job SET lease_until=now()-interval '2 seconds'"
        )
    with pytest.raises(Problem):
        worker.finish(db, initial, None)
    step(db)
    sid = job["snapshot_id"]
    edit(db, sid)
    with pytest.raises(Problem):
        edit(db, sid, revision=1)
    with db.begin() as c:
        assert len(items(c, sid)) == 20
        assert current(c) is None


def test_version_switch_and_scope(db):
    x, rid = first(db)
    source = find(db)
    assert source["standard"]["spec"]["fen"] == 55000
    assert find(db, city="未识别")["status"] == "MISSING"
    with db.connect() as conn:
        assert (
            published.evidence(conn, rid, source["standard"]["entry_id"], "demo")[0][
                "original"
            ]
            == "550"
        )
        assert published.search(conn, "demo", DAY, "水单")["hits"]
        assert published.search(conn, "demo", DAY, "住宿标准", True)["hits"]
    sid = upload(db, notice(), base_id=x["version_id"])["snapshot_id"]
    step(db)
    with pytest.raises(Problem):
        approve(db, sid)
    edit(db, sid, "REPLACE", "HOTEL:其他:T1")
    approve(db, sid)
    assert find(db) == source
    apply(db, sid)
    older = find(db, date(2026, 6, 30))
    newer = find(db)
    assert older["release_id"] == newer["release_id"]
    assert older["basis_hash"] == find(db, date(2026, 6, 30), rid=rid)["basis_hash"]
    assert newer["basis_hash"] != source["basis_hash"]
    assert newer["standard"]["replaced_basis"] == {
        "release_id": rid,
        "entry_id": source["standard"]["entry_id"],
    }
    assert [c["standard"]["spec"]["fen"] for c in (older, newer)] == [55000, 60000]
    assert (
        sum(min(c["standard"]["spec"]["fen"], 58000) for c in (older, newer)) == 113000
    )
    assert find(db, grade="M4")["standard"]["spec"]["fen"] == 90000
    assert find(db, rid=rid) == source
    assert any("水单" in c["body"] for c in newer["clauses"])
    future = upload(db, base("650"), version="V2", starts=date(2027, 1, 1))[
        "snapshot_id"
    ]
    step(db)
    with pytest.raises(Problem):
        approve(db, future)
    approve(db, future, {"2": "MERGED"})
    apply(db, future)
    assert find(db, date(2027, 1, 1))["standard"]["spec"]["fen"] == 65000
    apply(db, future, date(2027, 2, 1))
    assert find(db, date(2027, 2, 1))["standard"] is None


def test_expiring_notice_and_repeal(db):
    x, _ = first(db)
    sid = upload(db, notice(), base_id=x["version_id"], ends=date(2026, 8, 1))[
        "snapshot_id"
    ]
    step(db)
    edit(db, sid, "REPLACE", "HOTEL:其他:T1", "RESTORE")
    approve(db, sid)
    apply(db, sid)
    assert find(db, date(2026, 8, 1))["standard"]["spec"]["fen"] == 55000
    conflict = upload(
        db,
        notice("住宿费调整"),
        base_id=x["version_id"],
        code="N2",
        starts=date(2026, 7, 3),
    )["snapshot_id"]
    step(db)
    edit(db, conflict, "REPEAL", "HOTEL:其他:T1")
    with pytest.raises(Problem):
        approve(db, conflict)
    sid = upload(
        db,
        notice("住宿费标准废止"),
        base_id=x["version_id"],
        code="N3",
        starts=date(2026, 9, 1),
    )["snapshot_id"]
    step(db)
    edit(db, sid, "REPEAL", "HOTEL:其他:T1")
    approve(db, sid)
    apply(db, sid)
    assert find(db, date(2026, 9, 1))["status"] == "NO_BASIS"


def test_add_scope_and_corrections(db):
    x, r = first(db, scope="demo")
    assert find(db, org="other")["status"] == "NO_BASIS"
    with db.begin() as conn, pytest.raises(Problem):
        published.evidence(conn, r, find(db)["standard"]["entry_id"], "other")
    sid = upload(db, notice("住宿费另附清单。"), base_id=x["version_id"], scope="demo")[
        "snapshot_id"
    ]
    step(db)
    edit(db, sid, "ADD")
    approve(db, sid)
    apply(db, sid)
    assert any("另附清单" in a["body"] for a in find(db)["clauses"])
    with db.begin() as c:
        old = x["snapshot_id"]
        draft = catalog.revise(c, old, "test", Decision(revision=2, reason="修订"))[
            "snapshot_id"
        ]
    with pytest.raises(Problem):
        edit(db, old)
    edit(
        db,
        draft,
        spec={
            "kind": "LIMIT",
            "expense": "HOTEL",
            "tier": "T1",
            "grade": "其他",
            "mode": "CAP",
            "fen": 56000,
            "unit": "间夜",
        },
    )
    approve(db, draft, {"2": "KEEP"})
    apply(db, draft)
    assert find(db)["standard"]["spec"]["fen"] == 56000
    assert find(db, rid=r)["standard"]["spec"]["fen"] == 55000


def test_index_failure_and_stale_release(db, monkeypatch):
    x, rid = first(db)
    sid = upload(db, base("560"), version="V2", starts=DAY)["snapshot_id"]
    step(db)
    with monkeypatch.context() as ctx:

        def out(*a):
            raise Problem("模拟故障")

        ctx.setattr(indexing, "build", out)
        with pytest.raises(Problem):
            approve(db, sid)
    assert find(db)["release_id"] == rid
    with db.begin() as c:
        jid = c.exec_driver_sql(
            "select id from ingestion_job where status='FAILED'"
        ).scalar_one()
        worker.retry(c, jid)
    step(db)
    apply(db, x["snapshot_id"], date(2027, 1, 1))
    with pytest.raises(Problem):
        apply(db, sid)


def test_web_roles_and_preview(db):
    auth = {
        "secret": uuid4().hex,
        "users": [
            {"name": r, "token": r, "role": r, "scope": "demo"}
            for r in ("reader", "admin")
        ],
    }
    with TestClient(create_app(db, auth)) as client:
        assert client.get("/api/snapshots").status_code == 401
        client.headers["Authorization"] = "Bearer reader"
        assert client.get("/api/snapshots").status_code == 403
        client.headers["Authorization"] = "Bearer admin"
        data = {
            "code": "TEST",
            "title": "样本制度",
            "starts": "2026-01-01",
            "version": "1",
        }
        for content, status in [(b"broken", 422), (base(), 200), (base(), 200)]:
            resp = client.post(
                "/api/snapshots",
                data={"metadata": json.dumps(data)},
                files={"file": ("s.pdf", content)},
            )
            assert resp.status_code == status
        step(db)
        assert client.get("/api/snapshots/1/page/1").content.startswith(b"\x89PNG")
        assert (
            client.get("/api/snapshots/1/preview?day=2026-01-01").json()["next"] == 19
        )
        client.headers["Authorization"] = "Bearer reader"
        assert client.get("/api/snapshots/1/page/1").status_code == 403
        assert (
            client.get("/api/published?day=2026-01-01&fee=HOTEL").json()["status"]
            == "NO_BASIS"
        )


def test_publish_rolls_back_after_switch_if_one_embedding_is_missing(db):
    _, r1 = first(db)
    sid = upload(db, base("575"), version="V2", starts=DAY)["snapshot_id"]
    step(db)
    approve(db, sid)
    with db.begin() as c:
        run(
            c,
            """DELETE FROM policy_embedding WHERE chunk_id=(
            SELECT id FROM policy_chunk WHERE snapshot_id=:sid AND included ORDER BY id LIMIT 1)""",
            sid=sid,
        )
    with pytest.raises(Problem, match="缺少向量"):
        apply(db, sid)
    with db.connect() as c:
        assert current(c) == r1
        assert run(c, "select count(*) from policy_release").scalar() == 1
        assert snapshot(c, sid)["state"] == "READY"
    assert find(db)["standard"]["spec"]["fen"] == 55000


def test_retained_notice_is_addressable_in_next_edition(db):
    v1, _ = first(db)
    note = upload(db, notice(), base_id=v1["version_id"])
    sid = note["snapshot_id"]
    step(db)
    edit(db, sid, "REPLACE", "HOTEL:其他:T1")
    approve(db, sid)
    apply(db, sid)
    v2 = upload(db, base("620"), version="V2", starts=date(2027, 1, 1))
    step(db)
    edit(db, v2["snapshot_id"], included=False)
    with pytest.raises(Problem, match="替换范围"):
        approve(db, v2["snapshot_id"], {str(note["version_id"]): "KEEP"})
    edit(db, v2["snapshot_id"], included=True)
    approve(db, v2["snapshot_id"], {str(note["version_id"]): "KEEP"})
    apply(db, v2["snapshot_id"])
    assert find(db, date(2027, 1, 1))["standard"]["spec"]["fen"] == 60000
    follow = upload(
        db,
        notice("其他职级在一线城市的住宿费上限调整为630元。"),
        base_id=v2["version_id"],
        starts=date(2027, 3, 1),
        code="N2",
    )["snapshot_id"]
    step(db)
    edit(db, follow, "REPLACE", "HOTEL:其他:T1")
    approve(db, follow)
    apply(db, follow)
    assert find(db, date(2027, 3, 1))["standard"]["spec"]["fen"] == 63000
    assert find(db, date(2027, 2, 28))["standard"]["spec"]["fen"] == 60000


def test_conflicting_grades_and_missing_reference_require_review(db):
    sid = upload(db)["snapshot_id"]
    step(db)
    with db.connect() as c:
        spec = items(c, sid)[0]["spec"]
    edit(db, sid, spec=spec | {"grade": "P5"})
    with pytest.raises(Problem, match="交叉"):
        approve(db, sid)
    edit(db, sid, spec=spec, links=[{"key": "deleted", "kind": "MATERIAL"}])
    with pytest.raises(Problem, match="缺口"):
        approve(db, sid)
    edit(db, sid, spec=spec)
    approve(db, sid)
    apply(db, sid)
    assert find(db)["standard"]["spec"]["fen"] == 55000


def test_batch_read_and_prepublication_diff(db):
    base_version, rid = first(db)
    sid = upload(db, notice(), base_id=base_version["version_id"])["snapshot_id"]
    step(db)
    edit(db, sid, "REPLACE", "HOTEL:其他:T1")
    auth = {
        "secret": uuid4().hex,
        "users": [
            {"name": r, "token": r, "role": r, "scope": "demo"}
            for r in ("admin", "reader")
        ],
    }
    with TestClient(create_app(db, auth)) as client:
        client.headers["Authorization"] = "Bearer admin"
        diff = client.post(
            f"/api/snapshots/{sid}/preview?day=2026-07-01",
            json={"revision": 2, "reason": "检查"},
        ).json()
        assert len(diff["previous"]) == 1 and len(diff["changes"]) == 2
        assert "550" in diff["bodies"][str(diff["previous"][0]["cid"])]
        assert any("600" in body for body in diff["bodies"].values())
        client.headers["Authorization"] = "Bearer reader"
        lines = [
            {"day": d, "fee": "HOTEL", "grade": "其他", "city": "杭州"}
            for d in ["2026-06-30", "2026-07-01"]
        ]

        def batch():
            data = client.post("/api/published/batch", json={"lines": lines}).json()
            assert all(x["release_id"] == data["release_id"] for x in data["lines"])
            return data

        old = batch()
        assert old["release_id"] == rid
        assert (
            client.post(
                f"/api/snapshots/{sid}/approve", json={"revision": 2, "reason": "禁止"}
            ).status_code
            == 403
        )
        approve(db, sid)
        assert batch() == old
        apply(db, sid)
        after = batch()
        assert [item["standard"]["spec"]["fen"] for item in after["lines"]] == [
            55000,
            60000,
        ]
        assert [
            a["basis_hash"] != b["basis_hash"]
            for a, b in zip(old["lines"], after["lines"])
        ] == [False, True]
        assert (
            client.post(
                "/api/published/batch", json={"lines": lines, "scope": "other"}
            ).status_code
            == 422
        )


def test_stale_candidate_rebase_and_approved_revision(db):
    v1, r1 = first(db)
    draft = upload(db, notice(), base_id=v1["version_id"])["snapshot_id"]
    step(db)
    edit(db, draft, "REPLACE", "HOTEL:其他:T1")
    apply(db, v1["snapshot_id"], date(2027, 1, 1))
    with pytest.raises(Problem, match="在用批次"):
        approve(db, draft)
    with db.begin() as c:
        release.rebase(c, draft, "test", Decision(revision=2, reason="核对在用批次"))
        assert items(c, draft)[0]["confirmed"] is None
    # The original interval is now shorter. An open-ended override cannot run beyond it.
    edit(db, draft, "REPLACE", "HOTEL:其他:T1")
    with pytest.raises(Problem, match="超出"):
        approve(db, draft)
    v2 = upload(db, base("620"), version="V2", starts=date(2027, 1, 1))["snapshot_id"]
    step(db)
    approve(db, v2)
    with db.begin() as c:
        revision = catalog.revise(c, v2, "test", Decision(revision=2, reason="修正"))[
            "snapshot_id"
        ]
        assert snapshot(c, v2)["state"] == "SUPERSEDED"
        assert snapshot(c, revision)["approved_hash"] is None
    with pytest.raises(Problem):
        apply(db, v2)
    assert find(db, rid=r1)["standard"]["spec"]["fen"] == 55000


def test_simultaneous_first_publications_have_one_winner(db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    candidates = []
    for n in (550, 560):
        sid = upload(db, base(str(n)), version=str(n))["snapshot_id"]
        step(db)
        approve(db, sid)
        candidates.append(sid)
    ready = Barrier(2)

    def race(sid):
        req = ReleaseRequest(
            request_id=uuid4().hex, expected_release=None, reason="并发首发"
        )
        try:
            with db.begin() as c:
                ready.wait(timeout=8)
                return release.publish(c, sid, "test", req)["release_id"]
        except Problem as err:
            assert "基准" in str(err)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(race, candidates))
    assert outcomes.count(None) == 1
    with db.connect() as c:
        assert current(c) in outcomes
        assert run(c, "SELECT count(*) FROM policy_release").scalar_one() == 1
