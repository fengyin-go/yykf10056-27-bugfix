"""回归用例：撤派状态流转、撤派核验凭据与派工占用。

运行：cd backend && .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("WORKBENCH_DB", str(Path(tempfile.mkdtemp()) / "unittest.sqlite3"))

from app.services import SERVICES  # noqa: E402
from app.services import dispatch as ledger_api  # noqa: E402
from app.store import store  # noqa: E402


def reset_modules():
    with store.edit_many(["task", "machine", ledger_api.LEDGER]) as modules:
        for name, rows in modules.items():
            rows.clear()
        modules["task"].extend(
            [
                {
                    "id": 1,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "作业日期": "2026-10-01",
                    "作业类型": "收割",
                    "田块编号": "F-OLD",
                    "农机编号": "MACH-1",
                    "登记编号": "OLD-1",
                    "驾驶员": "老司机",
                    "作业时段": "2026-10-01 上午",
                },
                {
                    "id": 2,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "作业日期": "2026-10-01",
                    "作业类型": "收割",
                    "田块编号": "F-NEW",
                    "农机编号": "MACH-1",
                    "登记编号": "NEW-2",
                    "驾驶员": "新司机",
                    "作业时段": "2026-10-01 上午",
                },
            ]
        )


class WithdrawalFlowTest(unittest.TestCase):
    def setUp(self):
        reset_modules()
        self.task = SERVICES["task"]
        self.machine = SERVICES["machine"]

    def withdraw(self, attr_name):
        entry, message = self.task.run_action(1, "撤回记录")
        self.assertIsNotNone(entry, message)
        return entry

    def test_withdrawn_task_cannot_be_resent(self):
        entry = self.withdraw(None)
        self.assertEqual(entry["status"], "已撤回")
        credential = entry["撤派核验凭据"]
        self.assertTrue(credential)

        again, message = self.task.run_action(1, "发送通知")
        self.assertIsNone(again)
        self.assertIn("已撤回", message)
        stored = store.find("task", 1)
        self.assertEqual(stored["status"], "已撤回")
        self.assertEqual(stored["撤派核验凭据"], credential)

    def test_repeat_withdraw_reuses_same_credential(self):
        first = self.withdraw(None)
        second, message = self.task.run_action(1, "撤回记录")
        self.assertEqual(second["撤派核验凭据"], first["撤派核验凭据"])
        self.assertIn("沿用", message)

    def test_withdrawal_view_exposes_credential_and_next_task(self):
        self.withdraw(None)
        view = self.task.withdrawal_info(1)
        self.assertTrue(view["ok"])
        self.assertEqual(view["withdrawal"]["next_task"]["link"], "NEW-2")

    def test_machine_verification_separates_dispatchable_orders(self):
        self.withdraw(None)
        state = self.machine.machine_state("MACH-1")
        dispatchable_links = [row["link"] for row in state["dispatchable"]]
        blocked_links = [row["link"] for row in state["blocked"]]
        self.assertIn("NEW-2", dispatchable_links)
        self.assertIn("OLD-1", blocked_links)
        self.assertNotIn("OLD-1", dispatchable_links)

    def test_dispatch_pending_then_old_link_fact_settles_handover(self):
        entry = self.withdraw(None)
        credential = entry["撤派核验凭据"]

        dispatch, message = self.machine.dispatch_next(
            credential=credential, request_id="REQ-1")
        self.assertEqual(dispatch["state"], ledger_api.STATE_PENDING)
        self.assertEqual(dispatch["link"], "NEW-2")
        self.assertIn("OLD-1", message)

        state = self.machine.machine_state("MACH-1")
        self.assertFalse(state["can_handover"])
        self.assertIsNone(state["handover_at"])
        self.assertEqual(state["waiting_for"][0]["awaiting_link"], "OLD-1")

        fact, _ = self.machine.record_old_link_fact(
            link="OLD-1", accepted=True, arrived=True,
            reported_at="2026-10-01T07:30:00+08:00", request_id="REQ-2")
        self.assertEqual(fact["departure_at"], "2026-10-01T07:30:00+08:00")

        state = self.machine.machine_state("MACH-1")
        self.assertTrue(state["can_handover"])
        self.assertTrue(state["handover_at"])
        self.assertEqual(state["pending_occupancies"], [])
        self.assertEqual(state["old_departures"][0]["link"], "OLD-1")
        self.assertTrue(state["valid_notifications"])

    def test_old_link_fact_before_withdrawal_is_readable_after(self):
        self.task.record_driver_fact(
            1, accepted=True, arrived=True,
            reported_at="2026-10-01T06:50:00+08:00")
        self.withdraw(None)
        view = self.machine.old_link_fact("OLD-1")
        self.assertTrue(view["ok"])
        self.assertTrue(view["driver_fact"]["arrived"])
        self.assertTrue(view["driver_fact"]["accepted"])

    def test_replay_after_reconnect_returns_same_dispatch(self):
        entry = self.withdraw(None)
        credential = entry["撤派核验凭据"]
        first, _ = self.machine.dispatch_next(credential=credential, request_id="REQ-9")
        second, _ = self.machine.dispatch_next(credential=credential, request_id="REQ-9")
        self.assertEqual(first["dispatch_id"], second["dispatch_id"])
        self.assertEqual(
            len(ledger_api.dispatches_for(store.rows(ledger_api.LEDGER), credential=credential)),
            1,
        )
        self.assertEqual(second["withdrawal"]["task_id"], 1)

    def test_withdrawn_original_cannot_be_dispatch_target(self):
        entry = self.withdraw(None)
        record, message = self.machine.dispatch_next(
            credential=entry["撤派核验凭据"], task_id=1)
        self.assertIsNone(record)
        self.assertIn("已撤回", message)

    def test_same_slot_same_machine_cannot_have_two_valid_dispatches(self):
        # 同机同时段出现两份派工申请：先为 NEW-2 落一笔有效占用，
        # 另一张已撤回原单的凭据再办第三单时只能记为冲突。
        with store.edit_many(["task", ledger_api.LEDGER]) as modules:
            modules["task"].append(
                {
                    "id": 3,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "作业日期": "2026-10-01",
                    "作业类型": "收割",
                    "田块编号": "F-THIRD",
                    "农机编号": "MACH-1",
                    "登记编号": "NEW-3",
                    "驾驶员": "新司机",
                    "作业时段": "2026-10-01 上午",
                }
            )
            modules["task"].append(
                {
                    "id": 4,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "作业日期": "2026-10-01",
                    "作业类型": "收割",
                    "田块编号": "F-OLD2",
                    "农机编号": "MACH-1",
                    "登记编号": "OLD-4",
                    "驾驶员": "老司机",
                    "作业时段": "2026-10-01 上午",
                }
            )
        first = self.withdraw(None)
        self.task.run_action(4, "撤回记录")
        second_credential = store.find("task", 4)["撤派核验凭据"]

        self.machine.record_old_link_fact(
            link="OLD-1", accepted=True, arrived=True,
            reported_at="2026-10-01T07:00:00+08:00")
        settled, _ = self.machine.dispatch_next(
            credential=first["撤派核验凭据"], request_id="REQ-A")
        self.assertEqual(settled["state"], ledger_api.STATE_VALID)
        conflict, message = self.machine.dispatch_next(
            credential=second_credential, task_id=3, request_id="REQ-B")
        self.assertIsNotNone(conflict, message)
        self.assertEqual(conflict["state"], ledger_api.STATE_CONFLICT)
        self.assertIn("同一时段同台机器", message)

        valid = [
            row
            for row in ledger_api.dispatches_for(
                store.rows(ledger_api.LEDGER), machine="MACH-1", slot="2026-10-01 上午")
            if row["state"] == ledger_api.STATE_VALID
        ]
        self.assertEqual(len(valid), 1)


if __name__ == "__main__":
    unittest.main()
