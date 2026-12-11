"""跨模块业务链路 API：串联多个农事领域服务。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.schemas import DispatchPayload, DriverFactPayload
from app.services import SERVICES

router = APIRouter(prefix="/api/business", tags=["跨模块业务"])


@router.get("/field-soil/{field_id}")
def field_to_soil(field_id: int):
    """地块登记 → 土壤检测匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_soil_data(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/field-water/{field_id}")
def field_water_sources(field_id: int):
    """地块 → 灌溉水源匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_water_sources(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/seed-seaplan/{seed_id}")
def seed_to_seasonplan(seed_id: int):
    """种子选型 → 种植计划关联"""
    svc = SERVICES.get("seed")
    if not svc:
        raise HTTPException(500, "seed 服务未就绪")
    result = svc.relate_seasonplan(seed_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "关联失败"))
    return result


@router.get("/fertilize-quality/{fertilize_id}")
def fertilize_to_quality(fertilize_id: int):
    """施肥执行 → 质检建议"""
    svc = SERVICES.get("fertilize")
    if not svc:
        raise HTTPException(500, "fertilize 服务未就绪")
    result = svc.suggest_quality_check(fertilize_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/pesticide-quality/{pesticide_id}")
def pesticide_to_quality(pesticide_id: int):
    """农药喷洒 → 药残检测建议"""
    svc = SERVICES.get("pesticide")
    if not svc:
        raise HTTPException(500, "pesticide 服务未就绪")
    result = svc.suggest_residue_check(pesticide_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/harvest-storage/{harvest_id}")
def harvest_to_storage(harvest_id: int):
    """收割完成 → 仓储入库建议"""
    svc = SERVICES.get("harvest")
    if not svc:
        raise HTTPException(500, "harvest 服务未就绪")
    result = svc.to_storage_entry(harvest_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/drying-quality/{batch_id}")
def drying_to_quality(batch_id: int):
    """烘干完成 → 水分质检建议"""
    svc = SERVICES.get("drying")
    if not svc:
        raise HTTPException(500, "drying 服务未就绪")
    result = svc.suggest_moisture_check(batch_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/task-machine/{task_id}")
def task_to_machine(task_id: int):
    """任务调度 → 农机调配：匹配农机，并分清真正仍可派的单。"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    result = svc.match_machine(task_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/task-withdrawal/{task_id}")
def task_withdrawal(task_id: int):
    """作业通知工作台：查看已撤回原单的撤派核验凭据与后续可办事项。"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    result = svc.withdrawal_info(task_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "撤派信息读取失败"))
    return result


@router.post("/task-driver-fact/{task_id}")
def task_driver_fact(task_id: int, payload: DriverFactPayload):
    """按原联登记司机实际接单/到场事实（撤回前后都回查得到）。"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    fact, message = svc.record_driver_fact(
        task_id,
        accepted=payload.accepted,
        arrived=payload.arrived,
        reported_at=payload.reported_at,
        driver=payload.driver,
        request_id=payload.request_id,
    )
    if fact is None:
        raise HTTPException(400, message)
    return {"ok": True, "message": message, "fact": fact}


@router.get("/machine-credential/{credential}")
def machine_credential(credential: str):
    """农机调度后续核验入口：凭撤派核验凭据关联原通知。"""
    svc = SERVICES.get("machine")
    if not svc:
        raise HTTPException(500, "machine 服务未就绪")
    result = svc.verify_credential(credential)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "核验失败"))
    return result


@router.post("/machine-old-link-fact/{link}")
def machine_old_link_fact(link: str, payload: DriverFactPayload):
    """司机拿旧联在农机工作台实际登记此前已到场的事实。"""
    svc = SERVICES.get("machine")
    if not svc:
        raise HTTPException(500, "machine 服务未就绪")
    fact, message = svc.record_old_link_fact(
        link=link,
        accepted=payload.accepted,
        arrived=payload.arrived,
        reported_at=payload.reported_at,
        driver=payload.driver,
        request_id=payload.request_id,
    )
    if fact is None:
        raise HTTPException(400, message)
    return {"ok": True, "message": message, "fact": fact}


@router.get("/machine-old-link/{link}")
def machine_old_link(link: str):
    """按原联回查司机在撤回前实际接单/到场的事实。"""
    svc = SERVICES.get("machine")
    if not svc:
        raise HTTPException(500, "machine 服务未就绪")
    result = svc.old_link_fact(link)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "原联回查失败"))
    return result


@router.post("/machine-dispatch/{credential}")
def machine_dispatch(credential: str, payload: DispatchPayload):
    """凭撤派核验凭据实际办理下一张作业单的派工占用。"""
    svc = SERVICES.get("machine")
    if not svc:
        raise HTTPException(500, "machine 服务未就绪")
    record, message = svc.dispatch_next(
        credential=credential,
        task_id=payload.task_id,
        request_id=payload.request_id,
    )
    if record is None:
        raise HTTPException(400, message)
    return {"ok": True, "message": message, "dispatch": record}


@router.get("/machine-state/{machine}")
def machine_state(machine: str):
    """本机占用汇总：仍可派的单、待核占用在等哪笔现场应答、何时可交机。"""
    svc = SERVICES.get("machine")
    if not svc:
        raise HTTPException(500, "machine 服务未就绪")
    return svc.machine_state(machine)


@router.get("/change-hold-plan")
def change_hold_plan():
    """变更签收 → 种植计划 action_hold 阻塞检查"""
    svc = SERVICES.get("change")
    if not svc:
        raise HTTPException(500, "change 服务未就绪")
    return svc.check_hold_plan()


@router.get("/progress-dashboard")
def progress_dashboard():
    """进度看板 → 汇总所有模块状态"""
    svc = SERVICES.get("progress")
    if not svc:
        raise HTTPException(500, "progress 服务未就绪")
    return svc.aggregate_all_modules()


@router.get("/handover-freeze")
def handover_freeze():
    """农事交接 → 冻结未完成项"""
    svc = SERVICES.get("handover")
    if not svc:
        raise HTTPException(500, "handover 服务未就绪")
    return svc.freeze_incomplete()