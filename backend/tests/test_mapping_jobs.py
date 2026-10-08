import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import core, mapping_jobs
from backend.app import app
from backend.tests.test_upload_reliability import login_task, post_upload, workbook_bytes


MAPPING = {"楼盘": "小区", "栋号": "栋幢"}


@pytest.fixture(autouse=True)
def isolated_queue(monkeypatch):
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(mapping_jobs, "executor", pool)
    monkeypatch.setattr(mapping_jobs, "slots", threading.BoundedSemaphore(4))
    yield
    pool.shutdown(wait=True)


def prepare_task(client, tmp_path):
    task_id = login_task(client)
    path = tmp_path / f"{task_id}.xlsx"
    path.write_bytes(workbook_bytes())
    core.TASKS[task_id].update(
        rows=[{"_row": 2, "楼盘": "示例小区", "栋号": "1栋"}], headers=["楼盘", "栋号"],
        sheet="Sheet", header_row=1, path=path, original_name="测试.xlsx",
        sheets=[{"name": "Sheet"}], sheet_result={"rows": 1, "headers": ["楼盘", "栋号"]},
    )
    return task_id


def finish_review(task, progress=None):
    if progress:
        progress("检查楼盘", 1, 1)
    task["estate_auto"] = {"auto": {}}
    task["estate_reviews"] = [{"key": "review"}]
    task["estate_review_groups"] = [{"key": "group"}]
    return task["estate_review_groups"], []


def wait_status(client, task_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}/mapping")
        assert response.status_code == 200
        status = response.json()
        if status["state"] in {"complete", "failed"}:
            return status
        time.sleep(0.01)
    pytest.fail("mapping job did not finish")


def blocked_review(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def run(task, progress=None):
        calls.append(task)
        # Mutations made while calculating must stay private until completion.
        task["estate_reviews"] = [{"key": "partial"}]
        progress("检查楼盘", 1, 2)
        entered.set()
        assert release.wait(5)
        return finish_review(task, progress)

    monkeypatch.setattr(core, "estate_review", run)
    return entered, release, calls


def test_duplicate_async_and_sync_requests_share_one_worker_and_publish_atomically(monkeypatch, tmp_path):
    entered, release, calls = blocked_review(monkeypatch)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=8) as requests:
        task_id = prepare_task(client, tmp_path)
        body = {"taskId": task_id, "mapping": MAPPING}
        try:
            assert client.post("/api/mapping?background=true", json=body).status_code == 202
            assert entered.wait(1)
            pending = client.get(f"/api/tasks/{task_id}/mapping").json()
            assert pending["state"] == "processing"
            assert (pending["completed"], pending["total"]) == (1, 2)
            assert "estate_reviews" not in core.TASKS[task_id]
            original_future = core.TASKS[task_id]["_mapping_job"].future
            duplicate_futures = [requests.submit(mapping_jobs.submit, core.TASKS[task_id], MAPPING) for _ in range(6)]
            assert all(future.result() is original_future for future in duplicate_futures)
            duplicate_responses = [requests.submit(client.post, "/api/mapping?background=true", json=body) for _ in range(6)]
            assert all(response.result().status_code == 202 for response in duplicate_responses)
            sync_response = requests.submit(client.post, "/api/mapping", json=body)
            assert client.get("/healthz").status_code == 200
            changed = client.post("/api/mapping?background=true", json={**body, "mapping": {"楼盘": "小区"}})
            assert changed.status_code == 409
            assert client.post("/api/select-sheet", json={"taskId": task_id, "sheet": "Sheet", "headerRow": 1}).status_code == 409
            assert post_upload(client, task_id, b"x").status_code == 409
            assert len(calls) == 1
        finally:
            release.set()
        expected = {"reviews": [{"key": "group"}], "errors": [], "autoCount": 1}
        assert sync_response.result().json() == expected
        assert wait_status(client, task_id)["result"] == expected
        assert core.TASKS[task_id]["estate_reviews"] == [{"key": "review"}]


