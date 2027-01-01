import os
from pathlib import Path

import httpx
import pytest

from knowledge_ingestion import assist
from knowledge_ingestion.db import Problem
from knowledge_ingestion.parse import extract, inspect_pdf
from knowledge_ingestion.samples import base, notice


def test_pdf(tmp_path):
    doc = tmp_path / "input.pdf"
    doc.write_bytes(base())
    with doc.open("rb") as f:
        assert inspect_pdf(f) == 3
    raw, cs, notes = extract(doc, "FIN")
    assert "续表" in notes[0]
    assert {
        c["item_key"] for c in cs if c["spec"] and c["spec"].get("fen") == 55000
    } == {"HOTEL:其他:T1", "HOTEL:M3、P5:T2"}
    assert not next(c for c in cs if "折旧" in c["body"])["included"]
    joined = next(c for c in cs if "提交批准" in c["body"])
    assert {raw[n]["page"] for n, _ in joined["refs"]} == {2, 3}
    continuation = next(c for c in cs if c["item_key"] == "CITY:新疆:乌鲁木齐")
    assert {raw[n]["page"] for n, _ in continuation["refs"]} == {1, 2}


def test_nontext(tmp_path):
    for data in (b"fake", notice("")):
        doc = tmp_path / "invalid.pdf"
        doc.write_bytes(data)
        with doc.open("rb") as f, pytest.raises(Problem):
            inspect_pdf(f)


def test_validated_model_recommendations(monkeypatch):
    import json

    for key in ("KEY", "URL", "MODEL"):
        monkeypatch.setenv("M07_LLM_" + key, "https://example.invalid/llm")
    reply = {
        "evidence": "住宿费",
        "tags": ["HOTEL"],
        "change": {"action": "REPLACE", "target": "old"},
    }

    def endpoint(req):
        assert "headers" not in req.content.decode()
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(reply)}}]}
        )

    with httpx.Client(transport=httpx.MockTransport(endpoint)) as client:

        def call():
            return assist.recommend(
                {"item_key": "notice", "body": "住宿费调整", "tags": ["HOTEL"]},
                [{"item_key": "old", "body": "旧金额", "tags": ["HOTEL"]}],
                True,
                client,
            )

        assert call()["change"]["target"] == "old"
        reply["change"]["target"] = "invented"
        assert call() is None
        reply["change"]["target"] = "old"
        reply["evidence"] = "无关证据"
        assert call() is None
        reply.update(evidence="住宿费", new_fen=12300)
        assert call() is None


@pytest.mark.skipif(
    not os.getenv("M07_SAMPLE"), reason="optional 24-page policy fixture"
)
def test_actual_policy():
    raw, cs, notes = extract(Path(os.environ["M07_SAMPLE"]), "FIN")
    assert {b["page"] for b in raw} == set(range(1, 25))
    standards = {c["item_key"]: c for c in cs if c["spec"]}
    assert len([x for x in standards.values() if x["spec"]["kind"] == "CITY"]) == 88
    assert standards["CITY:浙江:杭州"]["spec"]["tier"] == "T1"
    assert standards["CITY:甘肃:兰州"]["spec"]["tier"] == "T2"
    assert standards["HOTEL:其他:T1"]["spec"]["fen"] == 55000
    assert standards["HOTEL:M5:T3"]["spec"]["mode"] == "ACTUAL"
    assert "二等座" in standards["TRAIN:其他:*"]["body"]
    assert sum(c["spec"]["kind"] == "SEAT" for c in standards.values()) == 8
    assert standards["LOCAL_TRANSPORT:其他:OTHER"]["spec"]["fen"] == 8000
    assert standards["MEAL_ALLOWANCE:*:*"]["spec"]["fen"] == 10000
    assert "境外" not in standards["MEAL_ALLOWANCE:*:*"]["body"]
    two = [x for x in standards.values() if x["spec"].get("fen") == 55000]
    assert len(two) == 2
    assert len({tuple(x["refs"][0][1]["box"]) for x in two}) == 2
    assert all(raw[x["refs"][0][0]]["page"] == 17 for x in two)
    assert all(any("元/间夜" in raw[i]["original"] for i, _ in x["refs"]) for x in two)
    assert "18、19" in notes[0]
    assert not any("招待费管理" in c["path"] and c["included"] for c in cs)
    assert any(
        "出差申请单" in c["body"]
        and len({raw[n]["page"] for n, v in c["refs"] if not v.get("role")}) == 2
        for c in cs
    )
