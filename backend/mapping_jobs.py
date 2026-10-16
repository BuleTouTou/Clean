"""Bounded, deduplicated estate-review jobs for the transient cleaning workflow."""
from __future__ import annotations

import copy
import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from . import core

logger = logging.getLogger(__name__)
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="estate-mapping")
slots = threading.BoundedSemaphore(4)
lock = threading.RLock()
ERROR_MESSAGE = "楼盘检查失败，请重新点击确认映射；若仍失败请联系管理员"
PENDING = {"queued", "processing"}
UPLOAD_PENDING = {"receiving", "queued", "processing"}
RESULT_KEYS = ("estate_auto", "estate_reviews", "estate_review_groups", "mapping_errors")
DOWNSTREAM_KEYS = (*RESULT_KEYS, "building_reviews", "unit_analysis", "unit_confirmations", "unit_job", "unit_exports", "last_export", "role_state", "role_analysis", "role_receipts", "role_source", "role_sources", "role_export", "role_prepared", "manual_review_complete")


class MappingJobError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class Job:
    mapping: dict[str, Any]
    future: Future = field(default_factory=Future)
    state: str = "queued"
    stage: str = "等待楼盘检查"
    completed: int = 0
    total: int = 0
    error: str | None = None


def _assert_input_available(task: dict) -> None:
    if task.get("_unit_running"):
        raise MappingJobError("单元正在分析，请等待完成后再操作", 409)
    if task.get("_mapping_input_change"):
        raise MappingJobError("当前批次正在读取或更新，请等待完成后重试", 409)
    if task.get("upload_status", {}).get("state") in UPLOAD_PENDING:
        raise MappingJobError("文件正在接收或读取，请等待完成后再检查楼盘", 409)


def assert_idle(task: dict) -> None:
    """Call under lock before accessing or changing mapping-dependent data."""
    job = task.get("_mapping_job")
    if job is not None and job.state in PENDING:
        raise MappingJobError("楼盘正在检查，请等待完成后再操作", 409)


def invalidate(task: dict) -> None:
    """Discard stale mapping results while holding an input-change reservation."""
    with lock:
        assert_idle(task)
        for key in ("mapping", "_mapping_job", *DOWNSTREAM_KEYS):
            task.pop(key, None)


@contextmanager
def input_change(task: dict):
    # The reservation spans slow sheet reads without holding the global lock.
    # Uploads replace it with upload_status=receiving before awaiting the body.
    with lock:
        assert_idle(task)
        _assert_input_available(task)
        task["_mapping_input_change"] = True
    try:
        yield
    finally:
        with lock:
            task.pop("_mapping_input_change", None)


@contextmanager
def result_operation(task: dict):
    """Reserve one task for a complete review/export without blocking others.

    Reusing the input reservation prevents a new mapping or source replacement
    from starting between the guard and the final write. No cache is cleared.
    """
    with input_change(task):
        job = task.get("_mapping_job")
        if job is not None and job.state != "complete":
            raise MappingJobError("楼盘检查尚未成功，请先重新确认映射", 409)
        if job is not None and task.get("mapping_errors"):
            raise MappingJobError("请先完成有效字段映射，再继续楼盘审核或导出", 409)
        yield


def _result(task: dict) -> dict:
    return {"reviews": task.get("estate_review_groups", []),
            "errors": task.get("mapping_errors", []),
            "autoCount": len(task.get("estate_auto", {}))}


def status(task: dict) -> dict:
    with lock:
        job = task.get("_mapping_job")
        if job is None:
            return {"taskId": task["id"], "state": "idle", "stage": "请确认字段映射", "completed": 0, "total": 0}
        payload = {"taskId": task["id"], "state": job.state, "stage": job.stage, "mapping": copy.deepcopy(job.mapping),
                   "completed": job.completed, "total": job.total}
        if job.state == "complete":
            # Read the current groups so later manual dictionary additions survive.
            payload["result"] = _result(task)
        elif job.error:
            payload["error"] = job.error
        return payload


def submit(task: dict, mapping: dict) -> Future:
    """Return the same Future for concurrent submissions of the same mapping."""
    with lock:
        _assert_input_available(task)
        job = task.get("_mapping_job")
        if job is not None and job.state in PENDING:
            if job.mapping == mapping:
                return job.future
            raise MappingJobError("当前楼盘检查尚未完成，请等待完成后再修改字段映射", 409)
        if "rows" not in task:
            raise MappingJobError("请先选择并读取工作表后再确认映射")
        if task.get("mapping") == mapping and "estate_review_groups" in task:
            # Keep confirmed downstream reviews when revisiting an unchanged step.
            done = Future()
            done.set_result(_result(task))
            if job is None:
                task["_mapping_job"] = Job(copy.deepcopy(mapping), done, "complete", "楼盘检查完成", 1, 1)
            return done
        if not slots.acquire(blocking=False):
            raise MappingJobError("楼盘检查队列已满，请稍后重试", 429)
        try:
            job = Job(mapping=copy.deepcopy(mapping))
            # Loaded rows are read-only. Input changes are rejected until this job
            # finishes; only result fields are mutated by core on the snapshot.
            snapshot = {key: value for key, value in task.items() if key != "_mapping_job" and key not in DOWNSTREAM_KEYS}
            snapshot["mapping"] = copy.deepcopy(mapping)
            for key in DOWNSTREAM_KEYS:
                task.pop(key, None)
            task.update(mapping=copy.deepcopy(mapping), _mapping_job=job)

            def progress(stage: str, completed: int = 0, total: int = 0) -> None:
                with lock:
                    job.state = "processing"
                    job.stage = stage
                    job.total = max(0, int(total))
                    job.completed = max(0, min(int(completed), job.total))

            def run() -> None:
                try:
                    progress("正在准备楼盘字典")
                    reviews, errors = core.estate_review(snapshot, progress=progress)
                    snapshot["estate_review_groups"] = reviews
                    snapshot["mapping_errors"] = errors
                    with lock:
                        task.update({key: snapshot.get(key, [] if key != "estate_auto" else {}) for key in RESULT_KEYS})
                        for key in ("dictionary_version", "_dictionary_snapshot", "memory_usage", "memory_conflicts", "_memory_branch_cache"):
                            if key in snapshot:
                                task[key] = snapshot[key]
                        job.state, job.stage = "complete", "楼盘检查完成"
                        job.completed = job.total
                        result = _result(task)
                    job.future.set_result(result)
                except BaseException as exc:
                    # Exception messages/tracebacks may contain source data.
                    logger.warning("Estate review failed for task %s (%s)", task["id"], type(exc).__name__)
                    with lock:
                        job.state, job.stage, job.error = "failed", "楼盘检查失败", ERROR_MESSAGE
                    job.future.set_exception(MappingJobError(ERROR_MESSAGE))
                finally:
                    slots.release()

            executor.submit(run)
        except BaseException as exc:
            slots.release()
            logger.warning("Estate review submission failed for task %s (%s)", task["id"], type(exc).__name__)
            if job is not None:
                job.state, job.stage, job.error = "failed", "楼盘检查提交失败", ERROR_MESSAGE
                if not job.future.done():
                    job.future.set_exception(MappingJobError(ERROR_MESSAGE))
            raise MappingJobError(ERROR_MESSAGE) from None
        return job.future