def test_queue_has_four_total_slots_and_only_one_active_worker(monkeypatch, tmp_path):
    entered, release, calls = blocked_review(monkeypatch)
    with TestClient(app) as client:
        task_ids = [prepare_task(client, tmp_path) for _ in range(5)]
        try:
            for task_id in task_ids[:4]:
                assert client.post("/api/mapping?background=true", json={"taskId": task_id, "mapping": MAPPING}).status_code == 202
            assert entered.wait(1)
            assert len(calls) == 1
            assert client.get(f"/api/tasks/{task_ids[3]}/mapping").json()["state"] == "queued"
            response = client.post("/api/mapping?background=true", json={"taskId": task_ids[4], "mapping": MAPPING})
            assert response.status_code == 429
            assert "mapping" not in core.TASKS[task_ids[4]]
        finally:
            release.set()
        assert all(wait_status(client, task_id)["state"] == "complete" for task_id in task_ids[:4])
        assert client.post("/api/mapping", json={"taskId": task_ids[4], "mapping": MAPPING}).status_code == 200


def test_worker_failure_is_safe_retryable_and_does_not_publish_partial_results(monkeypatch, tmp_path, caplog):
    def broken(task, progress=None):
        task["estate_auto"] = {"private-partial": {}}
        raise RuntimeError("secret=never-expose-source-or-credentials")

    monkeypatch.setattr(core, "estate_review", broken)
    with TestClient(app) as client:
        task_id = prepare_task(client, tmp_path)
        body = {"taskId": task_id, "mapping": MAPPING}
        assert client.post("/api/mapping?background=true", json=body).status_code in {200, 202}
        failed = wait_status(client, task_id)
        assert failed["state"] == "failed"
        assert "estate_auto" not in core.TASKS[task_id]
        assert "never-expose" not in str(failed) + caplog.text
        assert client.post("/api/building-review", json={"taskId": task_id, "selected": {}}).status_code == 409
        assert client.post("/api/export", json={"taskId": task_id}).status_code == 409
        assert core.TASKS[task_id]["path"].is_file()
        response = client.post("/api/mapping", json=body)
        assert response.status_code == 400
        assert response.json() == {"error": mapping_jobs.ERROR_MESSAGE}
        monkeypatch.setattr(core, "estate_review", finish_review)
        assert client.post("/api/mapping", json=body).status_code == 200
        assert wait_status(client, task_id)["state"] == "complete"


def test_executor_rejection_releases_exactly_one_slot(monkeypatch, tmp_path):
    def broken(*args, **kwargs):
        raise RuntimeError("executor rejected")

    monkeypatch.setattr(core, "estate_review", finish_review)
    with TestClient(app) as client:
        task_id = prepare_task(client, tmp_path)
        with monkeypatch.context() as context:
            context.setattr(mapping_jobs.executor, "submit", broken)
            for _ in range(6):
                response = client.post("/api/mapping?background=true", json={"taskId": task_id, "mapping": MAPPING})
                assert response.status_code == 400
                assert client.get(f"/api/tasks/{task_id}/mapping").json()["state"] == "failed"
        reserved = []
        try:
            while mapping_jobs.slots.acquire(blocking=False):
                reserved.append(True)
            assert len(reserved) == 4
        finally:
            for _ in reserved:
                mapping_jobs.slots.release()
        assert client.post("/api/mapping", json={"taskId": task_id, "mapping": MAPPING}).status_code == 200


def test_completed_mapping_validation_errors_cannot_be_exported(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "estate_review", lambda task, progress=None: ([], [{"type": "小区没有映射字段", "count": 1}]))
    with TestClient(app) as client:
        task_id = prepare_task(client, tmp_path)
        response = client.post("/api/mapping", json={"taskId": task_id, "mapping": {"楼盘": "__ignore__"}})
        assert response.status_code == 200 and response.json()["errors"]
        assert client.get(f"/api/tasks/{task_id}/mapping").json()["state"] == "complete"
        for endpoint in ("review", "building-review", "building-confirm", "export"):
            rejected = client.post(f"/api/{endpoint}", json={"taskId": task_id, "selected": {}})
            assert rejected.status_code == 409 and "有效字段映射" in rejected.json()["error"]
        assert core.TASKS[task_id]["path"].is_file()
        monkeypatch.setattr(core, "estate_review", finish_review)
        assert client.post("/api/mapping", json={"taskId": task_id, "mapping": MAPPING}).status_code == 200


