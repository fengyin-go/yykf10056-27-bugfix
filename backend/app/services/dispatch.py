"""撤派核验凭据与派工占用账本。

作业单被撤回后不再允许重新发送；通知工作台改为发放一份「撤派核验凭据」。
农机调度凭该凭据关联回原通知与原联（登记编号），核对司机在撤回前后实际
到场或接单的事实，再为同一时段的下一张作业单办理派工占用。

账本存放在内部模块 ``_dispatch`` 中，不参与业务导航、概览统计与交接冻结。
所有写入都在 ``store.edit_many`` 的同一事务内完成，保证撤回、司机事实和
派工占用三者不会各写一半。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

LEDGER = "_dispatch"

KIND_WITHDRAWAL = "withdrawal"
KIND_FACT = "driver_fact"
KIND_DISPATCH = "dispatch"

STATE_PENDING = "待核"
STATE_VALID = "有效"
STATE_CONFLICT = "冲突"
STATE_WITHDRAWN = "已随撤回关闭"
STATE_CANCELLED = "已取消"
STATE_SETTLED = "已交机"

FINAL_TASK_STATUS = "已撤回"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 字段归一化
# ---------------------------------------------------------------------------

def task_link(task: dict[str, Any]) -> str:
    """原联：优先用登记编号，没有时退回作业单编号。"""
    for key in ("登记编号", "原联", "作业单编号"):
        value = str(task.get(key) or "").strip()
        if value:
            return value
    return f"作业单-{task.get('id')}"


def task_slot(task: dict[str, Any]) -> str:
    """时段：作业日期就是当前调度粒度；若以后补了时段字段则优先使用。"""
    for key in ("作业时段", "时段", "作业日期", "日期"):
        value = str(task.get(key) or "").strip()
        if value:
            return value
    return ""


def task_machine(task: dict[str, Any]) -> str:
    for key in ("农机编号", "农机", "机具编号"):
        value = str(task.get(key) or "").strip()
        if value:
            return value
    return ""


def task_driver(task: dict[str, Any]) -> str:
    for key in ("驾驶员", "司机", "负责人", "操作手"):
        value = str(task.get(key) or "").strip()
        if value:
            return value
    return "原单司机"


def task_snapshot(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_id": task.get("id"),
        "link": task_link(task),
        "status": task.get("status"),
        "machine": task_machine(task),
        "slot": task_slot(task),
        "作业日期": task.get("作业日期"),
        "作业类型": task.get("作业类型"),
        "田块编号": task.get("田块编号"),
        "司机": task_driver(task),
    }


def same_slot(left: str, right: str) -> bool:
    return left.strip() == right.strip()


# ---------------------------------------------------------------------------
# 账本查询
# ---------------------------------------------------------------------------

def next_record_id(ledger: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in ledger), default=0) + 1


def find_by_request(ledger: list[dict[str, Any]], request_id: str | None) -> dict[str, Any] | None:
    if not request_id:
        return None
    return next((row for row in reversed(ledger) if row.get("request_id") == request_id), None)


def find_withdrawal(
    ledger: list[dict[str, Any]],
    *,
    task_id: int | None = None,
    credential: str | None = None,
    link: str | None = None,
) -> dict[str, Any] | None:
    for row in reversed(ledger):
        if row.get("kind") != KIND_WITHDRAWAL:
            continue
        if row.get("status") != "有效":
            continue
        if credential is not None and row.get("credential") == credential:
            return row
        if task_id is not None and row.get("task_id") == task_id:
            return row
        if link is not None and row.get("link") == link and task_id is None and credential is None:
            return row
    return None


def find_fact(
    ledger: list[dict[str, Any]],
    *,
    link: str | None = None,
    task_id: int | None = None,
) -> dict[str, Any] | None:
    for row in reversed(ledger):
        if row.get("kind") != KIND_FACT:
            continue
        if link is not None and row.get("link") != link:
            continue
        if task_id is not None and row.get("task_id") != task_id:
            continue
        if link is None and task_id is None:
            continue
        return row
    return None


def dispatches_for(
    ledger: list[dict[str, Any]],
    *,
    machine: str | None = None,
    slot: str | None = None,
    credential: str | None = None,
    task_id: int | None = None,
) -> list[dict[str, Any]]:
    result = []
    for row in ledger:
        if row.get("kind") != KIND_DISPATCH:
            continue
        if machine is not None and row.get("machine") != machine:
            continue
        if slot is not None and row.get("slot") != slot:
            continue
        if credential is not None and row.get("credential") != credential:
            continue
        if task_id is not None and row.get("task_id") != task_id:
            continue
        result.append(row)
    return result


def conflicting_dispatches(
    ledger: list[dict[str, Any]],
    *,
    machine: str,
    slot: str,
    exclude_id: int | None = None,
) -> list[dict[str, Any]]:
    """同一时段同台机器只能有一笔在用派工（有效或待核都算占用）。"""
    return [
        row
        for row in ledger
        if row.get("kind") == KIND_DISPATCH
        and row.get("state") in (STATE_VALID, STATE_PENDING)
        and row.get("machine") == machine
        and same_slot(str(row.get("slot") or ""), slot)
        and row.get("id") != exclude_id
    ]


# ---------------------------------------------------------------------------
# 写入：撤回凭据、司机事实、派工占用
# ---------------------------------------------------------------------------

def issue_withdrawal(
    ledger: list[dict[str, Any]],
    task: dict[str, Any],
    *,
    request_id: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """为作业单发放撤派核验凭据，并关闭该原联此前仍有效的派工占用。"""
    now = now or utc_now()
    existing = find_withdrawal(ledger, task_id=int(task["id"]))
    if existing is not None:
        return existing

    link = task_link(task)
    machine = task_machine(task)
    slot = task_slot(task)
    sequence = sum(
        1 for row in ledger if row.get("kind") == KIND_WITHDRAWAL and row.get("task_id") == task.get("id")
    ) + 1
    credential = f"WDR-{int(task['id']):04d}-{sequence}"
    fact = find_fact(ledger, link=link, task_id=int(task["id"]))
    if fact is not None:
        fact["withdrawal_credential"] = credential

    closed = []
    for row in ledger:
        if row.get("kind") != KIND_DISPATCH:
            continue
        if row.get("state") not in (STATE_VALID, STATE_PENDING, STATE_CONFLICT):
            continue
        if not (row.get("task_id") == task.get("id") or row.get("link") == link):
            continue
        row["state"] = STATE_WITHDRAWN
        row["closed_at"] = now
        row["released_at"] = now
        row["handover_at"] = now
        row["awaiting"] = None
        row["message"] = f"原作业单已撤回，占用于 {now} 关闭"
        closed.append(row.get("id"))

    record = {
        "id": next_record_id(ledger),
        "kind": KIND_WITHDRAWAL,
        "credential": credential,
        "task_id": task.get("id"),
        "link": link,
        "machine": machine,
        "slot": slot,
        "prior_status": task.get("status"),
        "status": "有效",
        "withdrawn_at": now,
        "driver": task_driver(task),
        "driver_fact": _fact_summary(fact),
        "closed_dispatch_ids": closed,
        "task_snapshot": task_snapshot(task),
        "request_id": request_id,
    }
    ledger.append(record)
    return record


def record_driver_fact(
    ledger: list[dict[str, Any]],
    task: dict[str, Any],
    *,
    accepted: bool,
    arrived: bool,
    reported_at: str | None = None,
    driver: str | None = None,
    source: str = "原联现场登记",
    request_id: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """按原联登记司机实际接单/到场事实，撤回前发生的事实同样可回查。"""
    now = now or utc_now()
    link = task_link(task)
    withdrawal = find_withdrawal(ledger, task_id=int(task["id"]), link=link)
    credential = withdrawal.get("credential") if withdrawal else None
    prior = find_fact(ledger, link=link, task_id=int(task["id"]))
    if prior is not None:
        changed = prior.get("accepted") != accepted or prior.get("arrived") != arrived
        if not changed and (not reported_at or reported_at == prior.get("reported_at")):
            if credential:
                prior["withdrawal_credential"] = credential
            return prior
        prior.update(
            {
                "accepted": accepted,
                "arrived": arrived,
                "reported_at": reported_at or prior.get("reported_at") or now,
                "recorded_at": now,
                "driver": driver or prior.get("driver") or task_driver(task),
                "source": source,
                "request_id": request_id or prior.get("request_id"),
                "withdrawal_credential": credential or prior.get("withdrawal_credential"),
            }
        )
        if arrived:
            prior["departure_at"] = prior.get("departure_at") or prior["reported_at"]
        return prior

    fact = {
        "id": next_record_id(ledger),
        "kind": KIND_FACT,
        "task_id": task.get("id"),
        "link": link,
        "machine": task_machine(task),
        "slot": task_slot(task),
        "accepted": bool(accepted),
        "arrived": bool(arrived),
        "reported_at": reported_at or now,
        "recorded_at": now,
        "driver": driver or task_driver(task),
        "source": source,
        "withdrawal_credential": credential,
        "request_id": request_id,
    }
    if arrived:
        fact["departure_at"] = fact["reported_at"]
    ledger.append(fact)
    return fact


def _fact_summary(fact: dict[str, Any] | None) -> dict[str, Any] | None:
    if not fact:
        return None
    return {
        "accepted": bool(fact.get("accepted")),
        "arrived": bool(fact.get("arrived")),
        "reported_at": fact.get("reported_at"),
        "departure_at": fact.get("departure_at"),
        "link": fact.get("link"),
        "source": fact.get("source"),
    }


def _open_pending(
    row: dict[str, Any],
    withdrawal: dict[str, Any],
    now: str,
) -> None:
    row["state"] = STATE_PENDING
    row["settled_at"] = None
    row["handover_at"] = None
    row["conflict_with"] = []
    row["awaiting"] = {
        "link": withdrawal.get("link"),
        "task_id": withdrawal.get("task_id"),
        "driver": withdrawal.get("driver"),
        "credential": withdrawal.get("credential"),
        "response": "实际到场或接单应答",
    }
    row["message"] = (
        f"占用待核：等待原联 {withdrawal.get('link')} 的司机"
        f"（{withdrawal.get('driver')}）实际到场或接单应答"
    )


def _settle(
    row: dict[str, Any],
    *,
    fact: dict[str, Any] | None,
    now: str,
) -> None:
    row["state"] = STATE_VALID
    row["settled_at"] = now
    row["handover_at"] = now
    row["awaiting"] = None
    row["conflict_with"] = []
    row["driver_fact"] = _fact_summary(fact)
    row["message"] = f"派工已生效，本机可于 {now} 交给新任务"


def _mark_conflict(row: dict[str, Any], conflicts: Iterable[dict[str, Any]], now: str) -> None:
    row["state"] = STATE_CONFLICT
    row["conflict_at"] = now
    row["handover_at"] = None
    row["conflict_with"] = [
        {"dispatch_id": item.get("id"), "task_id": item.get("task_id"), "link": item.get("link")}
        for item in conflicts
    ]
    row["message"] = "同一时段同台机器已有有效派工，不能给新旧两单同时登记有效派工"


def settle_pending_for_credential(
    ledger: list[dict[str, Any]],
    credential: str,
    fact: dict[str, Any],
    *,
    now: str | None = None,
) -> list[dict[str, Any]]:
    """司机现场事实落账后，推动凭该凭据办理的待核占用。"""
    now = now or utc_now()
    touched = []
    for row in ledger:
        if row.get("kind") != KIND_DISPATCH:
            continue
        if row.get("credential") != credential:
            continue
        if row.get("state") != STATE_PENDING:
            continue
        fact_for_link = find_fact(ledger, link=row.get("driver_fact_link"), task_id=row.get("driver_task_id"))
        fact_for_link = fact_for_link or fact
        conflicts = conflicting_dispatches(
            ledger,
            machine=str(row.get("machine") or ""),
            slot=str(row.get("slot") or ""),
            exclude_id=row.get("id"),
        )
        if conflicts:
            _mark_conflict(row, conflicts, now)
        else:
            _settle(row, fact=fact_for_link, now=now)
        touched.append(row)
    return touched


def process_dispatch(
    ledger: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    withdrawal: dict[str, Any],
    *,
    task: dict[str, Any] | None = None,
    request_id: str | None = None,
    now: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """凭撤派核验凭据为下一张作业单办理派工占用。

    返回 (派工记录, 提示)；没有可派作业单时返回 (None, 原因)。
    """
    now = now or utc_now()
    machine = str(withdrawal.get("machine") or "")
    slot = str(withdrawal.get("slot") or "")

    if task is not None:
        # 显式指定的目标先做终态校验：已撤回的原单不能被重新登记有效派工。
        if str(task.get("status")) == FINAL_TASK_STATUS:
            return None, "目标作业单已撤回，不能办理有效派工"
        if task.get("id") == withdrawal.get("task_id"):
            return None, "已撤回的原作业单不能重新登记有效派工"

    existing_for_credential = next(
        (
            row
            for row in reversed(ledger)
            if row.get("kind") == KIND_DISPATCH
            and row.get("credential") == withdrawal.get("credential")
        ),
        None,
    )
    if existing_for_credential is not None and existing_for_credential.get("state") in (
        STATE_VALID,
        STATE_PENDING,
    ):
        if task is not None and task.get("id") != existing_for_credential.get("task_id"):
            return None, (
                f"该撤派核验凭据已为 {existing_for_credential.get('link')} 办理派工，"
                "同一时段同台机器不能再登记第二笔有效派工"
            )
        # 恢复联网后重放已经成功的办理：同一凭据始终指向同一笔派工占用。
        fact = find_fact(
            ledger,
            link=withdrawal.get("link"),
            task_id=withdrawal.get("task_id"),
        )
        if existing_for_credential.get("state") == STATE_PENDING and fact is not None:
            conflicts = conflicting_dispatches(
                ledger,
                machine=str(existing_for_credential.get("machine") or ""),
                slot=str(existing_for_credential.get("slot") or ""),
                exclude_id=existing_for_credential.get("id"),
            )
            if conflicts:
                _mark_conflict(existing_for_credential, conflicts, now)
            else:
                _settle(existing_for_credential, fact=fact, now=now)
        return _dispatch_record_view(existing_for_credential), (
            existing_for_credential.get("message") or "派工占用已存在"
        )

    if task is None:
        task = pick_next_task(tasks, withdrawal, ledger)
    if task is None:
        return None, "没有可派的下一张作业单"

    target_machine = task_machine(task) or machine
    target_slot = task_slot(task) or slot

    existing = next(
        (
            row
            for row in reversed(ledger)
            if row.get("kind") == KIND_DISPATCH
            and row.get("credential") == withdrawal.get("credential")
            and row.get("task_id") == task.get("id")
        ),
        None,
    )
    if existing is not None:
        # 同一凭据对同一新单只保留一笔占用；若事实已到或冲突已解除，补做结算。
        fact = find_fact(
            ledger,
            link=withdrawal.get("link"),
            task_id=withdrawal.get("task_id"),
        )
        if existing.get("state") == STATE_CONFLICT:
            conflicts = conflicting_dispatches(
                ledger, machine=str(existing.get("machine") or ""),
                slot=str(existing.get("slot") or ""), exclude_id=existing.get("id"),
            )
            if not conflicts:
                if fact is not None:
                    _settle(existing, fact=fact, now=now)
                else:
                    _open_pending(existing, withdrawal, now)
        elif existing.get("state") == STATE_PENDING and fact is not None:
            conflicts = conflicting_dispatches(
                ledger, machine=str(existing.get("machine") or ""),
                slot=str(existing.get("slot") or ""), exclude_id=existing.get("id"),
            )
            if conflicts:
                _mark_conflict(existing, conflicts, now)
            else:
                _settle(existing, fact=fact, now=now)
        return _dispatch_record_view(existing), (
            existing.get("message") or "派工占用已存在"
        )

    fact = find_fact(
        ledger,
        link=withdrawal.get("link"),
        task_id=withdrawal.get("task_id"),
    )
    conflicts = conflicting_dispatches(ledger, machine=target_machine, slot=target_slot)

    record = {
        "id": next_record_id(ledger),
        "kind": KIND_DISPATCH,
        "task_id": task.get("id"),
        "link": task_link(task),
        "credential": withdrawal.get("credential"),
        "withdrawal_task_id": withdrawal.get("task_id"),
        "withdrawal_link": withdrawal.get("link"),
        "withdrawal": {
            "credential": withdrawal.get("credential"),
            "task_id": withdrawal.get("task_id"),
            "link": withdrawal.get("link"),
            "withdrawn_at": withdrawal.get("withdrawn_at"),
            "prior_status": withdrawal.get("prior_status"),
            "driver": withdrawal.get("driver"),
        },
        "machine": target_machine,
        "slot": target_slot,
        "state": STATE_PENDING,
        "created_at": now,
        "settled_at": None,
        "handover_at": None,
        "awaiting": None,
        "conflict_with": [],
        "driver_fact_link": withdrawal.get("link"),
        "driver_task_id": withdrawal.get("task_id"),
        "request_id": request_id,
        "task_snapshot": task_snapshot(task),
        "message": "",
    }

    if conflicts:
        _mark_conflict(record, conflicts, now)
    elif fact is not None:
        _settle(record, fact=fact, now=now)
    else:
        _open_pending(record, withdrawal, now)

    ledger.append(record)
    return _dispatch_record_view(record), record["message"]


def pick_next_task(
    tasks: list[dict[str, Any]],
    withdrawal: dict[str, Any],
    ledger: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """选出同一台机器、同一时段、排在原单之后仍可派的新作业单。"""
    original_id = int(withdrawal.get("task_id") or 0)
    machine = str(withdrawal.get("machine") or "")
    slot = str(withdrawal.get("slot") or "")
    ledger = ledger or []
    occupied = {
        row.get("task_id")
        for row in ledger
        if row.get("kind") == KIND_DISPATCH and row.get("state") in (STATE_VALID, STATE_PENDING)
    }
    candidates = [
        task
        for task in tasks
        if int(task.get("id", 0)) != original_id
        and str(task.get("status")) == "已确认"
        and int(task.get("id", 0)) not in occupied
        and (not machine or task_machine(task) in ("", machine))
        and (not slot or task_slot(task) in ("", slot) or task_slot(task) >= slot)
    ]
    # 同机同时段优先，其次按作业日期和 id 顺延。
    candidates.sort(
        key=lambda task: (
            0 if task_machine(task) == machine and same_slot(task_slot(task), slot) else 1,
            str(task_slot(task) or ""),
            int(task.get("id", 0)),
        )
    )
    return candidates[0] if candidates else None


# ---------------------------------------------------------------------------
# 读模型
# ---------------------------------------------------------------------------

def withdrawal_view(
    ledger: list[dict[str, Any]],
    withdrawal: dict[str, Any],
    tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    link = withdrawal.get("link")
    task_id = withdrawal.get("task_id")
    fact = find_fact(ledger, link=link, task_id=task_id)
    dispatches = dispatches_for(ledger, credential=withdrawal.get("credential"))
    next_task = pick_next_task(tasks, withdrawal, ledger)
    return {
        "credential": withdrawal.get("credential"),
        "task_id": task_id,
        "link": link,
        "machine": withdrawal.get("machine"),
        "slot": withdrawal.get("slot"),
        "prior_status": withdrawal.get("prior_status"),
        "withdrawn_at": withdrawal.get("withdrawn_at"),
        "driver": withdrawal.get("driver"),
        "driver_fact": _fact_summary(fact) or withdrawal.get("driver_fact"),
        "closed_dispatch_ids": withdrawal.get("closed_dispatch_ids") or [],
        "dispatches": [_dispatch_view(row) for row in dispatches],
        "next_task": task_snapshot(next_task) if next_task else None,
        "available_actions": [
            "按原联回查司机接单/到场事实",
            "凭本凭据在农机调度办理下一张作业单派工",
        ],
    }


def task_withdrawal_view(
    ledger: list[dict[str, Any]], task: dict[str, Any], tasks: list[dict[str, Any]]
) -> dict[str, Any]:
    withdrawal = find_withdrawal(ledger, task_id=int(task["id"]))
    if withdrawal is None:
        return {
            "ok": False,
            "task_id": task.get("id"),
            "status": task.get("status"),
            "message": "作业单尚未撤回，没有撤派核验凭据",
            "can_withdraw": task.get("status") != FINAL_TASK_STATUS,
        }
    return {
        "ok": True,
        "task_id": task.get("id"),
        "status": task.get("status"),
        "original": task_snapshot(task),
        "withdrawal": withdrawal_view(ledger, withdrawal, tasks),
        "message": "已撤回，作业单只保留撤派核验凭据，不能再发送通知改回已确认",
    }


def _dispatch_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "dispatch_id": row.get("id"),
        "task_id": row.get("task_id"),
        "link": row.get("link"),
        "machine": row.get("machine"),
        "slot": row.get("slot"),
        "state": row.get("state"),
        "credential": row.get("credential"),
        "withdrawal": row.get("withdrawal"),
        "created_at": row.get("created_at"),
        "settled_at": row.get("settled_at"),
        "handover_at": row.get("handover_at"),
        "awaiting": row.get("awaiting"),
        "conflict_with": row.get("conflict_with") or [],
        "driver_fact": row.get("driver_fact"),
        "message": row.get("message"),
        "available_actions": _dispatch_actions(row),
    }


def _dispatch_record_view(row: dict[str, Any]) -> dict[str, Any]:
    """办理接口返回：保留账本字段，并补上对外统一的 dispatch_id。"""
    return {**row, "dispatch_id": row.get("id")}


def _dispatch_actions(row: dict[str, Any]) -> list[str]:
    state = row.get("state")
    if state == STATE_PENDING:
        return ["等待原联现场应答", "登记原联到场或接单后重新办理", "取消占用"]
    if state == STATE_VALID:
        return ["交机给新任务"]
    if state == STATE_CONFLICT:
        return ["撤回冲突派工", "改派其他机器"]
    if state == STATE_WITHDRAWN:
        return ["回查原联事实"]
    return []


def machine_state(
    ledger: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    machine: str,
) -> dict[str, Any]:
    """汇总某台机器的占用、待核应答和可交机时点。"""
    withdrawals = [
        row
        for row in ledger
        if row.get("kind") == KIND_WITHDRAWAL
        and row.get("status") == "有效"
        and row.get("machine") == machine
    ]
    dispatches = dispatches_for(ledger, machine=machine)
    facts = [
        row
        for row in ledger
        if row.get("kind") == KIND_FACT and row.get("machine") == machine
    ]
    task_by_id = {int(task.get("id", 0)): task for task in tasks}

    dispatchable = []
    blocked = []
    for task in tasks:
        if task_machine(task) != machine:
            continue
        valid_conflict = conflicting_dispatches(
            ledger, machine=machine, slot=task_slot(task)
        )
        withdrawal = find_withdrawal(ledger, task_id=int(task.get("id", 0)))
        if str(task.get("status")) == FINAL_TASK_STATUS or withdrawal is not None:
            blocked.append(
                {
                    **task_snapshot(task),
                    "dispatchable": False,
                    "reason": "原单已撤回，凭撤派核验凭据办理后续核验",
                    "credential": withdrawal.get("credential") if withdrawal else None,
                }
            )
        elif valid_conflict:
            blocked.append(
                {
                    **task_snapshot(task),
                    "dispatchable": False,
                    "reason": "同一时段同台机器已有有效派工",
                }
            )
        elif str(task.get("status")) != "已确认":
            blocked.append(
                {
                    **task_snapshot(task),
                    "dispatchable": False,
                    "reason": f"作业单状态为{task.get('status')}，尚未成为有效通知",
                }
            )
        else:
            dispatchable.append(
                {
                    **task_snapshot(task),
                    "dispatchable": True,
                    "reason": "仍是真正可派的单",
                }
            )

    pending = [
        _dispatch_view(row)
        for row in dispatches
        if row.get("state") == STATE_PENDING
    ]
    conflicts = [
        _dispatch_view(row)
        for row in dispatches
        if row.get("state") == STATE_CONFLICT
    ]
    valid = [
        _dispatch_view(row)
        for row in dispatches
        if row.get("state") == STATE_VALID
    ]
    closed = [
        _dispatch_view(row)
        for row in dispatches
        if row.get("state") == STATE_WITHDRAWN
    ]
    departures = [
        {
            "link": row.get("link"),
            "task_id": row.get("task_id"),
            "departure_at": row.get("departure_at"),
            "reported_at": row.get("reported_at"),
            "accepted": bool(row.get("accepted")),
            "arrived": bool(row.get("arrived")),
        }
        for row in facts
        if row.get("arrived")
    ]
    valid_notifications = [
        {
            "task_id": task.get("id"),
            "link": task_link(task),
            "status": task.get("status"),
            "sent_at": task.get("sent_at") or task.get("送达时刻"),
            "slot": task_slot(task),
        }
        for task in tasks
        if task_machine(task) == machine
        and str(task.get("status")) == "已确认"
    ]
    handover_candidates = [row.get("handover_at") for row in valid if row.get("handover_at")]
    blocked_by_verification = bool(pending) or bool(conflicts)
    available_at = (
        max(handover_candidates)
        if handover_candidates and not blocked_by_verification
        else None
    )

    actions = []
    for row in pending:
        awaiting = row.get("awaiting") or {}
        actions.append(
            f"待核占用 {row.get('link') or row.get('task_id')}：等待原联 "
            f"{awaiting.get('link')} 实际到场或接单应答"
        )
    for row in conflicts:
        actions.append(f"冲突派工 {row.get('link') or row.get('task_id')}：需撤回或改派其他机器")
    if valid:
        actions.append(f"可在 {available_at or valid[-1].get('handover_at')} 交机给新任务")
    if departures:
        actions.append("原联已发生的出车可按原联回查")
    if valid_notifications:
        actions.append("有效新通知可单独说明")

    return {
        "ok": True,
        "machine": machine,
        "dispatchable": dispatchable,
        "blocked": blocked,
        "pending_occupancies": pending,
        "conflict_occupancies": conflicts,
        "has_pending_verification": bool(pending) or bool(conflicts),
        "valid_dispatches": valid,
        "closed_dispatches": closed,
        "old_departures": departures,
        "valid_notifications": valid_notifications,
        "withdrawals": [
            {
                "credential": row.get("credential"),
                "task_id": row.get("task_id"),
                "link": row.get("link"),
                "withdrawn_at": row.get("withdrawn_at"),
                "driver": row.get("driver"),
            }
            for row in withdrawals
        ],
        "waiting_for": [
            {
                "occupancy": row.get("link") or row.get("task_id"),
                "awaiting_link": (row.get("awaiting") or {}).get("link"),
                "awaiting_task_id": (row.get("awaiting") or {}).get("task_id"),
                "response": (row.get("awaiting") or {}).get("response"),
            }
            for row in pending
        ],
        "can_handover": bool(valid) and not pending and not conflicts,
        "handover_at": available_at,
        "machine_available_at": available_at,
        "available_actions": actions,
        "task_index": sorted(task_by_id),
    }


def link_fact_view(ledger: list[dict[str, Any]], link: str) -> dict[str, Any] | None:
    facts = [
        row
        for row in ledger
        if row.get("kind") == KIND_FACT and row.get("link") == link
    ]
    withdrawal = find_withdrawal(ledger, link=link)
    if not facts and withdrawal is None:
        return None
    task_id = withdrawal.get("task_id") if withdrawal else (facts[-1].get("task_id") if facts else None)
    latest = facts[-1] if facts else None
    return {
        "ok": True,
        "link": link,
        "task_id": task_id,
        "facts": [
            {
                "accepted": bool(row.get("accepted")),
                "arrived": bool(row.get("arrived")),
                "reported_at": row.get("reported_at"),
                "recorded_at": row.get("recorded_at"),
                "departure_at": row.get("departure_at"),
                "driver": row.get("driver"),
                "source": row.get("source"),
            }
            for row in facts
        ],
        "driver_fact": _fact_summary(latest),
        "withdrawal": (
            {
                "credential": withdrawal.get("credential"),
                "task_id": withdrawal.get("task_id"),
                "withdrawn_at": withdrawal.get("withdrawn_at"),
            }
            if withdrawal
            else None
        ),
    }
