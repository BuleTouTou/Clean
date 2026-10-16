from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

# 清洗算法集中在包内 core 模块。
from . import core as legacy
from .auth import (
    AuthError,
    authenticate,
    change_password,
    create_session,
    create_user,
    ensure_admin,
    list_users,
    reset_user_password,
    revoke_session,
    serialize_user,
    user_from_session,
)
from .db import User, get_report, list_reports
from .storage import get_storage
from . import mapping_jobs, upload_jobs


class TaskRequest(BaseModel):
    kind: Literal["sale", "rent"]
    memoryEnabled: bool = True
    sourceGroupId: str | None = None


class TaskBody(BaseModel):
    taskId: str


class SheetRequest(TaskBody):
    sheet: str
    headerRow: int = Field(ge=1)


class MappingRequest(TaskBody):
    mapping: dict[str, str | list[str]]


class ReviewRequest(TaskBody):
    selected: dict[str, str] = Field(default_factory=dict)
    selectionMethods: dict[str, Literal["manual", "batch-all", "batch-compatible", "batch-manual"]] = Field(default_factory=dict)
    buildingSelectionKinds: dict[str, Literal["dictionary", "custom", "unmatched"]] = Field(default_factory=dict)
    entrustDate: str | None = None
    persistRules: bool = True


class ExportRequest(TaskBody):
    cleanOnly: bool = False


class EstateCandidateRequest(BaseModel):
    groupKey: str = Field(min_length=1, max_length=500)
    candidateId: str = Field(min_length=1, max_length=100)


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    currentPassword: str
    newPassword: str


class CreateUserRequest(BaseModel):
    username: str
    name: str
    initialPassword: str


class ResetPasswordRequest(BaseModel):
    initialPassword: str


SESSION_COOKIE = "cleaner_session"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_admin()
    from .phone_service import start_worker
    phone_stop = start_worker()
    try:
        yield
    finally:
        phone_stop.set()


app = FastAPI(
    title="房源数据清洗工具",
    version="0.2.23",
    description="本地运行的北京房源数据清洗服务",
    lifespan=lifespan,
)
from .legacy_task_proxy import LegacyTaskProxyMiddleware
app.add_middleware(LegacyTaskProxyMiddleware)


def fail(exc: Exception) -> None:
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, mapping_jobs.MappingJobError):
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    raise HTTPException(status_code=400, detail=str(exc)) from exc


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max(1, min(30, int(os.getenv("SESSION_DAYS", "7")))) * 86400,
        httponly=True,
        secure=os.getenv("SESSION_COOKIE_SECURE", "false").lower() in {"1", "true", "yes", "on"},
        samesite="lax",
        path="/",
    )


def current_user(request: Request) -> User:
    user = user_from_session(request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def ready_user(user: User = Depends(current_user)) -> User:
    if user.must_change_password:
        raise HTTPException(status_code=403, detail="首次登录必须先修改密码")
    return user


def admin_user(user: User = Depends(ready_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可以执行此操作")
    return user


def owned_task(task_id: str, user: User) -> dict[str, Any]:
    task = legacy.get_task(task_id)
    if task.get("user_id") != user.id:
        raise HTTPException(status_code=404, detail="清洗任务不存在")
    return task


@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    # 保持现有前端约定：错误字段名为 error，而不是 FastAPI 默认的 detail。
    if isinstance(exc.detail, dict):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.detail.get("message", "操作失败"), "detail": exc.detail})
    message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return JSONResponse(status_code=exc.status_code, content={"error": message})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    first = errors[0] if errors else {}
    field = next((str(item) for item in reversed(first.get("loc", ())) if not isinstance(item, int)), "请求字段")
    labels = {
        "taskLimitCount": "单任务次数上限", "availableCount": "供应商当前剩余次数",
        "qps": "每秒最多查询数", "configVersion": "配置版本", "checkedAt": "核对时间",
        "idempotencyKey": "请求标识", "evidence": "证据说明", "reason": "操作原因",
        "unitCents": "每次查询单价", "limitCents": "累计额度上限",
        "taskLimitCents": "单任务费用上限", "budgetCents": "任务累计费用上限",
    }
    kind = first.get("type", "")
    if kind in {"int_type", "int_parsing"}:
        message = f'{labels.get(field, field)}必须为整数'
    elif kind in {"greater_than", "greater_than_equal", "less_than", "less_than_equal"}:
        message = f'{labels.get(field, field)}超出允许范围'
    elif kind == "missing":
        message = f'{labels.get(field, field)}不能为空'
    elif kind == "extra_forbidden":
        message = f'不支持字段 {field}，请刷新页面后重试'
    else:
        message = f'{labels.get(field, field)}无效'
    return JSONResponse(status_code=422, content={"error": message, "detail": errors})


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.post("/api/auth/login", operation_id="login")
def login(body: LoginRequest, response: Response) -> dict[str, Any]:
    user = authenticate(body.username, body.password)
    if user is None:
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    set_session_cookie(response, create_session(user.id))
    return {"user": serialize_user(user)}


@app.get("/api/auth/me", operation_id="getCurrentUser")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"user": serialize_user(user)}


