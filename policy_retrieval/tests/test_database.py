"""Real M07 worker, approvals, pgvector queries and citations, in an isolated test schema."""

import asyncio
import os
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from knowledge_ingestion import catalog
from knowledge_ingestion.db import items, snapshot
from knowledge_ingestion.domain import Edit
from knowledge_ingestion.reader import Reader
from knowledge_ingestion.samples import notice
from knowledge_ingestion.tests.test_database import (
    apply,
    approve,
    edit,
    first,
    step,
    upload,
)
from policy_retrieval.schemas import (
    PolicyBasisRequest,
    PolicyQuestionRequest,
    TrustedContext,
)
from policy_retrieval.service import PolicyService

pytestmark = pytest.mark.skipif(
    not os.getenv("M07_TEST_DATABASE_URL"), reason="dedicated *_test DB required"
)


def context(caller="M04"):
    return TrustedContext(
        request_id="r",
        trace_id="tr",
        actor_id="test",
        employee_id="test",
        caller=caller,
        scope="demo",
        request_time=datetime(2026, 6, 26, tzinfo=UTC),
        employee_grade="其他",
    )


def ask(service, text, history=None, trace=None):
    return asyncio.run(
        service.ask_policy(
            PolicyQuestionRequest(
                trusted_context=context(),
                conversation_id="test",
                conversation=history,
                question=text,
            ),
            trace=trace,
        )
    )


def basis(service, fees, day="2026-06-26", grade="其他"):
    source = {"source": "TRIP", "verified": True}
    lines = [
        {
            "fee": f,
            "line_id": str(idx),
            "expense_date": day,
            "grade": grade,
            "city": "杭州",
            "fact_sources": {
                "grade": {"source": "HR", "verified": True},
                "city": source,
                "expense_date": source,
            },
        }
        for idx, f in enumerate(fees)
    ]
    return asyncio.run(
        service.get_policy_basis(
            PolicyBasisRequest(
                trusted_context=context("M09"), purpose="PRECHECK", lines=lines
            )
        )
    )


def test_previous_release_recall_and_scheduled_notice(db):
    base, r1 = first(db)
    reader = Reader(db)
    pin = reader.pin("demo")
    service = PolicyService(reader)
    before = ask(service, "去杭州出差，酒店一晚最多能报多少钱？")
    assert (
        before.status == "ANSWERED"
        and "550" in before.answer
        and len(before.citations) == 2
    )
    old = basis(service, ["HOTEL", "HOTEL"])
    assert old.status == "UNRESOLVED" and old.lines[0].status == "INCOMPLETE"
    assert old.lines[0].standard.fen == 55000
    assert len(old.evidence) == len({e.entry_id for e in old.evidence})
    assert old.lines[0].basis_hash == old.lines[1].basis_hash
    sid = upload(db, notice(), base_id=base["version_id"])["snapshot_id"]
    step(db)
    edit(db, sid, "REPLACE", "HOTEL:其他:T1")
    approve(db, sid)
    assert "600" not in ask(service, "杭州住宿标准").answer
    r2 = apply(db, sid)
    assert r1 != r2 and not reader.boundaries(pin, date(2026, 6, 1))
    result = ask(service, "杭州住宿标准")
    assert "550" in result.answer and "600" in result.answer
    assert {c.release_id for c in result.citations} == {r2}
    assert "600" not in ask(service, "2026年6月30日杭州住宿标准").answer
    assert (
        "600" not in ask(service, "6月30日入住杭州，7月1日退房，住宿限额多少？").answer
    )
    nights = ask(service, "6月30日入住杭州，7月2日退房，住宿限额多少，退房要水单吗？")
    assert nights.status == "ANSWERED" and all(
        s in nights.answer for s in ("550", "600", "水单")
    )
    assert basis(service, ["HOTEL"]).lines[0].basis_hash == old.lines[0].basis_hash
    assert basis(service, ["HOTEL"], "2026-07-01").lines[0].standard.fen == 60000
    with_history = ask(service, "住宿上限是多少，退房要水单吗")
    assert with_history.status == "PARTIAL" and with_history.missing_fields == ["city"]
    assert ask(service, "杭州", with_history.context_update).status == "ANSWERED"
    assert ask(service, "如果是M4呢", result.context_update).answer.count("900") == 1
    sales = reader.pin("sales")
    assert reader.sources(sales, []) == {}
    assert reader.search(pin, date(2026, 7, 1), "水单", "HOTEL", False, 8)
    assert reader.search(pin, date(2026, 7, 1), "消费清单", "HOTEL", True, 8)
    assert reader.search(pin, date(2026, 7, 1), "水单", "TRAIN", False, 8) == []


