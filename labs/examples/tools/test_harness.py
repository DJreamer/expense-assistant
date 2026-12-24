"""运行 python -B -m unittest -v。所有测试执行本地示例，不访问外部系统。"""
import asyncio
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from business import Blocked, Workflow, transaction
from demo import call
from harness import Harness, REGISTRY, schemas, tool
from submission import Finance, confirm, reconcile, record


class Lab(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.flow = Workflow(self.base/"app.db")
        self.fin = Finance(self.base/"finance.db")
        self.h = Harness(self.flow)

    def run_tools(self, *calls, scope="prepare", revision=None):
        rev = self.flow.get()["revision"] if revision is None else revision
        return asyncio.run(self.h.invoke(list(calls), revision=rev, scope=scope))

    def prepare(self):
        self.run_tools(call("a","check_expense"))
        self.run_tools(call("b","prepare_draft"))
        return self.run_tools(call("c","request_confirmation"))

    def test_registry(self):
        names = [x["function"]["name"] for x in schemas()]
        self.assertEqual(len(names),5)
        self.assertNotIn("submit_expense",names)
        self.assertNotIn("ctx", json.dumps(schemas()))
        self.assertTrue(REGISTRY["check_expense"].writes)
        with self.assertRaises(ValueError):
            @tool("CHECK", writes=True, retry=1)
            def invalid(ctx):
                pass

    def test_independent_reads(self):
        calls = [call("r1","get_policy",city="上海"),call("r2","get_summary")]
        result = self.run_tools(*calls,scope="query")
        self.assertEqual([m["tool_call_id"] for m in result["messages"]],["r1","r2"])
        self.assertEqual(self.flow.get()["revision"],0)

    def test_unknown_tool(self):
        result = self.run_tools(call("bad","submit_expense",confirmed=True))
        self.assertEqual(result["code"],"UNKNOWN_TOOL")
        self.assertEqual(self.fin.count(),0)

    def test_argument_repair(self):
        bad = self.run_tools(call("old","check_expense",amount=1))
        self.assertEqual(bad["messages"][0]["tool_call_id"],"old")
        self.assertIn("INVALID_ARGUMENTS",bad["messages"][0]["content"])
        self.assertEqual(self.flow.get()["state"],"READY")
        self.run_tools(call("fixed","check_expense"))
        self.assertEqual(self.flow.get()["state"],"CHECKED")

    def test_json_and_duplicate_fields(self):
        c = call("first","get_policy")
        c["function"]["arguments"] = "{"
        self.assertIn("INVALID_JSON", self.run_tools(c)["messages"][0]["content"])
        c["id"] = "second"
        c["function"]["arguments"] = '{"city":"上海","city":"上海"}'
        self.assertEqual(self.run_tools(c)["code"],"DUPLICATE_FIELD")

    def test_repeated_call_id(self):
        c = call("one", "get_summary")
        self.run_tools(c)
        self.assertEqual(self.run_tools(c)["code"],"DUPLICATE_CALL_ID")

    def test_state_and_scope(self):
        e = self.run_tools(call("early","prepare_draft"))
        self.assertIn("PRECHECK_REQUIRED",e["messages"][0]["content"])
        self.run_tools(call("ok","check_expense"))
        r = self.run_tools(call("no","prepare_draft"),scope="query")
        self.assertEqual(r["code"],"SCOPE_DENIED")
        self.assertEqual(self.flow.get()["version"],0)

    def test_changed_revision(self):
        self.run_tools(call("x","check_expense"))
        r = self.run_tools(call("y","prepare_draft"),revision=0)
        self.assertEqual(r["code"],"STALE_TURN")

    def test_no_partial_mixed_batch(self):
        for last in ["check_expense","request_confirmation","prepare_draft"]:
            self.h = Harness(self.flow)
            r = self.run_tools(call("x","get_summary"),call("y",last))
            self.assertEqual(r["code"],"MIXED_BATCH")
            self.assertFalse(any("ATTEMPT" in x[-1] for x in self.h.audit))

    def test_card_is_terminal(self):
        card = self.prepare()
        self.assertEqual(card["next"],"WAITING_CONFIRMATION")
        self.assertEqual(card["card"]["total_fen"],80000)
        self.assertEqual(self.fin.count(),0)
        self.assertEqual(self.run_tools(call("d","get_summary"))["code"],"RUN_CLOSED")

    def test_read_retry_and_budget(self):
        async def slow(city):
            await asyncio.sleep(0.2)
        for count, expected in [(1,"ATTEMPT_LIMIT"), (2,"TIMEOUT")]:
            self.h = Harness(self.flow,policy_service=slow,timeout=0.01,attempts=count)
            r = self.run_tools(call("p","get_policy",city="上海"))
            self.assertEqual(r["code"],expected)
            self.assertEqual(self.h.remaining,0)

    def test_permission_before_write(self):
        self.run_tools(call("a","check_expense"))
        with transaction(self.flow.path) as db:
            db.execute("UPDATE tasks SET can_prepare=0")
        self.assertEqual(self.run_tools(call("b","prepare_draft"))["code"],"PERMISSION_DENIED")
        self.assertEqual(self.flow.get()["version"],0)

    def test_confirm_after_revocation_or_by_other_user(self):
        self.prepare()
        with self.assertRaisesRegex(Blocked,"NOT_OWNER"):
            confirm(Workflow(self.flow.path, actor="other"), self.fin,"D17",1)
        with transaction(self.flow.path) as db:
            db.execute("UPDATE tasks SET can_submit=0")
        with self.assertRaisesRegex(Blocked,"SUBMIT_DENIED"):
            confirm(self.flow,self.fin,"D17",1)
        self.assertEqual(self.fin.count(),0)

    def test_stale_confirmation(self):
        self.prepare()
        self.flow.edit_project(1,"B")
        self.h = Harness(self.flow)
        self.prepare()
        with self.assertRaisesRegex(Blocked,"STALE_DRAFT"):
            confirm(self.flow,self.fin,"D17",1)
        self.assertEqual(self.fin.count(),0)
        self.assertEqual(confirm(self.flow,self.fin,"D17",2)["state"],"SUBMITTED")

    def test_lost_response_restart_and_reconcile(self):
        self.prepare()
        x = confirm(self.flow,self.fin,"D17",1,fault="lost")
        self.assertEqual((x["state"],self.fin.count()), ("RECONCILING",1))
        flow2, fin2 = Workflow(self.flow.path), Finance(self.fin.path)
        with patch.object(fin2,"submit",side_effect=AssertionError("重复发单")):
            self.assertEqual(confirm(flow2,fin2,"D17",1),x)
            r = reconcile(flow2,fin2)
            self.assertEqual((r["state"], r["receipt"]),("SUBMITTED","R1"))
            self.assertEqual(record(flow2,r["request_id"],None),r)
            self.assertEqual(confirm(flow2,fin2,"D17",1),r)

    def test_no_match_stays_unknown(self):
        self.prepare()
        x = confirm(self.flow,self.fin,"D17",1,fault="before")
        self.assertEqual(x["state"],"RECONCILING")
        self.assertEqual(reconcile(self.flow,self.fin),x)
        self.assertEqual(self.fin.count(),0)

    def test_interruption_after_finance_commit(self):
        self.prepare()
        with patch("submission.record",side_effect=RuntimeError("进程退出")):
            with self.assertRaises(RuntimeError):
                confirm(self.flow,self.fin,"D17",1)
        self.assertEqual(self.flow.get()["state"],"SUBMITTING")
        self.assertEqual(reconcile(Workflow(self.flow.path), self.fin)["receipt"],"R1")
        self.assertEqual(self.fin.count(),1)

    def test_same_key_different_payload(self):
        self.assertEqual(self.fin.submit("K","a"),self.fin.submit("K","a"))
        with self.assertRaisesRegex(Blocked,"KEY_PAYLOAD_CONFLICT"):
            self.fin.submit("K","b")
        self.assertEqual(self.fin.count(),1)

    def test_concurrent_clicks(self):
        self.prepare()
        start = Barrier(2,timeout=8)
        def click(_):
            other = Workflow(self.flow.path)
            start.wait()
            return confirm(other,self.fin,"D17",1)["state"]
        with patch.object(self.fin,"submit",wraps=self.fin.submit) as send:
            with ThreadPoolExecutor(max_workers=2) as pool:
                states = list(pool.map(click,range(2)))
            self.assertIn("SUBMITTED",states)
            self.assertLessEqual(set(states),{"SUBMITTING","SUBMITTED"})
            self.assertEqual(send.call_count,1)
        self.assertEqual(self.fin.count(),1)


if __name__ == "__main__":
    unittest.main()