@app.post("/api/auth/change-password", operation_id="changeCurrentPassword")
def change_current_password(
    body: ChangePasswordRequest,
    response: Response,
    user: User = Depends(current_user),
) -> dict[str, Any]:
    try:
        change_password(user.id, body.currentPassword, body.newPassword)
        set_session_cookie(response, create_session(user.id))
        return {"ok": True, "user": {**serialize_user(user), "mustChangePassword": False}}
    except AuthError as exc:
        fail(exc)


@app.post("/api/auth/logout", operation_id="logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    revoke_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/users", operation_id="listUsers")
def users(_admin: User = Depends(admin_user)) -> dict[str, Any]:
    return {"items": list_users()}


@app.post("/api/users", operation_id="createUser")
def add_user(body: CreateUserRequest, _admin: User = Depends(admin_user)) -> dict[str, Any]:
    try:
        return {"user": create_user(body.username, body.name, body.initialPassword)}
    except AuthError as exc:
        fail(exc)


@app.post("/api/users/{user_id}/reset-password", operation_id="resetUserPassword")
def reset_password(user_id: int, body: ResetPasswordRequest, _admin: User = Depends(admin_user)) -> dict[str, Any]:
    try:
        return {"user": reset_user_password(user_id, body.initialPassword)}
    except AuthError as exc:
        fail(exc)


@app.get("/api/status", operation_id="getStatus")
def status(_user: User = Depends(ready_user)) -> dict[str, Any]:
    return {"files": legacy.file_status(), "tasks": len(legacy.TASKS)}


@app.get("/api/reports", operation_id="listReports")
def reports(
    page: int = 1,
    pageSize: int = 10,
    kind: Literal["sale", "rent"] | None = None,
    ownerSearch: str | None = None,
    user: User = Depends(ready_user),
) -> dict[str, Any]:
    return list_reports(
        page,
        pageSize,
        kind,
        None if user.role == "admin" else user.id,
        ownerSearch if user.role == "admin" else None,
    )


@app.get("/api/reports/{report_id}", operation_id="getReport")
def report_detail(report_id: int, user: User = Depends(ready_user)) -> dict[str, Any]:
    item = get_report(report_id, None if user.role == "admin" else user.id)
    if item is None:
        raise HTTPException(status_code=404, detail="历史报告不存在")
    return item


@app.get("/api/reports/{report_id}/download", response_model=None, operation_id="downloadReport")
def download_report(report_id: int, user: User = Depends(ready_user)) -> FileResponse | StreamingResponse:
    item = get_report(report_id, None if user.role == "admin" else user.id)
    if item is None:
        raise HTTPException(status_code=404, detail="历史报告不存在")

    object_key = item.get("output_object_key")
    if object_key:
        storage = get_storage()
        if storage is None:
            raise HTTPException(status_code=503, detail="OSS 存储未启用")
        filename = Path(str(object_key)).name
        return StreamingResponse(
            storage.iter_object(str(object_key)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
        )

    output_file = item.get("output_file")
    if output_file:
        path = (legacy.ROOT / str(output_file)).resolve()
        if not legacy.is_managed_path(path) or not path.is_file():
            raise HTTPException(status_code=404, detail="导出文件不存在")
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=path.name,
        )

    raise HTTPException(status_code=404, detail="该报告没有可下载的文件")


