"""Authenticated HTTP boundary for phone detection; credentials never leave the backend."""
import io
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from . import phone_service as service
from . import phone_tables as tables
from .db import User, get_report
from .storage import get_storage


class SheetPreview(BaseModel):
    name: str
    rows: int
    columns: int
    hidden: bool
    preview: list[list[str]]


class Preview(BaseModel):
    sheets: list[SheetPreview] = Field(default_factory=list)
    rows: int = 0
    unique: int = 0
    occurrences: int = 0
    duplicates: int = 0
    local: dict[str, int] = Field(default_factory=dict)
    finalCounts: dict[str, int] = Field(default_factory=dict)
    finalCountUsage: dict[str, int] = Field(default_factory=dict)


class Event(BaseModel):
    time: float
    action: str
    actor: int


class ArtifactView(BaseModel):
    id: str
    name: str
    downloadUrl: str


class TaskView(BaseModel):
    id: str
    name: str
    state: str
    reason: str
    provider: Literal['ALIYUN', 'MIAODAYUN']
    providerName: str
    sourceReportId: int | None
    createdAt: float
    expiresAt: float
    expired: bool
    sheet: str
    headerRow: int
    startRow: int
    endRow: int
    columns: list[int]
    headers: list[str]
    preview: Preview
    counts: dict[str, int]
    billingMode: Literal['AMOUNT', 'COUNT']
    unitCents: int
    budgetCents: int
    usedCents: int
    taskLimitCount: int
    effectiveTaskLimitCount: int
    configVersionSnapshot: int
    countUsage: dict[str, int]
    events: list[Event]
    ownerId: int
    billing: dict[str, int]
    artifacts: list[ArtifactView]
    startedAt: float | None
    completedAt: float | None
    completedRows: int


class History(BaseModel):
    items: list[TaskView]
    total: int


class NumberView(BaseModel):
    column: int
    ordinal: int
    phone: str
    status: str
    reason: str
    detectedAt: float | None
    provider: Literal['ALIYUN', 'MIAODAYUN']
    providerName: str
    providerCode: str


class RowView(BaseModel):
    row: int
    cells: list[str]
    numbers: list[NumberView]
    label: str


class Results(BaseModel):
    items: list[RowView]
    total: int


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Literal['ALIYUN', 'MIAODAYUN']
    enabled: StrictBool
    billingMode: Literal['AMOUNT', 'COUNT'] | None = None
    unitCents: StrictInt | None = Field(default=None, ge=0, le=10000)
    limitCents: StrictInt | None = Field(default=None, ge=0, le=100000000)
    taskLimitCents: StrictInt | None = Field(default=None, ge=0, le=10000000)
    taskLimitCount: StrictInt | None = Field(default=None, ge=1, le=100000000)
    qps: StrictInt = Field(ge=1, le=300)
    configVersion: StrictInt | None = Field(default=None, ge=1)


class Settings(BaseModel):
    providers: list[ProviderSettings] = Field(min_length=1, max_length=2)
    retentionDays: int = Field(ge=1, le=365)


class ProviderSettingsView(ProviderSettings):
    configured: bool
    credentialsReady: bool
    available: bool
    providerName: str
    interfaceName: str
    providerState: str
    safeReason: str
    blockers: list[str]
    billingMode: Literal['AMOUNT', 'COUNT']
    usedCents: int | None
    availableCount: int
    confirmedCount: int
    reservedCount: int
    uncertainCount: int
    countInitialized: bool
    calibrating: bool
    interfaceVerified: bool
    lastVerifiedAt: float | None
    verifiedBy: int | None
    verificationNote: str
    lastCalibratedAt: float | None
    lastCalibratedBalance: int | None
    lastCalibratedBy: int | None
    calibrationNote: str
    transmission: str


class SettingsView(BaseModel):
    providers: list[ProviderSettingsView]
    retentionDays: int


class SelectRequest(BaseModel):
    provider: Literal['ALIYUN', 'MIAODAYUN']
    sheet: str = Field(min_length=1, max_length=255)
    headerRow: int = Field(ge=1, le=100)
    startRow: int = Field(ge=2, le=50100)
    endRow: int = Field(ge=2, le=50100)
    columns: list[int] = Field(min_length=1, max_length=512)


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['start', 'pause', 'resume', 'cancel', 'retry']
    budgetCents: StrictInt = Field(default=0, ge=0, le=10000000)
    provider: Literal['ALIYUN', 'MIAODAYUN'] | None = None
    taskLimitCount: StrictInt | None = Field(default=None, ge=1, le=100000000)
    configVersion: StrictInt | None = Field(default=None, ge=1)
    idempotencyKey: str = Field(default='', max_length=120)


