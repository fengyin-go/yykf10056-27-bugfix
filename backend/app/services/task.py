"""作业通知领域服务：作业单状态流转与撤派核验凭据发放。

已撤回是终态：已撤回的原作业单不能再点“发送通知”改回已确认。
撤回时在同一事务里为原单发放撤派核验凭据，并关闭该原联仍有效的派工占用。
"""
from __future__ import annotations

from typing import Any

from app.services import dispatch as dispatch_ledger
from app.services.base import BaseModuleService
from app.store import store

FINAL_STATUS = "已撤回"


class TaskService(BaseModuleService):
    MODULE = "task"
    ENTITY = "作业单"
    OPERATION_TERM = "发送通知"
    ACTION_HOLD = None
    LIST_FIELDS = ["作业日期", "作业类型", "田块编号", "农机编号", "登记编号", "驾驶员", "作业时段", "撤派核验凭据", "撤回时刻", "备注说明"]
    REQUIRED_FIELDS = ["作业日期", "作业类型", "田块编号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发送通知": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # -- 登记：补齐原联、时段和司机，方便撤回后按原联回查 ---------------

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        entry["原联"] = self._value(values, "原联") or dispatch_ledger.task_link(entry)
        entry["作业时段"] = self._value(values, "作业时段") or dispatch_ledger.task_slot(entry)
        entry["驾驶员"] = self._value(values, "驾驶员") or entry.get("负责人") or "原单司机"
        entry["撤派核验凭据"] = ""
        entry["送达时刻"] = ""
        entry["撤回时刻"] = ""
        return entry, []

    @staticmethod
    def _value(values: dict[str, Any], field: str) -> str:
        return str(values.get(field) or "").strip()

    # -- 动作：撤回是终态，撤回动作幂等并复用同一凭据 -------------------

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many([self.MODULE, dispatch_ledger.LEDGER]) as modules:
            tasks = modules[self.MODULE]
            ledger = modules[dispatch_ledger.LEDGER]
            return self._run_action(entry_id, action, tasks, ledger)

    def _run_action(
        self,
        entry_id: int,
        action: str,
        tasks: list[dict[str, Any]] | None = None,
        ledger: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        tasks = tasks if tasks is not None else store.rows(self.MODULE)
        ledger = ledger if ledger is not None else store.rows(dispatch_ledger.LEDGER)
        entry = next((row for row in tasks if row.get("id") == entry_id), None)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        current = entry.get("status")
        if current == FINAL_STATUS:
            if action == "撤回记录":
                record = dispatch_ledger.issue_withdrawal(ledger, entry)
                self._attach_withdrawal(entry, record)
                return entry, f"作业单已撤回，沿用原撤派核验凭据 {record['credential']}"
            return None, (
                f"作业单已撤回，不能再次执行「{action}」改回{target}；"
                f"原单只保留撤派核验凭据 {entry.get('撤派核验凭据') or '—'}"
            )

        if action == "撤回记录":
            record = dispatch_ledger.issue_withdrawal(ledger, entry)
            entry["status"] = FINAL_STATUS
            entry["pending"] = False
            entry["abnormal"] = True
            self._attach_withdrawal(entry, record)
            return entry, f"作业单已撤回，撤派核验凭据 {record['credential']}"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", FINAL_STATUS)
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "发送通知":
            entry["送达时刻"] = dispatch_ledger.utc_now()
        return entry, f"{self.ENTITY}已{action}"

    @staticmethod
    def _attach_withdrawal(entry: dict[str, Any], record: dict[str, Any]) -> None:
        entry["撤派核验凭据"] = record.get("credential")
        entry["原联"] = record.get("link") or dispatch_ledger.task_link(entry)
        entry["作业时段"] = record.get("slot") or dispatch_ledger.task_slot(entry)
        entry["撤回时刻"] = record.get("withdrawn_at")
        entry["pending"] = False
        entry["abnormal"] = True

    # -- 跨模块入口 ---------------------------------------------------------

    def match_machine(self, task_id: int) -> dict:
        """任务调度 → 农机调配：匹配农机，并分清真正仍可派的单。"""
        tasks = store.rows(self.MODULE)
        ledger = store.rows(dispatch_ledger.LEDGER)
        task = next((row for row in tasks if row.get("id") == task_id), None)
        if not task:
            return {"ok": False, "error": f"作业单 {task_id} 不存在"}

        machines = store.rows("machine")
        task_type = task.get("作业类型", "")
        matched = [m for m in machines if task_type.casefold() in (m.get("登记编号", "").casefold())]
        available = [m for m in machines if m.get("status") == "已确认" and not m.get("异常标记")]

        withdrawal = dispatch_ledger.find_withdrawal(ledger, task_id=int(task_id))
        machine = dispatch_ledger.task_machine(task)
        slot = dispatch_ledger.task_slot(task)
        blocking = dispatch_ledger.conflicting_dispatches(
            ledger, machine=machine, slot=slot
        ) if machine and slot else []

        dispatchable = (
            task.get("status") == "已确认"
            and withdrawal is None
            and not blocking
        )
        result: dict[str, Any] = {
            "ok": True,
            "task_id": task_id,
            "task_type": task_type,
            "field_code": task.get("田块编号"),
            "task_status": task.get("status"),
            "link": dispatch_ledger.task_link(task),
            "slot": slot,
            "machine": machine,
            "matched_machines": len(matched),
            "available_machines": len(available),
            "suggested": matched[:3] if matched else available[:3],
            "dispatchable": dispatchable,
            "dispatchable_reason": (
                "仍是真正可派的单"
                if dispatchable
                else "原单已撤回，凭撤派核验凭据办理后续核验"
                if withdrawal
                else "同一时段同台机器已有有效派工"
                if blocking
                else f"作业单状态为{task.get('status')}，尚未成为有效通知"
            ),
        }
        if withdrawal is not None:
            result["withdrawal"] = dispatch_ledger.withdrawal_view(ledger, withdrawal, tasks)
        if machine:
            result["machine_state"] = dispatch_ledger.machine_state(ledger, tasks, machine)
        return result

    def withdrawal_info(self, task_id: int) -> dict:
        tasks = store.rows(self.MODULE)
        ledger = store.rows(dispatch_ledger.LEDGER)
        task = next((row for row in tasks if row.get("id") == task_id), None)
        if task is None:
            return {"ok": False, "error": f"作业单 {task_id} 不存在"}
        return dispatch_ledger.task_withdrawal_view(ledger, task, tasks)

    def next_dispatch_info(self, task_id: int) -> dict:
        """作业通知工作台：已撤回原单的撤派核验凭据与下一张可派作业单。"""
        tasks = store.rows(self.MODULE)
        ledger = store.rows(dispatch_ledger.LEDGER)
        task = next((row for row in tasks if row.get("id") == task_id), None)
        if task is None:
            return {"ok": False, "error": f"作业单 {task_id} 不存在"}
        withdrawal = dispatch_ledger.find_withdrawal(ledger, task_id=int(task_id))
        if withdrawal is None:
            return {"ok": False, "error": "作业单尚未撤回，没有撤派核验凭据"}
        view = dispatch_ledger.withdrawal_view(ledger, withdrawal, tasks)
        return {"ok": True, **view}

    def record_driver_fact(self, task_id: int, *, accepted: bool, arrived: bool,
                           reported_at: str | None = None, driver: str | None = None,
                           request_id: str | None = None) -> tuple[dict | None, str]:
        """登记原联司机在撤回前后实际接单或到场的事实。"""
        with store.edit_many([self.MODULE, dispatch_ledger.LEDGER]) as modules:
            tasks = modules[self.MODULE]
            ledger = modules[dispatch_ledger.LEDGER]
            task = next((row for row in tasks if row.get("id") == task_id), None)
            if task is None:
                return None, f"作业单 {task_id} 不存在或已归档"
            if not accepted and not arrived:
                return None, "请至少登记司机已接单或已到场"
            fact = dispatch_ledger.record_driver_fact(
                ledger,
                task,
                accepted=accepted,
                arrived=arrived,
                reported_at=reported_at,
                driver=driver,
                request_id=request_id,
            )
            withdrawal = dispatch_ledger.find_withdrawal(
                ledger, task_id=int(task_id), link=dispatch_ledger.task_link(task)
            )
            if withdrawal is not None:
                dispatch_ledger.settle_pending_for_credential(
                    ledger, withdrawal.get("credential") or "", fact
                )
            return fact, "已按原联登记司机现场事实"