@app.post("/api/task", operation_id="createTask")
def create_task(body: TaskRequest, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        missing = [item["name"] for item in legacy.file_status() if not item["exists"]]
        if missing:
            raise ValueError("缺少基础文件：" + "、".join(missing))
        info = legacy.template_info(body.kind)
        task_id = legacy.uuid.uuid4().hex[:12]
        new_task = {
            "id": task_id,
            "user_id": user.id,
            "username": user.username,
            "kind": body.kind,
            "managed_dictionary": True,
            **({"unit_rules_version": "1.0"} if body.kind == "sale" and os.getenv("UNIT_RULES_ENABLED", "true").lower() in {"true", "1", "yes"} else {}),
            "started": legacy.utc_now_iso(),
            "entrust_date": str(date.today()),
            "template_signature": info["signature"],
        }
        from . import review_memory
        if body.kind == "sale" and ("memoryEnabled" in body.model_fields_set or "sourceGroupId" in body.model_fields_set):
            if body.memoryEnabled and not body.sourceGroupId:
                raise ValueError("请选择或新建资料来源组；也可关闭本次复用")
            review_memory.attach(new_task, body.sourceGroupId, body.memoryEnabled)
        legacy.TASKS[task_id]=new_task
        return {"taskId": task_id, "headers": info["headers"], "unitRulesEnabled": bool(legacy.TASKS[task_id].get("unit_rules_version"))}
    except Exception as exc:
        fail(exc)


@app.post("/api/upload", operation_id="uploadSourceFile", response_model=None)
async def upload(request: Request, user: User = Depends(ready_user)) -> dict[str, Any] | JSONResponse:
    reserved = False
    source_path = None
    try:
        task_id = request.headers.get("X-Task-Id", "")
        task = owned_task(task_id, user)
        name = Path(unquote(request.headers.get("X-Filename", "source.xlsx"))).name
        ext = Path(name).suffix.lower()
        if ext not in (".csv", ".xls", ".xlsx"):
            raise ValueError("仅支持 CSV、XLS、XLSX")
        max_size = 100 * 1024 * 1024
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > max_size:
            raise HTTPException(status_code=413, detail="文件超过 100 MiB，请拆分后上传")
        with mapping_jobs.input_change(task):
            if not upload_jobs.slots.acquire(blocking=False):
                raise HTTPException(status_code=429, detail="文件识别队列已满，请稍后重试")
            reserved = True
            mapping_jobs.invalidate(task)
            task["upload_status"] = {"state": "receiving", "stage": "正在接收文件"}
            for key in ("path", "source_path", "sheets", "source_artifact", "sheet", "header_row", "headers", "rows", "source_key", "sheet_result"):
                task.pop(key, None)
        # Keep the original filename on disk while isolating each task in its
        # own directory to avoid collisions between uploads with the same name.
        task_upload_dir = legacy.UPLOADS / task_id
        task_upload_dir.mkdir(parents=True, exist_ok=True)
        original_path = task_upload_dir / name
        source_path = original_path
        received = 0
        with original_path.open("wb") as output:
            async for chunk in request.stream():
                received += len(chunk)
                if received > max_size:
                    raise HTTPException(status_code=413, detail="文件超过 100 MiB，请拆分后上传")
                await run_in_threadpool(output.write, chunk)
        if received == 0:
            raise ValueError("文件内容为空，请重新选择文件")
        if request.headers.get("Prefer") == "respond-async":
            upload_jobs.submit(task, original_path)
            reserved = False  # the worker now owns the queue slot
            return JSONResponse(status_code=202, content={"state": "queued", "taskId": task_id,
                                "stage": "文件已接收，正在后台识别"})
        try:
            return await run_in_threadpool(upload_jobs.inspect_and_store, task, original_path)
        except Exception:
            task["upload_status"] = {"state": "failed", "stage": "文件识别失败", "error": upload_jobs.ERROR_MESSAGE}
            raise HTTPException(status_code=400, detail=upload_jobs.ERROR_MESSAGE) from None
        finally:
            upload_jobs.slots.release()
            reserved = False
    except BaseException as exc:
        if reserved:
            upload_jobs.slots.release()
            task["upload_status"] = {"state": "failed", "stage": "上传失败"}
            if source_path is not None:
                source_path.unlink(missing_ok=True)
        if not isinstance(exc, Exception):
            raise
        fail(exc)


@app.get("/api/tasks/{task_id}/upload", operation_id="getUploadStatus")
def upload_status(task_id: str, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(task_id, user)
        return task.get("upload_status", {"state": "idle", "stage": "请选择文件"})
    except Exception as exc:
        fail(exc)


@app.post("/api/select-sheet", operation_id="selectSheet")
def select_sheet(body: SheetRequest, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(body.taskId, user)
        with mapping_jobs.input_change(task):
            if task.get("sheet") == body.sheet and task.get("header_row") == body.headerRow and "sheet_result" in task:
                return task["sheet_result"]
            if "path" not in task or not Path(task["path"]).is_file():
                raise ValueError("原始文件已清理，请返回上传步骤重新上传后选择工作表")
            headers, rows = legacy.read_table(task["path"], body.sheet, body.headerRow)
            source_key = legacy.hashlib.sha256("|".join(map(legacy.norm, headers)).encode()).hexdigest()
            targets = legacy.template_info(task["kind"])["headers"]
            result = {"headers": headers, "rows": len(rows), "suggestions": legacy.mapping_suggestions(headers, targets, rows, source_key), "targets": targets}
            mapping_jobs.invalidate(task)
            task.update({"sheet": body.sheet, "header_row": body.headerRow, "headers": headers, "rows": rows, "source_key": source_key, "sheet_result": result})
            return result
    except Exception as exc:
        fail(exc)


@app.post("/api/mapping", operation_id="saveMapping", response_model=dict[str, Any])
def mapping(body: MappingRequest, background: bool = False, user: User = Depends(ready_user)) -> dict[str, Any] | JSONResponse:
    try:
        task = owned_task(body.taskId, user)
        future = mapping_jobs.submit(task, body.mapping)
        if background:
            result = mapping_jobs.status(task)
            return JSONResponse(status_code=202 if result["state"] in mapping_jobs.PENDING else 200, content=result)
        return future.result()
    except Exception as exc:
        fail(exc)


@app.get("/api/tasks/{task_id}/mapping", operation_id="getMappingStatus")
def mapping_status(task_id: str, restore: bool = False, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(task_id, user)
        with mapping_jobs.lock:
            result = mapping_jobs.status(task)
            if restore:
                result["workflow"] = {
                    "kind": task["kind"], "entrustDate": task["entrust_date"], "unitRulesEnabled": bool(task.get("unit_rules_version")),
                    "originalName": task.get("original_name", ""), "sheets": task.get("sheets", []),
                    "sheet": task.get("sheet", ""), "headerRow": task.get("header_row", 1),
                    "sheetResult": task.get("sheet_result"), "mapping": task.get("mapping", {}),
                    "sourceAvailable": bool(task.get("path") and Path(task["path"]).is_file()),
                }
            return result
    except Exception as exc:
        fail(exc)


@app.get("/api/tasks/{task_id}/estate-dictionary", operation_id="searchEstateDictionary")
def search_estate_dictionary(task_id: str, groupKey: str, q: str = Query(min_length=1, max_length=100), page: int = Query(default=1, ge=1), pageSize: int = Query(default=20, ge=1, le=50), user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(task_id, user)
        with mapping_jobs.result_operation(task):
            return legacy.search_estate_dictionary(task, groupKey, q, page, pageSize)
    except Exception as exc:
        fail(exc)


@app.post("/api/tasks/{task_id}/estate-candidates", operation_id="addEstateDictionaryCandidate")
def add_estate_dictionary_candidate(task_id: str, body: EstateCandidateRequest, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            with legacy.LOCK:
                return {"group":legacy.add_estate_dictionary_candidate(task,body.groupKey,body.candidateId)}
    except Exception as exc:
        fail(exc)


@app.post("/api/review", operation_id="reviewEstate")
def review(body: ReviewRequest, user: User = Depends(ready_user)) -> dict[str, bool]:
    try:
        task = owned_task(body.taskId, user)
        with mapping_jobs.result_operation(task):
            from .review_memory import atomic
            def save(trial):
                legacy.apply_estate_selections(trial, body.selected, body.selectionMethods)
                trial["entrust_date"] = body.entrustDate or trial["entrust_date"]
            atomic(task,save)
            legacy.save_rules(task)
            return {"ok": True}
    except Exception as exc:
        fail(exc)


@app.post("/api/building-review", operation_id="reviewBuilding")
def building_review(body: ReviewRequest, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(body.taskId, user)
        with mapping_jobs.result_operation(task):
            return {"reviews": legacy.building_review(task, body.selected, body.selectionMethods)}
    except Exception as exc:
        fail(exc)


@app.post("/api/building-confirm", operation_id="confirmBuilding")
def building_confirm(body: ReviewRequest, user: User = Depends(ready_user)) -> dict[str, bool]:
    try:
        task = owned_task(body.taskId, user)
        with mapping_jobs.result_operation(task):
            from .review_memory import atomic
            def save(trial):
                legacy.confirm_buildings(trial, body.selected, body.buildingSelectionKinds)
                trial["entrust_date"] = body.entrustDate or trial["entrust_date"]
            atomic(task,save)
            if body.persistRules:
                legacy.save_rules(task)
            task["manual_review_complete"]="building_reviews" in task and all(item.get("confirmed") for item in task["building_reviews"])
            return {"ok": True}
    except Exception as exc:
        fail(exc)


@app.get("/api/tasks/{task_id}/building-review", operation_id="getBuildingReview")
def get_building_review(task_id: str, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(task_id, user)
        with mapping_jobs.result_operation(task):
            if "building_reviews" not in task:
                raise ValueError("请先完成楼盘审核")
            workflow = {
                "sheets": task.get("sheets", []), "sheet": task.get("sheet", ""), "headerRow": task.get("header_row", 1),
                "sheetResult": task.get("sheet_result"), "mapping": task.get("mapping", {}),
                "estateReviews": task.get("estate_review_groups", []),
                "estateSelected": {item["key"]: item.get("selected", "") for item in task.get("estate_reviews", [])},
                "estateSelectionMethods": {item["key"]: item.get("selectionMethod") or "manual" for item in task.get("estate_reviews", [])},
                "originalName": task.get("original_name", ""),
                "sourceAvailable": bool(task.get("path") and Path(task["path"]).is_file()),
            }
            return {
                "reviews": task["building_reviews"],
                "kind": task["kind"],
                "entrustDate": task["entrust_date"],
                "workflow": workflow,
                "lastExport": task.get("last_export"),
                "unitRulesEnabled": bool(task.get("unit_rules_version")),
                "unitAnalysisReady": bool(task.get("unit_analysis")),
                "manualReviewComplete": bool(task.get("manual_review_complete")),
                "roleReady": bool(task.get("role_prepared")),
                "roleExport": task.get("role_export"),
            }
    except Exception as exc:
        fail(exc)


@app.post("/api/export", operation_id="exportTask")
def export(body: ExportRequest, user: User = Depends(ready_user)) -> dict[str, Any]:
    try:
        task = owned_task(body.taskId, user)
        with mapping_jobs.result_operation(task):
            return legacy.build_output(task, body.cleanOnly)
    except Exception as exc:
        fail(exc)


@app.get("/download/{token}", response_model=None, operation_id="downloadFile")
def download(token: str, _admin: User = Depends(admin_user)) -> FileResponse | RedirectResponse:
    path = legacy.resolve_download(token)
    if path is None or not path.exists() or not legacy.is_managed_path(path):
        return RedirectResponse(url="/?download=missing", status_code=302)
    return FileResponse(path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=path.name)


from .phone_api import router as phone_router
app.include_router(phone_router(ready_user, admin_user))
from .unit_api import router as unit_router
app.include_router(unit_router(ready_user))
from .dictionary_api import router as dictionary_router
app.include_router(dictionary_router(ready_user, admin_user))
from .role_api import router as role_router
app.include_router(role_router(ready_user, owned_task))
from .memory_api import router as memory_router
app.include_router(memory_router(ready_user, owned_task))


class ApplicationStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            # Vue history routes must survive reload. Missing API/assets remain real 404s.
            if exc.status_code == 404 and path.split("/", 1)[0] in {"personnel", "estate-dictionary", "phone-detection", "reports", "users", "login", "change-password"} and "." not in path:
                return await super().get_response("index.html", scope)
            raise


if legacy.STATIC.exists():
    app.mount("/", ApplicationStaticFiles(directory=legacy.STATIC, html=True), name="static")
