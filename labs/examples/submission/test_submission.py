"""运行 python -B -m unittest -v。所有测试只读写各自的临时目录。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from crash import restart
from finance import Finance, Rejected, transaction
from race import race
from recovery import take_due, tick
from submission import Service, SNAPSHOT

KEY = "E7:T17:D17:v1:submit"


class Lab(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def make(self, **options):
        self.remote = Finance(self.root / "finance.db", **options)
        self.app = Service(self.root / "app.db", self.remote)
        return self.app

    def test_two_reads_and_late_unique_constraint(self):
        result = race(self.root, claim_first=False, dedupe=False)
        self.assertEqual((result["local"], result["sends"]), (1, 2))
        self.assertEqual(result["receipts"], ["R1", "R2"])

    def test_downstream_protects_actual_effect(self):
        result = race(self.root, claim_first=False, dedupe=True)
        self.assertEqual(result["sends"], 2)
        self.assertEqual(result["replies"], ["R1", "R1"])
        self.assertEqual(result["receipts"], ["R1"])

    def test_first_claim_works_even_without_remote_dedupe(self):
        result = race(self.root, claim_first=True, dedupe=False)
        self.assertEqual((result["sends"], result["local"]), (1, 1))
        self.assertEqual(result["replies"], ["R1", "SUBMITTING"])
        self.assertEqual(result["receipts"], ["R1"])

    def test_two_sessions_same_receipt(self):
        app = self.make()
        first = app.confirm()
        other = Service(app.path, self.remote)
        self.assertEqual(first["request_id"], KEY)
        self.assertEqual(other.confirm(), first)
        self.assertEqual(self.remote.sent, [(KEY, SNAPSHOT)])

    def test_stale_version_and_wrong_owner(self):
        app = self.make()
        with self.assertRaisesRegex(Rejected, "STALE_DRAFT"):
            app.confirm(version=2)
        with self.assertRaisesRegex(Rejected, "NOT_OWNER"):
            Service(app.path, self.remote, actor="E8").confirm()
        self.assertEqual(app.view()["status"], "WAIT_CONFIRM")
        self.assertEqual(self.remote.sent, [])

    def test_transaction_rolls_back_if_binding_fails(self):
        app = self.make()
        with transaction(app.path) as db:
            db.execute("""CREATE TRIGGER fail_binding BEFORE UPDATE ON drafts
                          BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaisesRegex(Rejected, "DRAFT_ALREADY_BOUND"):
            app.confirm()
        with transaction(app.path, write=False) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        self.assertEqual(self.remote.sent, [])
        self.assertEqual(app.view()["status"], "WAIT_CONFIRM")

    def test_same_key_different_payload_local(self):
        app = self.make()
        app.confirm()
        with transaction(app.path) as db:
            db.execute("UPDATE drafts SET payload=?", (SNAPSHOT.replace("80000","90000"),))
        with self.assertRaisesRegex(Rejected, "KEY_PAYLOAD_CONFLICT"):
            app.confirm()
        self.assertEqual(len(self.remote.sent), 1)

    def test_same_key_different_payload_remote(self):
        self.make()
        self.remote.submit(KEY, SNAPSHOT)
        with self.assertRaisesRegex(Rejected, "KEY_PAYLOAD_CONFLICT"):
            self.remote.submit(KEY, SNAPSHOT.replace("80000","90000"))
        self.assertEqual(self.remote.receipts(), ["R1"])

    def test_reuse_of_invoice_needs_another_rule(self):
        self.make()
        self.remote.submit(KEY, SNAPSHOT)
        second = SNAPSHOT.replace("T17","T18").replace("D17","D18")
        self.remote.submit("E7:T18:D18:v1:submit", second)
        self.assertEqual(self.remote.receipts(), ["R1", "R2"])

    def test_lost_receipt_only_lookup(self):
        app = self.make()
        self.assertEqual(app.confirm(fault="lost")["status"], "RECONCILING")
        self.assertEqual(app.confirm()["status"], "RECONCILING")
        self.assertEqual(tick(app, 4)["checks"], 0)
        self.assertEqual(tick(app, 5)["receipt"], "R1")
        self.assertEqual(tick(app, 100)["checks"], 1)
        self.assertEqual(self.remote.queries, [KEY])
        self.assertEqual(len(self.remote.sent), 1)

    def test_not_found_is_inconclusive(self):
        app = self.make()
        app.confirm(fault="before")
        for now in (5, 15):
            self.assertEqual(tick(app, now)["status"], "RECONCILING")
        self.assertEqual(tick(app, 35)["status"], "MANUAL_REVIEW")
        self.assertEqual(tick(app, 500)["checks"], 3)
        self.assertEqual(app.confirm()["status"], "MANUAL_REVIEW")
        self.assertEqual(len(self.remote.sent), 1)
        self.assertEqual(self.remote.receipts(), [])

    def test_opt_in_replay_original_key_and_payload(self):
        app = self.make()
        app.confirm(fault="before")
        tick(app, 5, allow_replay=True)
        self.assertEqual(tick(app, 14, allow_replay=True)["checks"], 1)
        self.assertEqual(tick(app, 15, allow_replay=True)["receipt"], "R1")
        self.assertEqual(self.remote.sent, [(KEY, SNAPSHOT)] * 2)
        self.assertEqual(self.remote.receipts(), ["R1"])

    def test_delayed_visibility_reuses_receipt(self):
        app = self.make(lookups=["hidden", "hidden"])
        app.confirm(fault="lost")
        tick(app, 5, allow_replay=True)
        self.assertEqual(tick(app, 15, allow_replay=True)["receipt"], "R1")
        self.assertEqual(len(self.remote.sent), 2)
        self.assertEqual(self.remote.receipts(), ["R1"])

    def test_no_remote_guarantee_never_resend(self):
        app = self.make(dedupe=False, lookups=["hidden", "hidden"])
        app.confirm(fault="lost")
        for now in (5, 15, 35):
            item = tick(app, now, allow_replay=True)
        self.assertEqual(item["receipt"], "R1")
        self.assertEqual(len(self.remote.sent), 1)

    def test_lookup_timeout_is_not_a_miss(self):
        app = self.make(lookups=["offline"] * 3)
        app.confirm(fault="lost")
        for now in (5, 15, 35):
            item = tick(app, now, allow_replay=True)
        self.assertEqual(item["status"], "MANUAL_REVIEW")
        self.assertEqual(self.remote.receipts(), ["R1"])
        self.assertEqual(len(self.remote.sent), 1)

    def test_replay_permission_is_rechecked(self):
        app = self.make()
        app.confirm(fault="before")
        tick(app, 5, allow_replay=True)
        with transaction(app.path) as db:
            db.execute("UPDATE drafts SET can_submit=0")
        self.assertEqual(tick(app, 15, allow_replay=True)["replays"], 0)
        self.assertEqual(len(self.remote.sent), 1)

    def test_replay_timeout_uses_remaining_check(self):
        app = self.make()
        app.confirm(fault="before")
        tick(app, 5, allow_replay=True)
        during = tick(app, 15, allow_replay=True, replay_fault="lost")
        self.assertEqual(during["last_event"], "REPLAY_TIMEOUT")
        self.assertEqual(tick(app, 35, allow_replay=True)["receipt"], "R1")
        self.assertEqual(len(self.remote.sent), 2)
        self.assertEqual(self.remote.receipts(), ["R1"])

    def test_late_timeout_cannot_overwrite_receipt(self):
        app = self.make()
        success = app.confirm()
        self.assertEqual(app.record(KEY, None, "TIMEOUT"), success)
        with self.assertRaisesRegex(Rejected, "RECEIPT_CONFLICT"):
            app.record(KEY, "R2", "ACK")
        self.assertEqual(app.view(), success)

    def test_no_open_app_write_during_submission(self):
        app = self.make()
        original = self.remote.submit

        def checked(*args, **kwargs):
            with transaction(app.path) as db:
                self.assertEqual(db.execute("SELECT status FROM actions").fetchone()[0],
                                 "SUBMITTING")
            return original(*args, **kwargs)

        self.remote.submit = checked
        self.assertEqual(app.confirm()["receipt"], "R1")

    def test_two_workers_only_one_lookup_per_due_time(self):
        app = self.make()
        app.confirm(fault="before")
        barrier = Barrier(2)

        def run(_):
            barrier.wait(timeout=10)
            tick(app, 5)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(run, range(2)))
        self.assertEqual(self.remote.queries, [KEY])
        self.assertEqual(app.view()["checks"], 1)

    def test_interrupted_last_check_goes_to_manual(self):
        app = self.make()
        app.confirm(fault="before")
        tick(app, 5)
        tick(app, 15)
        take_due(app, 35)  # 领取最后一轮检查后中断
        self.assertEqual(tick(app, 55)["status"], "MANUAL_REVIEW")

    def test_process_exit_before_send(self):
        app = restart(self.root, "after_claim")
        self.assertEqual(app.view()["status"], "SUBMITTING")
        self.assertEqual(app.finance.receipts(), [])
        tick(app, 5, allow_replay=True)
        self.assertEqual(tick(app, 15, allow_replay=True)["receipt"], "R1")
        self.assertEqual(app.finance.sent, [(KEY, SNAPSHOT)])

    def test_process_exit_after_finance(self):
        app = restart(self.root, "after_finance")
        self.assertEqual(app.view()["status"], "SUBMITTING")
        self.assertEqual(app.finance.receipts(), ["R1"])
        self.assertEqual(tick(app, 5)["receipt"], "R1")
        self.assertEqual(app.finance.sent, [])  # 重启之后没有再发
        self.assertEqual(app.finance.queries, [KEY])


if __name__ == "__main__":
    unittest.main()
