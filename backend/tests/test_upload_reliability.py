import io
import threading
import time
from datetime import datetime
from zipfile import ZipFile

import openpyxl
from fastapi.testclient import TestClient

from backend import core, upload_jobs
from backend.app import app


def workbook_bytes():
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "测试数据"
    sheet.append(["测试导出"])
    sheet.merge_cells("A1:D1")
    sheet.append(["楼盘", "栋号", "价格", "标记", "日期"])
    sheet.append(["虚构小区", "1栋", 123, True])
    sheet["E3"] = datetime(2026, 9, 14)
    sheet.cell(1000, 6).number_format = "@"
    hidden = workbook.create_sheet("隐藏表")
    hidden.sheet_state = "hidden"
    hidden.append(["列一", "列二"])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def login_task(client):
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-password"}).status_code == 200
    return client.post("/api/task", json={"kind": "sale"}).json()["taskId"]


def post_upload(client, task, content, **headers):
    return client.post("/api/upload", content=content, headers={"X-Task-Id": task, "X-Filename": "synthetic.xlsx", **headers})


def wait_status(client, task):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get(f"/api/tasks/{task}/upload").json()
        if result["state"] in {"complete", "failed"}:
            return result
        time.sleep(0.01)
    raise AssertionError("inspection did not finish")


def test_preview_is_bounded_and_preserves_metadata(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.xlsx"
    source.write_bytes(workbook_bytes())
    def disallow(*args, **kwargs):
        raise AssertionError("preview must not load the workbook into openpyxl")
    monkeypatch.setattr(openpyxl, "load_workbook", disallow)
    path, sheets = core.inspect_upload(source)
    assert path == source
    assert sheets[0]["headerRow"] == 2
    assert sheets[0]["rows"] is None
    assert sheets[0]["previewLimited"] is True
    assert sheets[0]["cols"] == 5
    assert sheets[0]["preview"][1][:2] == ["楼盘", "栋号"]
    assert sheets[0]["preview"][2][2:5] == ["123", "True", "2026-09-14 00:00:00"]
    assert sheets[1]["hidden"] is True


def test_shared_string_preview(tmp_path):
    source = tmp_path / "shared.xlsx"
    with ZipFile(io.BytesIO(workbook_bytes())) as original, ZipFile(source, "w") as output:
        for name in original.namelist():
            data = original.read(name)
            if name == "xl/worksheets/sheet1.xml":
                data = data.replace(b'<c r="A2" t="inlineStr">', b'<c r="A2" t="s">')
                start = data.index(b'<c r="A2" t="s">')
                end = data.index(b'</c>', start)
                data = data[:start] + b'<c r="A2" t="s"><v>1</v>' + data[end:]
            output.writestr(name, data)
        output.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>unused</t></si><si><r><t>楼</t></r><r><t>盘</t></r></si></sst>')
    assert core.inspect_upload(source)[1][0]["preview"][1][0] == "楼盘"


def test_async_receipt_health_binary_and_duplicate(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = upload_jobs.inspect_and_store
    def blocked(task, source):
        entered.set()
        assert release.wait(3)
        return original(task, source)
    monkeypatch.setattr(upload_jobs, "inspect_and_store", blocked)
    with TestClient(app) as client:
        task = login_task(client)
        payload = workbook_bytes()
        try:
            response = post_upload(client, task, payload, Prefer="respond-async")
            assert response.status_code == 202
            assert entered.wait(1)
            assert client.get("/healthz").status_code == 200
            assert post_upload(client, task, payload, Prefer="respond-async").status_code == 409
            assert (core.UPLOADS / task / "synthetic.xlsx").read_bytes() == payload
        finally:
            release.set()
        result = wait_status(client, task)
        assert result["state"] == "complete"
        assert result["result"]["received"]["size"] == len(payload)


def test_failure_is_safe_and_retry_works(monkeypatch):
    with TestClient(app) as client:
        task = login_task(client)
        def broken(*args):
            raise RuntimeError("secret-key=must-not-appear")
        with monkeypatch.context() as context:
            context.setattr(upload_jobs, "inspect_and_store", broken)
            assert post_upload(client, task, b"invalid", Prefer="respond-async").status_code == 202
            status = wait_status(client, task)
            assert status["state"] == "failed"
            assert "must-not-appear" not in str(status)
            response = post_upload(client, task, b"invalid")
            assert response.status_code == 400
            assert "must-not-appear" not in response.text
        assert post_upload(client, task, workbook_bytes(), Prefer="respond-async").status_code == 202
        assert wait_status(client, task)["state"] == "complete"


def test_empty_limit_queue_and_unauthenticated():
    with TestClient(app) as client:
        assert client.get("/api/tasks/unknown/upload").status_code == 401
        task = login_task(client)
        assert post_upload(client, task, b"").status_code == 400
        assert post_upload(client, task, b"x", **{"Content-Length": str(101 * 1024 * 1024)}).status_code == 413
        reserved = []
        try:
            while upload_jobs.slots.acquire(blocking=False):
                reserved.append(True)
            assert post_upload(client, task, b"x").status_code == 429
        finally:
            for _ in reserved:
                upload_jobs.slots.release()
        assert post_upload(client, task, workbook_bytes()).status_code == 200


def test_upload_status_checks_task_ownership():
    with TestClient(app) as client:
        task = login_task(client)
        core.TASKS[task]["user_id"] = -1
        assert client.get(f"/api/tasks/{task}/upload").status_code == 404
        assert post_upload(client, task, workbook_bytes()).status_code == 404


def test_submission_failure_releases_slot_once(monkeypatch):
    with TestClient(app) as client:
        task = login_task(client)
        def broken(*args):
            raise RuntimeError("queue unavailable")
        with monkeypatch.context() as context:
            context.setattr(upload_jobs.executor, "submit", broken)
            assert post_upload(client, task, workbook_bytes(), Prefer="respond-async").status_code == 400
        assert post_upload(client, task, workbook_bytes()).status_code == 200