def test_status_restore_and_both_submit_modes_check_ownership(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "estate_review", finish_review)
    with TestClient(app) as client:
        assert client.get("/api/tasks/unknown/mapping?restore=true").status_code == 401
        task_id = prepare_task(client, tmp_path)
        assert client.post("/api/mapping", json={"taskId": task_id, "mapping": MAPPING}).status_code == 200
        status = client.get(f"/api/tasks/{task_id}/mapping?restore=true").json()
        assert status["workflow"] == {
            "kind": "sale", "entrustDate": core.TASKS[task_id]["entrust_date"], "originalName": "测试.xlsx", "unitRulesEnabled": True,
            "sheets": [{"name": "Sheet"}], "sheet": "Sheet", "headerRow": 1,
            "sheetResult": {"rows": 1, "headers": ["楼盘", "栋号"]}, "mapping": MAPPING, "sourceAvailable": True,
        }
        assert "workflow" not in client.get(f"/api/tasks/{task_id}/mapping").json()
        core.TASKS[task_id]["path"].unlink()
        assert not client.get(f"/api/tasks/{task_id}/mapping?restore=true").json()["workflow"]["sourceAvailable"]
        core.TASKS[task_id]["user_id"] = -1
        assert client.get(f"/api/tasks/{task_id}/mapping?restore=true").status_code == 404
        for suffix in ("", "?background=true"):
            assert client.post(f"/api/mapping{suffix}", json={"taskId": task_id, "mapping": MAPPING}).status_code == 404


