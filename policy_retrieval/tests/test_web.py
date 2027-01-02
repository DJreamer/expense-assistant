import json
from datetime import date
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from policy_retrieval.config import Settings
from policy_retrieval.domain import Trace
from policy_retrieval.service import PolicyService

from .test_database import ask
from .test_service import Memory


def console(monkeypatch, enabled=True):
    monkeypatch.setenv("M08_DEBUG", "1" if enabled else "0")
    monkeypatch.delenv("M08_ALLOW_MODEL", raising=False)
    auth = {
        "secret": uuid4().hex,
        "users": [
            {"scope": "demo", "name": r, "role": r, "token": r}
            for r in ("admin", "reader")
        ],
    }
    app = create_app(db=object(), auth=auth)
    app.state.policy.reader = Memory()
    return TestClient(app)


def test_closed_without_debug(monkeypatch):
    with console(monkeypatch, False) as c:
        assert c.get("/policy").status_code == 404
        assert (
            c.post(
                "/api/v1/policy/ask", headers={"Authorization": "Bearer admin"}
            ).status_code
            == 404
        )


def test_no_identity_injection(monkeypatch):
    with console(monkeypatch) as c:
        url = "/api/v1/policy/ask"
        assert c.get("/policy").status_code == 401
        c.headers["Authorization"] = "Bearer reader"
        assert c.post(url, json={"question": "杭州住宿标准"}).status_code == 403
        c.headers["Authorization"] = "Bearer admin"
        assert (
            c.get("/policy").status_code == 200
            and c.get("/policy/console.js").status_code == 200
        )
        for k in (
            "release_id",
            "scope",
            "employee_id",
            "grade",
            "trusted_context",
            "model",
            "prompt",
            "candidates",
        ):
            assert c.post(url, json={"question": "酒店", k: "other"}).status_code == 422
        r = c.post(url, json={"question": "住宿费标准", "clock": "2026-06-26"}).json()
        assert r["status"] == "NEEDS_INPUT"
        r = c.post(
            url + "?diagnostics=1", json={"question": "杭州", "clock": "2026-06-26"}
        ).json()
        assert r["status"] == "ANSWERED" and r["diagnostics"]["calls"] == 0
        line = {
            "line_id": "1",
            "fee": "HOTEL",
            "city": "杭州",
            "expense_date": "2026-06-26",
        }
        url = "/api/v1/policy/basis"
        assert (
            c.post(url, json={"lines": [line]}).json()["lines"][0]["standard"]["fen"]
            == 55000
        )
        for lines in (
            [],
            [line, line],
            [line | {"province": "浙江"}],
            [line | {"grade": "M5"}],
        ):
            assert c.post(url, json={"lines": lines}).status_code == 422

        def down(*args):
            raise RuntimeError("private-db-error")

        c.app.state.policy.reader.pin = down
        res = c.post(url, json={"lines": [line]})
        assert res.status_code == 503 and "private-db-error" not in res.text
        assert res.json()["trace_id"]


def test_model_fallback():
    def fake(request):
        assert "employee_id" not in request.content.decode()
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"claims": [{"text": "虚构金额9999元"}]}
                            )
                        }
                    }
                ],
                "usage": {"total_tokens": 43},
            },
        )

    trace = Trace()
    reader = Memory()
    s = PolicyService(
        reader,
        Settings(
            llm_url="https://example.invalid/model", api_key="test", llm_model="test"
        ),
        transport=httpx.MockTransport(fake),
    )
    assert ask(s, "酒店需要水单吗", trace=trace).status == "ANSWERED"
    assert trace.calls == 0
    # Two successive versions provide two verified claims to order.
    day = date(2026, 7, 1)
    old = reader.records[2]
    reader.records.append(old | {"entry_id": 8, "version": "V2", "starts": day})
    old["ends"] = day
    reader.boundaries = lambda *_: [day]
    res = ask(s, "酒店需要水单吗", trace=trace)
    assert {c.version for c in res.citations} == {"V1", "V2"}
    assert trace.calls == 1 and trace.tokens == 43
    assert any(w["code"] == "UNSUPPORTED_CLAIM" for w in res.warnings)
    assert "9999" not in res.answer and "水单" in res.answer
