"""Authenticated management API; all import/publish/restore endpoints require admins."""
from pathlib import Path
from typing import Literal
from urllib.parse import quote
import tempfile

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from . import dictionary_service as service
from .db import User


class AliasRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt = Field(ge=1)
    extraAliases: list[str] = Field(max_length=100)
    sourceOverride: str | None
    acknowledgedConflicts: list[str] = Field(default_factory=list, max_length=100)


class Resolution(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['keep_user', 'use_source', 'manual', 'confirm', 'map', 'new']
    value: str | None = None
    estateId: str | None = None


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    baseVersion: StrictInt = Field(ge=1)
    resolutions: dict[str, Resolution] = Field(default_factory=dict)


class UndoRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt = Field(ge=1)
    acknowledgedConflicts: list[str] = Field(default_factory=list, max_length=100)


def safe(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except service.DictionaryError as exc:
        raise HTTPException(exc.status, exc.detail) from None
    except Exception:
        # Source file/database failures should never expose paths, connection details or credentials.
        raise HTTPException(503, {'message': '字典处理暂时失败，请检查文件存储或数据库状态后重试'}) from None


def _receive(upload, directory, kind):
    if upload is None:
        return None
    if not (upload.filename or '').lower().endswith('.xlsx'):
        raise HTTPException(400, {'message': '字典来源文件须为 .xlsx'})
    name = Path((upload.filename or f'{kind}.xlsx').replace('\\', '/')).name
    source_directory = Path(directory) / kind
    source_directory.mkdir()
    path = source_directory / name
    limit = 100 * 1024 * 1024
    size = 0
    with path.open('wb') as stream:
        while chunk := upload.file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, {'message': '单份字典文件不能超过 100 MiB'})
            stream.write(chunk)
    if size == 0:
        raise HTTPException(400, {'message': '字典来源文件为空'})
    return path


def router(ready_user, admin_user):
    routes = APIRouter(prefix='/api/dictionary', tags=['estateDictionary'])

    @routes.get('', operation_id='dictionaryList')
    def listing(q: str = Query('', max_length=200), district: str = Query('', max_length=200),
        businessArea: str = Query('', max_length=200), phase: str = Query('', max_length=200),
        page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=50), includeInactive: bool = False,
        user: User = Depends(ready_user)):
        return safe(service.list_dictionary, q, district, businessArea, phase, page, pageSize, includeInactive)

    @routes.get('/versions', operation_id='dictionaryVersions')
    def versions(user: User = Depends(admin_user)):
        return safe(service.list_versions)

    @routes.post('/imports/preview', operation_id='dictionaryImportPreview')
    def import_preview(estateFile: UploadFile | None = File(None), unitFile: UploadFile | None = File(None),
        useCurrentEstate: bool = Form(False), useCurrentUnit: bool = Form(False), user: User = Depends(admin_user)):
        with tempfile.TemporaryDirectory(prefix='dictionary-import-') as directory:
            estate = _receive(estateFile, directory, 'estate')
            unit = _receive(unitFile, directory, 'unit')
            return safe(service.create_preview, user, estate, unit, useCurrentEstate, useCurrentUnit)

    @routes.get('/imports/{batch_id}', operation_id='dictionaryImportDetail')
    def import_detail(batch_id: str, user: User = Depends(admin_user)):
        return safe(service.get_preview, batch_id)

    @routes.post('/imports/{batch_id}/refresh', operation_id='dictionaryImportRefresh')
    def import_refresh(batch_id: str, user: User = Depends(admin_user)):
        return safe(service.refresh_preview, batch_id)

    @routes.post('/imports/{batch_id}/publish', operation_id='dictionaryImportPublish')
    def publish(batch_id: str, body: PublishRequest, user: User = Depends(admin_user)):
        resolutions = {key: value.model_dump(exclude_none=True) for key, value in body.resolutions.items()}
        return safe(service.publish_preview, batch_id, body.baseVersion, resolutions, user)

    @routes.post('/versions/{version_id}/restore-preview', operation_id='dictionaryRestorePreview')
    def restore_preview(version_id: int, user: User = Depends(admin_user)):
        return safe(service.create_restore_preview, version_id, user)

    @routes.get('/versions/{version_id}/files/{kind}', operation_id='dictionarySourceDownload')
    def source_download(version_id: int, kind: Literal['estate', 'unit'], user: User = Depends(admin_user)):
        name, chunks = safe(service.version_file, version_id, kind)
        return StreamingResponse(chunks, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name)}"})

    @routes.get('/{estate_id}', operation_id='dictionaryRecord')
    def record(estate_id: str, user: User = Depends(ready_user)):
        return safe(service.get_record, estate_id)

    @routes.put('/{estate_id}/aliases', operation_id='dictionarySaveAliases')
    def save_alias(estate_id: str, body: AliasRequest, user: User = Depends(ready_user)):
        return safe(service.save_aliases, estate_id, body.revision, body.extraAliases, body.sourceOverride, user, body.acknowledgedConflicts)

    @routes.post('/{estate_id}/undo/{event_id}', operation_id='dictionaryUndoAliasChange')
    def undo(estate_id: str, event_id: str, body: UndoRequest, user: User = Depends(ready_user)):
        return safe(service.undo_alias_change, estate_id, event_id, body.revision, user, body.acknowledgedConflicts)

    return routes
