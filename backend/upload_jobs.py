"""A bounded, single-worker queue for transient upload inspection."""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import core
from .storage import get_storage

logger = logging.getLogger(__name__)
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="upload-inspection")
slots = threading.BoundedSemaphore(4)
ERROR_MESSAGE = "文件识别或存储失败，请确认 Excel 可正常打开后重新选择文件；若仍失败请联系管理员"


def inspect_and_store(task: dict, source: Path) -> dict:
    task["upload_status"] = {"state": "processing", "stage": "正在识别工作表"}
    def progress(stage: str) -> None:
        task["upload_status"] = {"state": "processing", "stage": stage}

    path, sheets = core.inspect_upload(source, progress)
    task["upload_status"] = {"state": "processing", "stage": "文件已接收，正在保存并校验原始文件"}
    storage = get_storage()
    artifact = None
    if storage is not None:
        artifact = storage.upload_file(source, f"{core.task_object_prefix(task)}/source/{source.name}")
    task.update({"path": path, "source_path": source, "original_name": source.name,
                 "sheets": sheets, "source_artifact": artifact})
    result = {"sheets": sheets, "received": {"name": source.name, "size": source.stat().st_size,
                                             "sizeMB": round(source.stat().st_size / 1024 / 1024, 1)}}
    task["upload_status"] = {"state": "complete", "stage": "文件识别完成", "result": result}
    return result


def submit(task: dict, source: Path) -> None:
    task["upload_status"] = {"state": "queued", "stage": "等待文件识别"}

    def run():
        try:
            inspect_and_store(task, source)
        except Exception as exc:
            # Never forward SDK exceptions: they may include signed URLs or keys.
            logger.warning("Upload inspection failed for task %s (%s)", task["id"], type(exc).__name__)
            task["upload_status"] = {"state": "failed", "stage": "文件识别失败",
                                     "error": ERROR_MESSAGE}
        finally:
            slots.release()

    try:
        executor.submit(run)
    except Exception:
        task["upload_status"] = {"state": "failed", "stage": "任务提交失败", "error": "请稍后重新选择文件"}
        raise RuntimeError("文件识别任务提交失败，请稍后重新选择文件") from None
