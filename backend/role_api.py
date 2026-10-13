"""Personnel APIs use account ownership for groups and task ownership for review."""
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from . import role_service as service
from .db import User, get_report

class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')

class CreateGroup(Body):
    name: str = Field(min_length=1,max_length=200)
    source: str = Field(min_length=1,max_length=200)

class CommitUpload(Body):
    uploadId: str
    revision: int = Field(ge=1)
    sheet: str = Field(min_length=1,max_length=200)
    headerRow: int = Field(default=1,ge=1,le=200)
    mapping: dict[str,str]
    requestKey: str = Field(min_length=1,max_length=80)

class RuleBody(Body):
    revision: int = Field(ge=1)
    stage: Literal['assignments','aliases']='assignments'
    original: str = Field(min_length=1,max_length=300)
    targetKey: str = Field(default='',max_length=50)
    active: bool=True
    requestKey: str = Field(min_length=1,max_length=80)

class AnalyzeBody(Body):
    groupId: str | None=None
    revision: int | None=Field(default=None,ge=1)

class ReplaceBody(Body):
    groupKey: str=Field(min_length=1,max_length=300)
    targetKey: str=Field(min_length=1,max_length=50)
    analysisVersion: int=Field(ge=1)
    revision: int=Field(ge=1)
    persist: bool=True
    confirm: bool=False
    requestKey: str=Field(min_length=1,max_length=80)

class ExportRolesBody(Body):
    analysisVersion: int=Field(ge=1)
    cleanOnly: bool=False
    requestKey: str=Field(min_length=1,max_length=80)

class BatchReplaceBody(Body):
    groupKeys: list[Annotated[str, Field(min_length=1,max_length=300)]] = Field(min_length=1,max_length=200)
    targetKey: str=Field(min_length=1,max_length=50)
    analysisVersion: int=Field(ge=1)
    revision: int=Field(ge=1)
    persist: bool=True
    requestKey: str=Field(min_length=1,max_length=80)