def test_pinned_scope_and_visibility(db):
    _, rid = first(db, scope="dept")
    reader = Reader(db)
    p = reader.pin("dept")
    ids = [r["entry_id"] for r in reader.entries(p, date(2026, 6, 1))]
    assert ids and p.release_id == rid
    assert not reader.sources(reader.pin("other"), ids)
    assert not reader.entries(reader.pin("other"), date(2026, 6, 1))
    assert not reader.search(
        reader.pin("other"), date(2026, 6, 1), "水单", None, True, 8
    )


def publish_public_fixture(db, path):
    # Test-only review decisions. Production publication remains exclusively in M07.
    sid = upload(db, path.read_bytes(), code="FIN", starts=date(2025, 8, 21))[
        "snapshot_id"
    ]
    step(db)
    with db.begin() as conn:
        for c in items(conn, sid):
            key = c["item_key"]
            approval = "第四十九条.2." in key
            stamp = "第四十五条.2." in key
            if not (c["issue"] and c["included"] or approval or stamp):
                continue
            catalog.edit(
                conn,
                sid,
                c["id"],
                "fixture",
                Edit(
                    revision=snapshot(conn, sid)["revision"],
                    tags=["GENERAL"] if stamp or approval else c["tags"],
                    body=c["body"],
                    spec=c["spec"],
                    included="流程：" not in c["body"],
                    reason="测试专用原件对照",
                ),
            )
    approve(db, sid)
    return apply(db, sid)


@pytest.mark.skipif(not os.getenv("M07_SAMPLE"), reason="optional public PDF")
def test_all_five_real_document(db):
    rid = publish_public_fixture(db, Path(os.environ["M07_SAMPLE"]))
    service = PolicyService(Reader(db))
    for question, fragment in [
        ("去杭州出差，酒店一晚最多能报多少钱？", "550"),
        ("住宿没有水单可以报销吗？", "不予报销"),
        ("什么情况下可以乘坐飞机？", "以下条件之一"),
        ("坐高铁能买什么席别？", "二等座"),
        ("出差市内交通费在杭州上限多少？", "100"),
        ("出差用餐补助标准", "100"),
        ("出差机票怎么买？", "综合管理部"),
        ("飞机报销登机凭证", "登机牌"),
        ("退房的酒店消费清单弄丢了", "水单"),
        ("去车站打车有什么要求？", "优享"),
    ]:
        ans = ask(service, question)
        assert ans.status == "ANSWERED" and fragment in ans.answer, (
            question,
            ans.answer,
        )
        assert ans.citations and all(
            c.release_id == rid and c.pages and c.excerpts for c in ans.citations
        )
    assert (
        ask(service, "出差期间公司统一安排了吃饭，还有用餐补助吗？").status
        == "NO_BASIS"
    )
    assert (
        ask(service, "上个月出差，这个月制度调整了，应该按照哪个标准报销？").status
        == "NEEDS_INPUT"
    )
    rail = ask(service, "P5的动车席别")
    assert "二等座" in rail.answer
    assert "实报实销" in ask(service, "M5呢", rail.context_update).answer
    station = ask(service, "杭州夜里到站打车也算每日限额吗？")
    assert station.status == "ANSWERED"
    assert all(s in station.answer for s in ("100 元/天", "优享", "22:00"))
    flight = ask(service, "什么条件下能乘飞机，机票怎么买？")
    assert "以下条件之一" in flight.answer and "综合管理部" in flight.answer
    first_cell = ask(service, "杭州住宿标准")
    second_cell = ask(service, "P5嘉兴住宿标准")
    assert all("550" in a.answer for a in (first_cell, second_cell))
    assert {c.entry_id for c in first_cell.citations}.isdisjoint(
        c.entry_id for c in second_cell.citations
    )
    for answer, grade, tier in [
        (first_cell, "其他", "一线城市"),
        (second_cell, "P5", "二线城市"),
    ]:
        price_refs = [c for c in answer.citations if c.excerpts[0] == "550"]
        assert len(price_refs) == 1
        assert grade in price_refs[0].excerpts[1] and tier == price_refs[0].excerpts[2]
    for grade in ("其他", "M4", "P5", "M5"):
        res = basis(
            service,
            ["HOTEL", "TRAIN", "FLIGHT", "LOCAL_TRANSPORT", "MEAL_ALLOWANCE"],
            grade=grade,
        )
        assert res.status == "READY", [
            (
                l.fee,
                l.issues,
                [c.requirement_id for c in l.coverage if c.status == "MISSING"],
            )
            for l in res.lines
        ]
        for line in res.lines:
            assert all(c.evidence_ids for c in line.coverage if c.required)
            assert line.coverage_version and line.hash_version == 2