def test_completed_cache_preserves_manual_changes_and_original_sync_contract(monkeypatch, tmp_path):
    response_schema = app.openapi()["paths"]["/api/mapping"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert response_schema["type"] == "object"
    calls = []

    def review(task, progress=None):
        calls.append(True)
        return finish_review(task, progress)

    monkeypatch.setattr(core, "estate_review", review)
    with TestClient(app) as client:
        task_id = prepare_task(client, tmp_path)
        body = {"taskId": task_id, "mapping": MAPPING}
        result = client.post("/api/mapping", json=body).json()
        assert set(result) == {"reviews", "errors", "autoCount"}
        task = core.TASKS[task_id]
        task["estate_review_groups"] = [{"key": "manually-added-candidate"}]
        task["building_reviews"] = [{"confirmed": True}]
        task["last_export"] = {"downloadUrl": "existing"}
        assert client.post("/api/mapping", json=body).json()["reviews"] == task["estate_review_groups"]
        completed = client.post("/api/mapping?background=true", json=body)
        assert completed.status_code == 200
        assert completed.json()["result"]["reviews"] == task["estate_review_groups"]
        assert task["building_reviews"] == [{"confirmed": True}]
        assert len(calls) == 1
        assert client.post("/api/mapping", json={**body, "mapping": {"楼盘": "小区"}}).status_code == 200
        assert len(calls) == 2
        assert "building_reviews" not in task and "last_export" not in task


@pytest.mark.parametrize("change", ["sheet", "upload"])
def test_upstream_input_changes_invalidate_job_and_error_cache(monkeypatch, tmp_path, change):
    monkeypatch.setattr(core, "estate_review", finish_review)
    monkeypatch.setattr(core, "read_table", lambda *args: (["新列"], [{"_row": 2, "新列": "新值"}]))
    with TestClient(app) as client:
        task_id = prepare_task(client, tmp_path)
        assert client.post("/api/mapping", json={"taskId": task_id, "mapping": MAPPING}).status_code == 200
        task = core.TASKS[task_id]
        task["mapping_errors"] = [{"type": "旧错误"}]
        if change == "sheet":
            response = client.post("/api/select-sheet", json={"taskId": task_id, "sheet": "新表", "headerRow": 1})
        else:
            response = post_upload(client, task_id, workbook_bytes())
        assert response.status_code == 200
        assert client.get(f"/api/tasks/{task_id}/mapping").json()["state"] == "idle"
        assert "mapping_errors" not in task and "estate_review_groups" not in task and "mapping" not in task


def test_mapping_is_rejected_while_upload_or_sheet_read_changes_input(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()

    def read(*args):
        entered.set()
        assert release.wait(5)
        return ["楼盘"], [{"_row": 2, "楼盘": "新值"}]

    monkeypatch.setattr(core, "read_table", read)
    monkeypatch.setattr(core, "estate_review", finish_review)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as requests:
        task_id = prepare_task(client, tmp_path)
        task = core.TASKS[task_id]
        body = {"taskId": task_id, "mapping": MAPPING}
        for state in ("receiving", "queued", "processing"):
            task["upload_status"] = {"state": state}
            assert client.post("/api/mapping?background=true", json=body).status_code == 409
        task.pop("upload_status")
        response = requests.submit(client.post, "/api/select-sheet", json={"taskId": task_id, "sheet": "新表", "headerRow": 1})
        try:
            assert entered.wait(1)
            assert client.post("/api/mapping?background=true", json=body).status_code == 409
            assert post_upload(client, task_id, b"x").status_code == 409
            assert client.post("/api/select-sheet", json={"taskId": task_id, "sheet": "再换表", "headerRow": 1}).status_code == 409
        finally:
            release.set()
        assert response.result().status_code == 200
        assert client.post("/api/mapping", json=body).status_code == 200


def test_failed_sheet_read_keeps_existing_mapping_and_releases_reservation(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "estate_review", finish_review)
    with TestClient(app) as client:
        task_id = prepare_task(client, tmp_path)
        body = {"taskId": task_id, "mapping": MAPPING}
        expected = client.post("/api/mapping", json=body).json()
        with monkeypatch.context() as context:
            def broken(*args):
                raise ValueError("工作表读取失败")
            context.setattr(core, "read_table", broken)
            assert client.post("/api/select-sheet", json={"taskId": task_id, "sheet": "新表", "headerRow": 1}).status_code == 400
        assert client.post("/api/mapping", json=body).json() == expected
        assert client.get(f"/api/tasks/{task_id}/mapping").json()["state"] == "complete"


def test_stale_tab_cannot_read_review_confirm_or_export_during_mapping(monkeypatch, tmp_path):
    entered, release, _ = blocked_review(monkeypatch)
    with TestClient(app) as client:
        running_id, queued_id = [prepare_task(client, tmp_path) for _ in range(2)]
        try:
            for task_id in (running_id, queued_id):
                task = core.TASKS[task_id]
                # Simulate another tab that previously reached an all-auto review.
                task.update(mapping={"楼盘": "小区"}, estate_auto={"old": {}}, estate_reviews=[],
                            estate_review_groups=[], building_reviews=[])
                assert client.post("/api/mapping?background=true", json={"taskId": task_id, "mapping": MAPPING}).status_code == 202
            assert entered.wait(1)
            assert client.get(f"/api/tasks/{queued_id}/mapping").json()["state"] == "queued"
            for task_id in (running_id, queued_id):
                for endpoint in ("review", "building-review", "building-confirm", "export"):
                    response = client.post(f"/api/{endpoint}", json={"taskId": task_id, "selected": {}})
                    assert response.status_code == 409, (endpoint, response.text)
                assert client.post(f"/api/tasks/{task_id}/estate-candidates", json={"groupKey": "old", "candidateId": "old"}).status_code == 409
                assert client.get(f"/api/tasks/{task_id}/estate-dictionary?groupKey=old&q=old").status_code == 409
                assert client.get(f"/api/tasks/{task_id}/building-review").status_code == 409
                task = core.TASKS[task_id]
                assert task["path"].is_file()
                assert "building_reviews" not in task and "last_export" not in task
        finally:
            release.set()
        assert wait_status(client, running_id)["state"] == "complete"
        assert wait_status(client, queued_id)["state"] == "complete"


@pytest.mark.parametrize("fail_export", [False, True])
def test_export_reserves_only_its_task_and_always_releases_it(monkeypatch, tmp_path, fail_export):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(core, "estate_review", finish_review)

    def slow_export(task, clean_only=False):
        entered.set()
        assert release.wait(5)
        if fail_export:
            raise ValueError("模拟导出失败")
        return {"downloadUrl": "example"}

    monkeypatch.setattr(core, "build_output", slow_export)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as requests:
        task_id, other_id = [prepare_task(client, tmp_path) for _ in range(2)]
        assert client.post("/api/mapping", json={"taskId": task_id, "mapping": MAPPING}).status_code == 200
        response = requests.submit(client.post, "/api/export", json={"taskId": task_id})
        try:
            assert entered.wait(1)
            assert client.post("/api/mapping?background=true", json={"taskId": task_id, "mapping": {"楼盘": "小区"}}).status_code == 409
            assert post_upload(client, task_id, b"x").status_code == 409
            assert client.post("/api/select-sheet", json={"taskId": task_id, "sheet": "Sheet", "headerRow": 1}).status_code == 409
            # Slow export does not retain the global lock or block another batch.
            assert client.post("/api/mapping", json={"taskId": other_id, "mapping": MAPPING}).status_code == 200
            assert client.get("/healthz").status_code == 200
        finally:
            release.set()
        assert response.result().status_code == (400 if fail_export else 200)
        assert client.post("/api/mapping", json={"taskId": task_id, "mapping": {"楼盘": "小区"}}).status_code == 200
