"""Manual, non-personal-data XLSX fixture / preview benchmark (not a pytest test)."""
import argparse
import io
import http.client
import json
import os
import random
import resource
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import openpyxl
from openpyxl.utils import get_column_letter


def generate(path):
    workbook = openpyxl.Workbook()
    seed = io.BytesIO()
    workbook.save(seed)
    rng = random.Random(20260914)
    with ZipFile(seed) as source, ZipFile(path, "w", compression=ZIP_DEFLATED) as output:
        for name in source.namelist():
            if name != "xl/worksheets/sheet1.xml":
                output.writestr(name, source.read(name))
        with output.open("xl/worksheets/sheet1.xml", "w") as sheet:
            sheet.write(b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>')
            for row in range(1, 80002):
                cells = []
                for column in range(1, 25):
                    value = f"column{column}" if row == 1 else rng.randbytes(20).hex()
                    cells.append(f'<c r="{get_column_letter(column)}{row}" t="inlineStr"><is><t>{value}</t></is></c>')
                sheet.write((f'<row r="{row}">' + "".join(cells) + '</row>').encode())
            sheet.write(b'</sheetData></worksheet>')
    print(json.dumps({"file": str(path), "sizeMiB": round(path.stat().st_size / 1024**2, 2)}))


def http_benchmark(path):
    """Exercise a separate local server so the client does not inflate server RSS."""
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="clean-upload-http-") as root, tempfile.TemporaryFile() as logs:
        environment = {**os.environ, "DATABASE_URL": f"sqlite:///{root}/db.sqlite3", "WORK_DIR": f"{root}/work",
                       "APP_ENV": "test", "STORAGE_BACKEND": "disabled", "ADMIN_USERNAME": "admin",
                       "ADMIN_INITIAL_PASSWORD": "synthetic-test-password", "SESSION_COOKIE_SECURE": "false"}
        server = subprocess.Popen([str(Path(__import__('sys').executable)), "-m", "uvicorn", "backend.app:app", "--host", "127.0.0.1", "--port", str(port)], env=environment, stdout=logs, stderr=logs)
        def request(method, route, body=None, headers=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            connection.request(method, route, body, headers or {})
            response = connection.getresponse()
            status, response_headers, data = response.status, dict(response.getheaders()), response.read()
            connection.close()
            return status, response_headers, json.loads(data)
        try:
            deadline = time.monotonic() + 15
            while True:
                try:
                    if request("GET", "/healthz")[0] == 200: break
                except OSError:
                    if time.monotonic() > deadline: raise
                    time.sleep(0.1)
            status, headers, _ = request("POST", "/api/auth/login", json.dumps({"username": "admin", "password": "synthetic-test-password"}), {"Content-Type": "application/json"})
            assert status == 200
            cookie = headers["set-cookie"].split(";", 1)[0]
            status, _, task = request("POST", "/api/task", '{"kind":"sale"}', {"Cookie": cookie, "Content-Type": "application/json"})
            assert status == 200
            task_id = task["taskId"]
            started = time.monotonic()
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            connection.putrequest("POST", "/api/upload")
            for key, value in {"Cookie": cookie, "X-Task-Id": task_id, "X-Filename": path.name, "Prefer": "respond-async", "Content-Length": str(path.stat().st_size)}.items():
                connection.putheader(key, value)
            connection.endheaders()
            with path.open("rb") as source:
                while chunk := source.read(65536): connection.send(chunk)
            response = connection.getresponse()
            assert response.status == 202, response.read()
            response.read(); connection.close()
            receipt_seconds = time.monotonic() - started
            max_health_seconds = 0
            while True:
                check = time.monotonic()
                assert request("GET", "/healthz")[0] == 200
                max_health_seconds = max(max_health_seconds, time.monotonic() - check)
                status, _, job = request("GET", f"/api/tasks/{task_id}/upload", headers={"Cookie": cookie})
                assert status == 200
                if job["state"] in {"complete", "failed"}: break
                if time.monotonic() - started > 60: raise TimeoutError("inspection did not finish")
                time.sleep(0.1)
            assert job["state"] == "complete", job
            assert job["result"]["received"]["size"] == path.stat().st_size
            print(json.dumps({"receiptSeconds": round(receipt_seconds, 2), "totalSeconds": round(time.monotonic()-started, 2),
                              "maxHealthSeconds": round(max_health_seconds, 3), "rows": job["result"]["sheets"][0]["rows"]}))
        finally:
            server.terminate(); server.wait(timeout=15)
        print(json.dumps({"serverPeakRSSBytesMac": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["generate", "inspect", "http"])
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.mode == "generate":
        generate(args.path)
    elif args.mode == "http":
        http_benchmark(args.path)
    else:
        os.environ["DATABASE_URL"] = "sqlite:///:memory:"
        os.environ["APP_ENV"] = "test"
        os.environ["STORAGE_BACKEND"] = "disabled"
        from backend.core import inspect_upload
        started = time.monotonic()
        sheets = inspect_upload(args.path)[1]
        print(json.dumps({"sheets": [{key: item[key] for key in ("name", "rows", "cols", "headerRow")} for item in sheets],
                          "seconds": round(time.monotonic() - started, 2), "peakRSSBytesMac": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))
