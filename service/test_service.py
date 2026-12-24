"""HTTP 契约、运行时、重复消息、版本与跨草稿并发。全部使用临时数据库。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from fastapi.testclient import TestClient
from server import create_app
from ledger import Lab, Problem
from runtime import Runtime
from http_demo import upload
from policy import QUESTIONS


class ServiceTest(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.api = create_app(self.root)
        self.c = TestClient(self.api)
        self.addCleanup(self.c.close)
        self.start("normal")

    def start(self, mode):
        self.code = self.c.post("/api/labs", json={"scenario": mode}).json()["lab"]
        self.c.headers["X-Lab"] = self.code
        self.invoice = upload(self.c, "invoice")
        self.a = upload(self.c, "folio_a")

    def state(self):
        return self.c.get("/api/state").json()

    def count(self):
        return self.c.get("/api/observer").json()["simulated_orders"]

    def run_msg(self, expected=200, **kw):
        p = dict(client_id="r1", intent="prepare", invoice=self.invoice, folio=self.a)
        p.update(kw)
        resp = self.c.post("/api/runs", json=p)
        self.assertEqual(resp.status_code, expected, resp.text)
        return resp.json()

    def click(self, task=1, v=1):
        return self.c.post(f"/api/tasks/{task}/confirm", json={"version": v})

    def query(self, key="limit", task=None):
        return (
            self.c.post(
                "/api/runs",
                json=dict(
                    client_id="ask-" + key, intent="query", question=QUESTIONS[key], task_id=task
                ),
            )
            .raise_for_status()
            .json()
        )

    def test_prompt_only(self):
        result = self.query()
        self.assertIsNone(result["task"])
        self.assertEqual(self.state()["counts"]["tasks"], 0)
        self.assertEqual(result["rounds"], 2)
        self.assertIn("400 元", result["answer"]["evidence"][0]["quote"])

    def test_normal(self):
        r = self.run_msg()
        self.assertEqual(
            [e["tool"] for e in r["trace"]],
            ["check_expense", "prepare_draft", "request_confirmation"],
        )
        self.assertEqual(r["runtime"], "WAITING_CONFIRMATION")
        self.assertEqual(r["task"]["state"], "WAIT_CONFIRM")
        self.assertEqual(r["llm_requests"], 0)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.click().json()["receipt"], "R1")
        self.assertEqual(self.count(), 1)

    def test_qa_read_only(self):
        t = self.run_msg()["task"]
        for k in QUESTIONS:
            x = self.query(k, 1)
            self.assertEqual(t, x["task"])
            if k == "meal":
                self.assertEqual(x["answer"]["status"], "ABSTAIN")
            if k == "documents":
                self.assertEqual(len(x["answer"]["evidence"]), 2)
        self.assertEqual(self.count(), 0)

    def test_missing_then_resume(self):
        self.assertEqual(self.run_msg(folio=None)["task"]["state"], "NEED_DETAILS")
        r = self.run_msg(client_id="r2", task_id=1, revision=1)
        self.assertEqual(r["task"]["state"], "WAIT_CONFIRM")
        self.assertEqual(self.state()["counts"]["drafts"], 1)
        self.assertEqual(self.click(v=2).json()["receipt"], "R1")

    def test_changed(self):
        self.run_msg()
        r = self.run_msg(client_id="r2", task_id=1, revision=1, folio=upload(self.c, "folio_b"))
        self.assertEqual(r["task"]["state"], "FINANCE_REVIEW")
        self.assertEqual(self.click().json()["detail"], "STALE_CARD")
        self.assertEqual(self.click(v=2).json()["detail"], "NOT_CONFIRMABLE")
        self.assertEqual(self.count(), 0)

    def test_scan(self):
        self.assertEqual(
            self.run_msg(invoice=upload(self.c, "scan"))["task"]["state"], "NEED_REVIEW"
        )
        self.assertEqual(self.state()["counts"]["drafts"], 0)

    def test_registry_timeout(self):
        self.start("verify_timeout")
        self.assertEqual(self.run_msg()["task"]["state"], "VERIFY_PENDING")
        self.assertEqual(self.click().status_code, 409)
        self.assertEqual(self.count(), 0)

    def test_same_msg(self):
        r = self.run_msg()
        y = self.run_msg()
        self.assertEqual(r["task"], y["task"])
        self.assertTrue(y["replayed"])
        self.run_msg(409, folio=None)
        self.assertEqual(self.state()["counts"]["drafts"], 1)

    def test_repeat_confirmation(self):
        self.run_msg()
        for _ in range(3):
            self.assertEqual(self.click().json()["receipt"], "R1")
        self.assertEqual(self.count(), 1)
        self.run_msg(409, client_id="again", task_id=1, revision=1)

    def test_other_card(self):
        self.run_msg()
        self.run_msg(client_id="again")
        self.click()
        self.assertEqual(self.click(task=2).json()["detail"], "DUPLICATE")
        self.assertEqual(self.count(), 1)

    def test_scope(self):
        old = self.invoice
        self.start("lost")
        self.run_msg(404, invoice=old)
        self.assertEqual(self.state()["tasks"], [])
        self.assertEqual(self.click().status_code, 404)

    def test_invalid(self):
        self.run_msg(422, amount_fen=1)
        self.run_msg(422, verified=True)
        self.run_msg(422, invoice=None)
        self.run_msg(422, intent="query", question=QUESTIONS["limit"])
        self.run_msg(404, invoice=self.a)
        self.assertEqual(
            self.c.post(
                "/api/files", data={"part": "invoice"}, files={"file": ("real.pdf", b"not allowed")}
            ).status_code,
            415,
        )
        self.assertEqual(self.state()["counts"]["runs"], 0)

    def test_lost(self):
        self.start("lost")
        self.run_msg()
        self.run_msg(client_id="other")
        self.assertEqual(self.click().json()["state"], "RECONCILING")
        self.assertEqual(self.click(task=2).json()["detail"], "IN_USE")
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.c.post("/api/tasks/1/reconcile").json()["receipt"], "R1")
        self.assertEqual(self.click(task=2).json()["detail"], "DUPLICATE")

    def test_before(self):
        self.start("before")
        self.run_msg()
        self.assertEqual(self.click().json()["state"], "RECONCILING")
        for _ in range(2):
            self.assertIsNone(self.c.post("/api/tasks/1/reconcile").json()["receipt"])
            self.assertEqual(self.click().json()["state"], "RECONCILING")
        self.assertEqual(self.count(), 0)

    def test_late_timeout(self):
        self.run_msg()
        k = self.click().json()["request_id"]
        self.assertEqual(Lab(self.root / self.code).record(1, k, None, "迟到超时")["receipt"], "R1")

    def test_invalid_tool(self):
        r = Runtime(Lab(self.root / self.code))
        p = dict(client_id="r1", intent="prepare", invoice=self.invoice, folio=self.a)
        for name, reason in [
            ("submit_expense", "TOOL_DENIED"),
            ("prepare_draft", "PRECHECK_REQUIRED"),
            ("request_confirmation", "DRAFT_REQUIRED"),
        ]:

            def bad(intent, messages):
                return dict(id="c1", type="function", function=dict(name=name, arguments="{}"))

            with self.assertRaisesRegex(Problem, reason):
                r.execute(p, planner=bad)
        with self.assertRaisesRegex(Problem, "ROUND_BUDGET"):
            r.execute(p, max_rounds=1)
        with self.assertRaisesRegex(Problem, "CALL_BUDGET"):
            r.execute(p, max_calls=1)
        self.assertEqual(self.state()["counts"]["tasks"], 0)

    def parallel(self, func):
        barrier = Barrier(2)

        def f(n):
            with TestClient(self.api, headers={"X-Lab": self.code}) as c:
                barrier.wait(timeout=10)
                return func(c, n)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(f, [1, 2]))

    def test_race_message(self):
        p = dict(client_id="dup", intent="prepare", invoice=self.invoice, folio=self.a)
        rows = self.parallel(lambda c, n: c.post("/api/runs", json=p).json())
        self.assertEqual(sum(r["replayed"] for r in rows), 1)
        self.assertEqual(self.state()["counts"]["drafts"], 1)

    def test_race_same(self):
        self.run_msg()
        rows = self.parallel(lambda c, n: c.post("/api/tasks/1/confirm", json={"version": 1}))
        self.assertEqual({r.status_code for r in rows}, {200})
        self.assertEqual(len({r.json()["request_id"] for r in rows}), 1)
        self.assertEqual(self.count(), 1)

    def test_race_distinct(self):
        self.run_msg()
        self.run_msg(client_id="r2")
        rows = self.parallel(lambda c, n: c.post(f"/api/tasks/{n}/confirm", json={"version": 1}))
        self.assertEqual(sorted(r.status_code for r in rows), [200, 409])
        self.assertEqual(self.count(), 1)

    def test_bad_context(self):
        self.assertEqual(self.c.get("/api/state", headers={"X-Lab": "bogus"}).status_code, 404)
        self.assertEqual(
            self.c.post(
                "/api/labs", json={}, headers={"Origin": "https://example.org"}
            ).status_code,
            403,
        )


if __name__ == "__main__":
    unittest.main()
