"""Owned memory management and fail-closed historical preview."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from . import review_memory as m, core, mapping_jobs
from .db import TaskReport, get_session_factory

class GroupRequest(BaseModel):
    name: str = Field(min_length=1,max_length=100)
class ChangeRequest(BaseModel):
    revision: int
    id: str
    disabled: bool = True
class ImportRequest(BaseModel):
    revision: int
    reportId: int

def router(ready_user,owned_task):
    r=APIRouter(prefix="/api/review-memory",tags=["确认记忆"])
    def guard(fn):
        try: return fn()
        except mapping_jobs.MappingJobError as e: raise HTTPException(status_code=409,detail=str(e))
        except ValueError as e: raise HTTPException(status_code=400,detail=str(e))
    @r.get("/groups",operation_id="listReviewMemoryGroups")
    def groups(user=Depends(ready_user)):
        return {"items":m.groups(user.id)}
    @r.post("/groups",operation_id="createReviewMemoryGroup")
    def create(body:GroupRequest,user=Depends(ready_user)):
        return guard(lambda:m.create_group(user.id,body.name))
    @r.get("/groups/{gid}",operation_id="getReviewMemoryGroup")
    def detail(gid:str,q:str=Query(default="",max_length=100),user=Depends(ready_user)):
        def run():
            with get_session_factory()() as s:
                g=m.group_for(s,user.id,gid)
                items=[v for vs in g.data["rules"].values() for v in vs if q.casefold() in str(v).casefold()]
                return {"id":gid,"name":g.name,"revision":g.revision,"items":items}
        return guard(run)
    @r.put("/groups/{gid}",operation_id="changeReviewMemory")
    def change(gid:str,body:ChangeRequest,user=Depends(ready_user)):
        def run():
            def transform(data):
                data=m.copy.deepcopy(data)
                found=False
                for items in data["rules"].values():
                    for v in items:
                        if v["id"]==body.id: v["disabled"]=body.disabled;found=True
                if not found: raise ValueError("记忆不存在")
                return data
            return {"revision":m.commit_data(user.id,gid,body.revision,transform,{"type":"disable" if body.disabled else "enable","id":body.id})}
        return guard(run)
    @r.get("/tasks/{task_id}",operation_id="getTaskReviewMemory")
    def task_detail(task_id:str,user=Depends(ready_user)):
        if task_id not in core.TASKS:
            return m.snapshot({})  # retained legacy tasks predate scoped memory
        task=owned_task(task_id,user)
        return m.snapshot(task)
    @r.post("/tasks/{task_id}/cancel",operation_id="cancelTaskReviewMemory")
    def cancel(task_id:str,user=Depends(ready_user)):
        task=owned_task(task_id,user)
        def run():
            with mapping_jobs.input_change(task):
                if task.get("last_export"): raise ValueError("已导出任务请新建批次")
                task.pop("review_memory",None);task["memory_usage"]={};task["memory_conflicts"]={}
                task.pop("_memory_branch_cache",None)
                task.pop("estate_review_groups",None)
                task.pop("building_reviews",None)
            mapping_jobs.submit(task,task["mapping"])
            return {"ok":True}
        return guard(run)
    @r.get("/history",operation_id="listMyReviewMemoryHistory")
    def recent_history(user=Depends(ready_user)):
        with get_session_factory()() as s:
            reports=s.scalars(select(TaskReport).where(TaskReport.user_id==user.id,TaskReport.kind=="sale").order_by(TaskReport.id.desc()).limit(100))
            return {"items":[{"id":v.id,"name":v.original_name,"taskId":v.task_id} for v in reports]}

    def history(uid,report_id):
        with get_session_factory()() as s:
            report=s.get(TaskReport,report_id)
            if not report or report.user_id!=uid: raise ValueError("历史批次不存在或无权查看")
            rules=report.report_json.get("清洗规则",{})
            records=rules.get("确认记忆",{}).get("confirmedRecords",[])
            from .dictionary_service import dictionary_snapshot
            temp={"managed_dictionary":True,"_dictionary_snapshot":dictionary_snapshot()}
            candidates=[] if records else [*rules.get("小区匹配",[]),*rules.get("栋座匹配",[])]
            candidates=[v for v in candidates if v.get("是否人工确认")]
            valid=[v for v in records if v.get("version")==m.VERSION and v.get("fingerprint")==m.branch(temp,v.get("estateId")) and v.get("mode")!="unmatched" and v.get("stage") in {"estate","building","unit"}]
            return {"reportId":report_id,"sourceTask":report.task_id,"items":valid,"candidates":candidates,"requiresReview":len(records)-len(valid)+len(candidates),"message":"旧报告缺少稳定身份和确认依据，需重新核对后保存" if not records else "导入后仅影响新建批次"}
    @r.get("/history/{report_id}",operation_id="previewHistoricalReviewMemory")
    def preview(report_id:int,user=Depends(ready_user)):
        return guard(lambda:history(user.id,report_id))
    @r.post("/groups/{gid}/import",operation_id="importHistoricalReviewMemory")
    def publish(gid:str,body:ImportRequest,user=Depends(ready_user)):
        def run():
            records=history(user.id,body.reportId)["items"]
            return {"revision":m.commit_data(user.id,gid,body.revision,lambda d:m.merge_records(d,records),{"type":"history-import","reportId":body.reportId}),"imported":len(records)}
        return guard(run)
    return r