class VersionedOperation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    configVersion: StrictInt = Field(ge=1)
    idempotencyKey: str = Field(min_length=8, max_length=120)
    reason: str = Field(min_length=2, max_length=500)


class VerificationRequest(VersionedOperation):
    verified: StrictBool
    checkedAt: float = Field(gt=0)
    evidence: str = Field(min_length=2, max_length=1000)


class CalibrationRequest(VersionedOperation):
    pass


class CalibrationCompleteRequest(VersionedOperation):
    availableCount: StrictInt = Field(ge=0, le=100000000)
    checkedAt: float = Field(gt=0)
    evidence: str = Field(min_length=2, max_length=1000)


class ManualSettlementRequest(VersionedOperation):
    consumed: StrictBool
    evidence: str = Field(min_length=2, max_length=1000)


class LedgerEntry(BaseModel):
    id: str
    provider: str
    taskId: str
    attemptId: str
    eventType: str
    deltaAvailable: int
    deltaConfirmed: int
    deltaReserved: int
    deltaUncertain: int
    availableAfter: int
    confirmedAfter: int
    reservedAfter: int
    uncertainAfter: int
    actorId: int | None
    reason: str
    evidence: str
    createdAt: float


class LedgerPage(BaseModel):
    items: list[LedgerEntry]
    total: int


class SourceRequest(BaseModel):
    clientKey: str = Field(min_length=1, max_length=80)
    reportId: int = Field(ge=1)


class CloneRequest(BaseModel):
    clientKey: str = Field(min_length=1, max_length=80)


class ExportRequest(BaseModel):
    status: str = ''



def safe(operation, *args):
    try:
        return operation(*args)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception:
        raise HTTPException(503, '号码检测处理暂时失败，请检查文件存储或数据库配置后重试') from None