def safe(fn,*args,**kwargs):
    try:
        return fn(*args,**kwargs)
    except service.RoleError as exc:
        raise HTTPException(exc.status,str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from None

def router(ready_user,owned_task):
    from . import core,mapping_jobs
    from .storage import get_storage
    routes=APIRouter(tags=['personnel'])

    @routes.post('/api/personnel/current')
    def current(user: User=Depends(ready_user)):
        return safe(service.current_group,user)

    @routes.get('/api/personnel/groups')
    def groups(user: User=Depends(ready_user)):
        return safe(service.list_groups,user.id)

    @routes.post('/api/personnel/groups')
    def create(body: CreateGroup,user: User=Depends(ready_user)):
        return safe(service.create_group,user,body.name,body.source)

    @routes.get('/api/personnel/groups/{group_id}')
    def group(group_id: str,user: User=Depends(ready_user)):
        return safe(service.get_group,group_id,user.id)

    @routes.post('/api/personnel/uploads/{kind}')
    def upload(kind: Literal['roster','departments'],file: UploadFile=File(...),user: User=Depends(ready_user)):
        if not (file.filename or '').lower().endswith('.xlsx'):
            raise HTTPException(400,'请上传 XLSX；XLS 请先另存为 XLSX')
        payload=file.file.read(20*1024*1024+1)
        if len(payload)>20*1024*1024:
            raise HTTPException(413,'人员资料不能超过20 MiB，请拆分后上传')
        return safe(service.upload,user.id,kind,file.filename or '资料.xlsx',payload)

    @routes.get('/api/personnel/uploads/{upload_id}')
    def upload_detail(upload_id: str,sheet: str|None=None,headerRow: int=Query(1,ge=1,le=200),user: User=Depends(ready_user)):
        return safe(service.upload_info,upload_id,user.id,sheet,headerRow)

    @routes.post('/api/personnel/groups/{group_id}/imports')
    def commit(group_id: str,body: CommitUpload,user: User=Depends(ready_user)):
        allowed={'name','id','dept','code',*(f'level{i}' for i in range(1,7))}
        if set(body.mapping)-allowed:
            raise HTTPException(400,'存在不支持的人员字段')
        return safe(service.commit_upload,group_id,body.uploadId,body.revision,body.sheet,body.headerRow,body.mapping,body.requestKey,user)

    @routes.get('/api/personnel/groups/{group_id}/staff')
    def staff(group_id: str,q: str=Query('',max_length=100),revision: int|None=Query(None,ge=1),page: int=Query(1,ge=1),pageSize: int=Query(20,ge=1,le=50),user: User=Depends(ready_user)):
        return safe(service.find_staff,group_id,user.id,q,revision,page,pageSize)

    @routes.put('/api/personnel/groups/{group_id}/rules')
    def rules(group_id: str,body: RuleBody,user: User=Depends(ready_user)):
        return safe(service.save_rule,group_id,body.revision,body.stage,body.original,body.targetKey,body.active,body.requestKey,user)

    @routes.post('/api/tasks/{task_id}/roles/prepare')
    def prepare(task_id: str,user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            return safe(service.prepare_task,task,user)

    @routes.post('/api/tasks/{task_id}/roles/analyze')
    def analysis(task_id: str,body: AnalyzeBody,user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            safe(service.analyze_task,task,user,body.groupId,body.revision)
            return safe(service.task_result,task)

    @routes.get('/api/tasks/{task_id}/roles')
    def result(task_id: str,q: str=Query('',max_length=100),pending: bool=True,page: int=Query(1,ge=1),pageSize: int=Query(20,ge=1,le=50),roles: list[str]=Query(default=[],max_length=8),user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            return safe(service.task_result,task,q,pending,page,pageSize,roles)

    @routes.get('/api/tasks/{task_id}/roles/positions')
    def positions(task_id: str,groupKey: str=Query(...,max_length=300),page: int=Query(1,ge=1),pageSize: int=Query(20,ge=1,le=50),user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            return safe(service.group_records,task,groupKey,page,pageSize)

    @routes.post('/api/tasks/{task_id}/roles/replace')
    def replace(task_id: str,body: ReplaceBody,user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            return safe(service.replace_task,task,user,body.groupKey,body.targetKey,body.analysisVersion,body.revision,body.persist,body.requestKey,body.confirm)

    @routes.post('/api/tasks/{task_id}/roles/replace-batch')
    def replace_batch(task_id: str,body: BatchReplaceBody,user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            return safe(service.replace_many,task,user,body.groupKeys,body.targetKey,body.analysisVersion,
                        body.revision,body.persist,body.requestKey)

    @routes.post('/api/tasks/{task_id}/roles/export')
    def export_roles(task_id: str,body: ExportRolesBody,user: User=Depends(ready_user)):
        task=owned_task(task_id,user)
        with mapping_jobs.result_operation(task):
            return safe(service.export_roles,task,body.analysisVersion,body.cleanOnly,body.requestKey)

    @routes.get('/api/reports/{report_id}/roles/download')
    def download(report_id: int,user: User=Depends(ready_user)):
        report=get_report(report_id,None if user.role=='admin' else user.id)
        if not report:
            raise HTTPException(404,'报告不存在')
        artifact=report['report'].get('角色核对文件',{})
        if artifact.get('objectKey'):
            storage=get_storage()
            if storage is None:
                raise HTTPException(503,'文件存储暂不可用')
            return StreamingResponse(storage.iter_object(artifact['objectKey']),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':f"attachment; filename*=UTF-8''{quote('角色信息核对.xlsx')}"})
        path=Path(artifact.get('file',''))
        if not artifact.get('file') or not core.is_managed_path(path) or not path.is_file():
            raise HTTPException(404,'角色核对文件不存在')
        return FileResponse(path,filename='角色信息核对.xlsx')
    return routes
