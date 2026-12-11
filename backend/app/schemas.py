"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class DriverFactPayload(BaseModel):
    """司机按原联登记现场事实：实际接单或到场。"""

    accepted: bool = False
    arrived: bool = False
    reported_at: str | None = None
    driver: str | None = None
    request_id: str | None = None


class DispatchPayload(BaseModel):
    """凭撤派核验凭据办理下一张作业单的派工占用。"""

    task_id: int | None = None
    request_id: str | None = None
