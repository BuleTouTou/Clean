"""Authenticated API for unit analysis and review; schema generates the UI client."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from . import core, mapping_jobs, unit_service


class UnitSummary(BaseModel):
    auto: int
    manual: int
    unverified: int
    totalRows: int
    totalGroups: int
    dictionaryVersion: dict[str, Any]
    ruleVersion: str


class UnitJobStatus(BaseModel):
    state: Literal["idle", "queued", "processing", "complete", "failed"]
    stage: str = "单元分析完成"
    completed: int = 0
    total: int = 0
    error: str | None = None
    summary: UnitSummary | None = None


class UnitReviewItem(BaseModel):
    key: str
    rawCommunity: str
    rawBuilding: str
    building: str
    estate: str
    phase: str
    estateId: str
    rawUnit: str
    normalized: str
    suggested: str
    final: str
    formatStatus: str
    coverage: Literal["covered", "uncovered"]
    status: Literal["auto", "manual", "pending", "unmatched"]
    rule: str
    basis: str
    candidates: list[str]
    dictionaryUnits: list[str]
    sourceUnits: list[str]
    sourceUnitCount: int
    unknownCount: int
    rowCount: int
    buildingIssues: list[str]
    issues: list[str]
    confirmed: bool
    mode: str
    evidence: str
    actor: str = ""
    confirmedAt: str = ""


class UnitReviewDetail(UnitReviewItem):
    rows: list[int]
    sourceRows: list[int]


class UnitReviewPage(BaseModel):
    items: list[UnitReviewItem]
    total: int
    page: int
    pageSize: int
    revision: int
    summary: UnitSummary


class UnitConfirmation(BaseModel):
    mode: Literal["dictionary", "manual", "unmatched"]
    value: str = Field(default="", max_length=100)
    evidence: str = Field(default="", max_length=500)


class UnitConfirmationRequest(BaseModel):
    revision: int = Field(ge=0)
    changes: dict[str, UnitConfirmation]


class UnitConfirmationResult(BaseModel):
    revision: int
    summary: UnitSummary


class UnitDictionaryRefresh(BaseModel):
    changed: bool


def router(ready_user):
    routes = APIRouter(prefix="/api/tasks/{task_id}")

    def task_for(task_id, user):
        task = core.get_task(task_id)
        if task.get("user_id") != user.id:
            raise HTTPException(status_code=404, detail="清洗任务不存在")
        return task

    def fail(exc):
        if isinstance(exc, HTTPException):
            raise exc
        raise HTTPException(status_code=getattr(exc, "status_code", 400), detail=str(exc)) from exc

    @routes.post("/unit-analysis", response_model=UnitJobStatus, operation_id="analyzeUnits")
    def start(task_id: str, response: Response, user=Depends(ready_user)):
        try:
            result = unit_service.start(task_for(task_id, user))
            if result["state"] in {"queued", "processing"}:
                response.status_code = 202
            return result
        except Exception as exc:
            fail(exc)

    @routes.post("/unit-dictionary-refresh", response_model=UnitDictionaryRefresh, operation_id="refreshUnitDictionary")
    def refresh(task_id: str, user=Depends(ready_user)):
        try:
            return unit_service.refresh_dictionary(task_for(task_id, user))
        except Exception as exc:
            fail(exc)

    @routes.get("/unit-analysis", response_model=UnitJobStatus, operation_id="getUnitAnalysisStatus")
    def status(task_id: str, user=Depends(ready_user)):
        try:
            return unit_service.status(task_for(task_id, user))
        except Exception as exc:
            fail(exc)

    @routes.get("/unit-review", response_model=UnitReviewPage, operation_id="getUnitReview")
    def page(task_id: str, q: str = Query(default="", max_length=100), state: Literal["pending", "auto", "manual", "all"] = "pending",
             page: int = Query(default=1, ge=1), pageSize: int = Query(default=20, ge=1, le=50), user=Depends(ready_user)):
        try:
            task = task_for(task_id, user)
            with mapping_jobs.result_operation(task):
                return unit_service.page(task, q, state, page, pageSize)
        except Exception as exc:
            fail(exc)

    @routes.get("/unit-review/{key}", response_model=UnitReviewDetail, operation_id="getUnitReviewDetail")
    def detail(task_id: str, key: str, user=Depends(ready_user)):
        try:
            task = task_for(task_id, user)
            with mapping_jobs.result_operation(task):
                result = unit_service.detail(task, key)
                return {**result, "rowCount": len(result["rows"])}
        except Exception as exc:
            fail(exc)

    @routes.put("/unit-review", response_model=UnitConfirmationResult, operation_id="confirmUnits")
    def confirm(task_id: str, body: UnitConfirmationRequest, user=Depends(ready_user)):
        try:
            task = task_for(task_id, user)
            with mapping_jobs.result_operation(task):
                from .review_memory import atomic
                atomic(task,lambda trial: unit_service.confirm(trial, {k: v.model_dump() for k, v in body.changes.items()},
                                     f"{user.username} {user.name}", body.revision))
                return {"revision": task.get("unit_review_revision", 0), "summary": unit_service.summary(task)}
        except Exception as exc:
            fail(exc)

    return routes
