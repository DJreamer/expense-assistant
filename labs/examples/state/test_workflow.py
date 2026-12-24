"""真实执行本地 SQLite 事务。python -B -m unittest -v"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import json
import subprocess
import sys
import unittest

from workflow import Blocked, BY_STATE, Workflow


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"state.db"
        self.w = Workflow(self.path)

    def row(self):
        return self.w.offer()[0]

    def names(self):
        return {t["function"]["name"] for t in self.w.offer()[1]}

    def call(self, name):
        return self.w.call(name, {}, self.row()["revision"])

    def draft(self):
        self.w.upload("equal")
        self.call("check_expense")
        self.call("prepare_draft")

    def test_query_changes_nothing(self):
        before = self.row()
        self.assertEqual(self.call("get_policy")["limit_per_night_fen"], 40000)
        self.assertEqual(before, self.call("get_summary"))
        self.assertEqual(self.names(), {"get_policy", "get_summary"})

    def test_tools_refreshed_every_round(self):
        self.w.upload("equal")
        self.assertEqual(self.names(), BY_STATE["READY"])
        self.call("check_expense")
        self.assertIn("prepare_draft", self.names())
        self.assertNotIn("check_expense", self.names())
        self.call("prepare_draft")
        self.assertEqual(self.names(), BY_STATE["WAIT_CONFIRM"])
        self.assertFalse(any("submit_expense" in items for items in BY_STATE.values()))

    def test_no_shortcut(self):
        for name in ("check_expense", "prepare_draft", "submit_expense", "confirm", "set_state"):
            with self.subTest(name=name), self.assertRaisesRegex(Blocked, "TOOL_NOT_ALLOWED"):
                self.call(name)
        self.assertEqual(self.w.receipt_count(), 0)

    def test_model_cannot_rewrite_fields(self):
        self.w.upload("equal")
        with self.assertRaisesRegex(Blocked,"INVALID_ARGUMENTS"):
            self.w.call("check_expense", {"total_fen":1, "owner":"other"}, self.row()["revision"])
        self.assertEqual(self.row()["total_fen"], 80000)

    def test_over_limit(self):
        self.w.upload("over")
        self.assertEqual(self.call("check_expense"), {"state":"REVIEW", "over_nights":[1]})
        with self.assertRaises(Blocked):
            self.call("prepare_draft")

    def test_precheck_only(self):
        self.w = Workflow(self.path.with_name("check.db"), intent="check")
        self.w.upload("equal")
        self.call("check_expense")
        self.assertNotIn("prepare_draft", self.names())
        with self.assertRaises(Blocked):
            self.call("prepare_draft")

    def test_tool_permissions_rechecked_at_execution(self):
        self.w.upload("equal")
        self.call("check_expense")
        row = self.row()
        self.assertIn("prepare_draft", self.names())
        with self.w.transaction() as db:
            db.execute("UPDATE task SET can_prepare=0")
        with self.assertRaisesRegex(Blocked,"TOOL_NOT_ALLOWED"):
            self.w.call("prepare_draft", {}, row["revision"])

    def test_stale_model_response(self):
        self.w.upload("equal")
        old_revision = self.row()["revision"]
        self.call("check_expense")
        self.call("prepare_draft")
        self.w.edit_project(1,"B")
        self.assertEqual(self.row()["state"], "READY")
        with self.assertRaisesRegex(Blocked, "STALE_TURN"):
            self.w.call("check_expense", {}, old_revision)

    def test_changed_draft_invalidates_old_confirm(self):
        self.draft()
        self.w.edit_project(1,"B")
        with self.assertRaisesRegex(Blocked,"NOT_CONFIRMABLE"):
            self.w.confirm("D17",1)
        self.call("check_expense")
        self.call("prepare_draft")
        with self.assertRaisesRegex(Blocked,"STALE_DRAFT"):
            self.w.confirm("D17",1)
        self.assertEqual(self.w.receipt_count(),0)
        self.w.confirm("D17",2)
        with self.w.transaction() as db:
            data = db.execute("SELECT snapshot FROM receipts").fetchone()[0]
        self.assertEqual(json.loads(data)["project"],"B")

    def test_invalid_confirmation_and_owner(self):
        self.draft()
        for who, draft, ver in [("other","D17",1),("E7","other",1),("E7","D17",True)]:
            with self.assertRaises(Blocked):
                Workflow(self.path, actor=who).confirm(draft,ver)
        with self.w.transaction() as db:
            db.execute("UPDATE task SET can_submit=0")
        with self.assertRaisesRegex(Blocked, "SUBMIT_DENIED"):
            self.w.confirm("D17",1)
        self.assertEqual(self.w.receipt_count(),0)

    def test_snapshot_changed(self):
        self.draft()
        with self.w.transaction() as db:
            db.execute("UPDATE task SET total_fen=90000")
        with self.assertRaisesRegex(Blocked,"SNAPSHOT_CHANGED"):
            self.w.confirm("D17",1)
        self.assertEqual(self.w.receipt_count(), 0)

    def test_cancel(self):
        self.draft()
        self.w.cancel(self.row()["revision"])
        with self.assertRaises(Blocked):
            self.w.confirm("D17",1)
        self.assertEqual(self.row()["state"], "CANCELLED")

    def test_resume_in_another_process(self):
        self.draft()
        code = ("from workflow import Workflow; import sys; w=Workflow(sys.argv[1]); "
                "print(w.offer()[0]['state']); print(w.confirm('D17',1)['receipt'])")
        result = subprocess.check_output([sys.executable,"-B","-c",code,str(self.path)],
                                         cwd=Path(__file__).parent, text=True)
        self.assertEqual(result.splitlines(),["WAIT_CONFIRM","R52"])
        self.assertEqual(self.row()["state"],"SUBMITTED")

    def test_two_concurrent_confirmations(self):
        self.draft()
        gate = Barrier(2, timeout=8)
        def click(i):
            client = Workflow(self.path)
            gate.wait()
            return client.confirm("D17",1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(click, range(2)))
        self.assertEqual({r["receipt"] for r in results}, {"R52"})
        self.assertEqual(sorted(r["reused"] for r in results), [False, True])
        self.assertEqual(self.w.receipt_count(), 1)


if __name__ == "__main__":
    unittest.main()
