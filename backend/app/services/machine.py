"""农机调度领域服务：保留调度动作，并提供撤派核验与派工办理入口。

农机调度凭通知工作台发放的「撤派核验凭据」关联原通知：
- 核对司机在原联撤回前后实际到场或接单的事实；
- 为同一时段同台机器的下一张作业单实际办理派工占用；
- 分清真正仍可派的单，说明待核占用在等哪一笔现场应答、何时可交机。
"""
from __future__ import annotations

from typing import Any

from app.services import dispatch as dispatch_ledger
from app.services.base import BaseModuleService
from app.store import store


class MachineService(BaseModuleService):
    MODULE = "machine"
    ENTITY = "农机"
    OPERATION_TERM = "确认调度"
    ACTION_HOLD = None
    LIST_FIELDS = ["农机编号", "农机类型", "驾驶员", "适用田块", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["农机编号", "农机类型", "驾驶员"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认调度": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # -- 凭据核验 -----------------------------------------------------------

    def _lookup_credential(
        self, ledger: list[dict[str, Any]], credential: str
    ) -> dict[str, Any] | None:
        return dispatch_ledger.find_withdrawal(ledger, credential=credential.strip())

    def verify_credential(self, credential: str) -> dict[str, Any]:
        """后续核验入口：凭撤派核验凭据回查原通知、原联事实与可派性。"""
        tasks = store.rows("task")
        ledger = store.rows(dispatch_ledger.LEDGER)
        withdrawal = self._lookup_credential(ledger, credential)
        if withdrawal is None:
            return {"ok": False, "error": f"撤派核验凭据 {credential} 不存在或已失效"}
        view = dispatch_ledger.withdrawal_view(ledger, withdrawal, tasks)
        machine = str(withdrawal.get("machine") or "")
        return {
            "ok": True,
            "credential": credential,
            "withdrawal": view,
            "machine_state": (
                dispatch_ledger.machine_state(ledger, tasks, machine) if machine else None
            ),
        }

    # -- 司机按原联登记已到场/已接单事实 -----------------------------------

    def record_old_link_fact(
        self,
        *,
        link: str,
        accepted: bool,
        arrived: bool,
        reported_at: str | None = None,
        driver: str | None = None,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """司机拿旧联在农机工作台实际登记此前已到场的事实。

        即使原作业单已经撤回，也按原联回查并落账；已到场的出车事实单独说明。
        """
        with store.edit_many(["task", dispatch_ledger.LEDGER]) as modules:
            tasks = modules["task"]
            ledger = modules[dispatch_ledger.LEDGER]
            if not accepted and not arrived:
                return None, "请至少登记司机已接单或已到场"
            withdrawal = dispatch_ledger.find_withdrawal(ledger, link=link)
            task = next(
                (
                    row
                    for row in tasks
                    if dispatch_ledger.task_link(row) == link
                    or row.get("id") == (withdrawal or {}).get("task_id")
                ),
                None,
            )
            if task is None and withdrawal is None:
                return None, f"原联 {link} 不存在，无法回查"
            if task is None:
                return None, (
                    f"原联 {link} 的原通知已归档，无法登记现场事实；"
                    f"可凭撤派核验凭据 {withdrawal.get('credential')} 核验"
                )

            fact = dispatch_ledger.record_driver_fact(
                ledger,
                task,
                accepted=accepted,
                arrived=arrived,
                reported_at=reported_at,
                driver=driver,
                source="农机工作台旧联登记",
                request_id=request_id,
            )
            if withdrawal is not None:
                dispatch_ledger.settle_pending_for_credential(
                    ledger, withdrawal.get("credential") or "", fact
                )
            return fact, "已按原联登记司机现场事实"

    # -- 办理下一张作业单的派工 -------------------------------------------

    def dispatch_next(
        self,
        *,
        credential: str,
        task_id: int | None = None,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """凭撤派核验凭据实际办理下一张作业单的派工占用。

        同一凭据的重复请求返回同一笔占用（幂等），不会给新旧两单同时登记有效派工。
        """
        with store.edit_many(["task", dispatch_ledger.LEDGER]) as modules:
            tasks = modules["task"]
            ledger = modules[dispatch_ledger.LEDGER]
            withdrawal = self._lookup_credential(ledger, credential)
            if withdrawal is None:
                return None, f"撤派核验凭据 {credential} 不存在或已失效"

            replayed = dispatch_ledger.find_by_request(ledger, request_id)
            if (
                replayed is not None
                and replayed.get("kind") == dispatch_ledger.KIND_DISPATCH
                and replayed.get("credential") != withdrawal.get("credential")
            ):
                return None, "请求编号已被另一笔办理使用"

            target = None
            if task_id is not None:
                target = next((row for row in tasks if row.get("id") == task_id), None)
                if target is None:
                    return None, f"作业单 {task_id} 不存在或已归档"

            # 带相同 request_id 的重放会走同一凭据分支，返回同一笔占用。
            return dispatch_ledger.process_dispatch(
                ledger,
                tasks,
                withdrawal,
                task=target,
                request_id=request_id,
            )

    # -- 本机占用与交机时点 -------------------------------------------------

    def machine_state(self, machine: str) -> dict[str, Any]:
        tasks = store.rows("task")
        ledger = store.rows(dispatch_ledger.LEDGER)
        return dispatch_ledger.machine_state(ledger, tasks, machine)

    def old_link_fact(self, link: str) -> dict[str, Any]:
        """按原联回查司机在撤回前已实际接单或到场的事实。"""
        ledger = store.rows(dispatch_ledger.LEDGER)
        view = dispatch_ledger.link_fact_view(ledger, link)
        if view is None:
            return {"ok": False, "error": f"原联 {link} 没有可回查的记录"}
        return view