def router(ready_user, admin_user):
    routes = APIRouter(prefix='/api/phone-detection', tags=['phoneDetection'])

    @routes.get('/settings', response_model=SettingsView, operation_id='phoneSettings')
    def settings(user: User = Depends(ready_user)):
        return safe(service.settings, user)

    @routes.put('/settings', response_model=SettingsView, operation_id='phoneSaveSettings')
    def save_settings(body: Settings, user: User = Depends(admin_user)):
        safe(service.save_settings, body.model_dump(), user)
        return safe(service.settings, user)

    @routes.post('/settings/{provider}/verification', response_model=SettingsView, operation_id='phoneRecordVerification')
    def record_verification(provider: Literal['ALIYUN', 'MIAODAYUN'], body: VerificationRequest,
                            user: User = Depends(admin_user)):
        safe(service.record_verification, provider, body.model_dump(), user)
        return safe(service.settings, user)

    @routes.post('/settings/{provider}/calibration/start', response_model=SettingsView, operation_id='phoneStartCalibration')
    def start_calibration(provider: Literal['ALIYUN', 'MIAODAYUN'], body: CalibrationRequest,
                          user: User = Depends(admin_user)):
        safe(service.start_calibration, provider, body.model_dump(), user)
        return safe(service.settings, user)

    @routes.post('/settings/{provider}/calibration/complete', response_model=SettingsView, operation_id='phoneCompleteCalibration')
    def complete_calibration(provider: Literal['ALIYUN', 'MIAODAYUN'], body: CalibrationCompleteRequest,
                             user: User = Depends(admin_user)):
        safe(service.complete_calibration, provider, body.model_dump(), user)
        return safe(service.settings, user)

    @routes.post('/settings/{provider}/calibration/cancel', response_model=SettingsView, operation_id='phoneCancelCalibration')
    def cancel_calibration(provider: Literal['ALIYUN', 'MIAODAYUN'], body: CalibrationRequest,
                           user: User = Depends(admin_user)):
        safe(service.cancel_calibration, provider, body.model_dump(), user)
        return safe(service.settings, user)

    @routes.get('/settings/{provider}/ledger', response_model=LedgerPage, operation_id='phoneCountLedger')
    def count_ledger(provider: Literal['ALIYUN', 'MIAODAYUN'], page: int = Query(1, ge=1),
                     pageSize: int = Query(50, ge=1, le=100), user: User = Depends(admin_user)):
        return safe(service.count_ledger, user, provider, page, pageSize)

    @routes.post('/settings/attempts/{attempt_id}/settle', response_model=SettingsView, operation_id='phoneSettleCountAttempt')
    def settle_count_attempt(attempt_id: str, body: ManualSettlementRequest, user: User = Depends(admin_user)):
        safe(service.settle_uncertain, attempt_id, body.model_dump(), user)
        return safe(service.settings, user)

    @routes.get('', response_model=History, operation_id='phoneHistory')
    def history(page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=50), ownerId: int | None = Query(None, ge=1), provider: Literal['ALIYUN', 'MIAODAYUN'] | None = Query(None), user: User = Depends(ready_user)):
        return safe(service.history, user, page, pageSize, ownerId, provider)

    @routes.post('', response_model=TaskView, operation_id='phoneUpload')
    def upload(file: UploadFile = File(...), clientKey: str = Form(...), user: User = Depends(ready_user)):
        data = file.file.read(tables.MAX_BYTES + 1)
        task_id = safe(service.create, data, file.filename or '', clientKey, user)
        return safe(service.detail, task_id, user)

    @routes.post('/from-report', response_model=TaskView, operation_id='phoneFromReport')
    def from_report(body: SourceRequest, user: User = Depends(ready_user)):
        report = get_report(body.reportId, None if user.role == 'admin' else user.id)
        if not report:
            raise HTTPException(404, '源报告不存在')
        def load():
            from . import core
            if report.get('output_object_key'):
                storage = get_storage()
                if not storage:
                    raise HTTPException(503, '原报告文件存储未配置')
                data = bytearray()
                for chunk in storage.iter_object(report['output_object_key']):
                    data.extend(chunk)
                    if len(data) > tables.MAX_BYTES:
                        raise ValueError('原报告超过 20MB，请下载后拆分上传')
                return bytes(data)
            path = (core.ROOT / (report.get('output_file') or '')).resolve()
            if not path.is_file() or not core.is_managed_path(path):
                raise HTTPException(410, '原报告文件已不可用，请重新上传')
            if path.stat().st_size > tables.MAX_BYTES:
                raise ValueError('原报告超过 20MB，请下载后拆分上传')
            return path.read_bytes()
        data = safe(load)
        task_id = safe(service.create, data, f'清洗报告{body.reportId}.xlsx', body.clientKey, user, body.reportId)
        return safe(service.detail, task_id, user)

    @routes.get('/{task_id}', response_model=TaskView, operation_id='phoneTask')
    def task(task_id: str, user: User = Depends(ready_user)):
        return safe(service.detail, task_id, user)

    @routes.get('/{task_id}/source-preview', response_model=SheetPreview, operation_id='phoneSourcePreview')
    def source_preview(task_id: str, sheet: str, headerRow: int = Query(1, ge=1, le=100), user: User = Depends(ready_user)):
        return safe(service.source_preview, task_id, user, sheet, headerRow)

    @routes.post('/{task_id}/precheck', response_model=TaskView, operation_id='phonePrecheck')
    def precheck(task_id: str, body: SelectRequest, user: User = Depends(ready_user)):
        safe(service.configure_task, task_id, user, body.sheet, body.headerRow, body.startRow, body.endRow, body.columns, body.provider)
        return safe(service.detail, task_id, user)

    @routes.post('/{task_id}/action', response_model=TaskView, operation_id='phoneAction')
    def action(task_id: str, body: ActionRequest, user: User = Depends(ready_user)):
        # Resolve ownership before validating the confirmation field so inaccessible tasks remain 404.
        safe(service.detail, task_id, user)
        if body.action in {'start', 'resume', 'retry'} and body.provider is None:
            raise HTTPException(422, '开始、继续或重试必须明确确认任务服务商')
        safe(service.action, task_id, user, body.action, body.budgetCents, body.provider,
             body.taskLimitCount, body.configVersion, body.idempotencyKey)
        return safe(service.detail, task_id, user)

    @routes.get('/{task_id}/rows', response_model=Results, operation_id='phoneRows')
    def rows(task_id: str, page: int = Query(1, ge=1), pageSize: int = Query(50, ge=1, le=100), status: str = '', user: User = Depends(ready_user)):
        if status and status not in service.STATUS_LABELS:
            raise HTTPException(400, '未知状态筛选')
        return safe(service.results, task_id, user, page, pageSize, status)

    @routes.post('/{task_id}/export', response_model=ArtifactView, operation_id='phoneExport')
    def export(task_id: str, body: ExportRequest, user: User = Depends(ready_user)):
        if body.status and body.status not in service.STATUS_LABELS:
            raise HTTPException(400, '未知状态筛选')
        return safe(service.export, task_id, user, body.status)

    @routes.get('/{task_id}/artifacts/{artifact_id}', response_model=None, operation_id='phoneDownload')
    def download(task_id: str, artifact_id: str, user: User = Depends(ready_user)):
        name, data = safe(service.download, task_id, artifact_id, user)
        return StreamingResponse(io.BytesIO(data), media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                 headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name)}", 'Cache-Control': 'private, no-store'})

    @routes.post('/{task_id}/clone', response_model=TaskView, operation_id='phoneClone')
    def clone(task_id: str, body: CloneRequest, user: User = Depends(ready_user)):
        task_id = safe(service.clone, task_id, user, body.clientKey)
        return safe(service.detail, task_id, user)

    return routes
