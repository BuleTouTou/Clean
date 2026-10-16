"""Account/source-scoped, revisioned confirmations. Never copy listing facts."""
from __future__ import annotations
import copy
import hashlib
import json
import uuid
from sqlalchemy import select, update
from .db import Base, get_session_factory, get_database_url, get_engine, json_type
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import String, Integer, ForeignKey
from . import core, mapping_jobs, unit_rules

class MemoryGroup(Base):
    __tablename__ = "review_memory_groups"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    revision: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(json_type)
    updated_at: Mapped[str] = mapped_column(String(40))

class MemoryEvent(Base):
    __tablename__ = "review_memory_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("review_memory_groups.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(json_type)
    created_at: Mapped[str] = mapped_column(String(40))

VERSION = "1"
def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def group_for(s, uid, gid):
    g=s.get(MemoryGroup,gid)
    if not g or g.user_id != uid: raise ValueError("资料来源组不存在或无权访问")
    return g

def ensure_schema():
    if get_database_url().startswith("sqlite"):
        Base.metadata.create_all(get_engine(),tables=[MemoryGroup.__table__,MemoryEvent.__table__])

def groups(uid):
    ensure_schema()
    with get_session_factory()() as s:
        return [{"id":g.id,"name":g.name,"revision":g.revision} for g in s.scalars(select(MemoryGroup).where(MemoryGroup.user_id==uid).order_by(MemoryGroup.updated_at.desc()))]

def create_group(uid, name):
    ensure_schema()
    name=name.strip()
    if not name or len(name)>100: raise ValueError("请填写不超过100字的资料来源组名称")
    with get_session_factory()() as s, s.begin():
        g=MemoryGroup(id=uuid.uuid4().hex,user_id=uid,name=name,revision=0,data={"rules":{}},updated_at=core.utc_now_iso())
        s.add(g)
        return {"id":g.id,"name":name,"revision":0}

def attach(task, gid, enabled=True):
    task["memory_scoped"]=True  # also suppress the old unowned global decisions when disabled
    if not enabled or task["kind"]!="sale": return
    with get_session_factory()() as s, s.begin():
        g=group_for(s,task["user_id"],gid)
        g.updated_at=core.utc_now_iso()
        task["review_memory"]={"groupId":g.id,"name":g.name,"revision":g.revision,"writeRevision":g.revision,"rules":copy.deepcopy(g.data["rules"])}
    task["memory_usage"]={}
    task["memory_conflicts"]={}

def branch(task, estate_id):
    d=core.task_dictionary_snapshot(task)
    stamp=d.get("version")
    if task.get("_memory_dictionary_stamp")!=stamp or "_memory_estate_index" not in task:
        task["_memory_dictionary_stamp"]=stamp
        task["_memory_estate_index"]={e.get("stable_id"):e for e in d["estates"]}
        related_index={}
        for e in d["estates"]:
            related_index.setdefault(tuple(e.get(k,"") for k in ("楼盘","行政区","商圈")),[]).append(e)
        task["_memory_related_estates"]=related_index
        task["_memory_branch_cache"]={}
    estate=task["_memory_estate_index"].get(estate_id)
    if not estate: return ""
    cache=task.setdefault("_memory_branch_cache",{})
    if estate_id not in cache:
        buildings=d["unit_catalog"].get("by_identity",{}).get(estate_id,{})
        related=[]
        for e in task["_memory_related_estates"].get(tuple(estate.get(k,"") for k in ("楼盘","行政区","商圈")),[]):
            bs=d["unit_catalog"].get("by_identity",{}).get(e.get("stable_id"),{})
            related.append([e.get("stable_id"),e.get("期名",""),sorted(bs)])
        cache[estate_id]=digest([VERSION,unit_rules.VERSION,[estate.get(k,"") for k in ("stable_id","楼盘","期名","行政区","商圈")],sorted(related),{b:sorted(str(u) for u in us) for b,us in sorted(buildings.items())}])
    return cache[estate_id]

def lookup(task, stage, key):
    m=task.get("review_memory")
    if not m: return None
    token=stage+":"+key
    candidates=[v for v in m["rules"].get(token,[]) if not v.get("disabled")]
    if not candidates: return None
    valid=[v for v in candidates if v["fingerprint"]==branch(task,v["estateId"])]
    if len(valid)!=1 or len(candidates)!=1:
        task.setdefault("memory_conflicts",{})[token]="历史结论冲突或相关字典已变化，请重新核对"
        return None
    return valid[0]

def used(task, record, rows):
    task.setdefault("memory_usage",{})[record["id"]]={**record,"rowCount":len(rows),"memoryRevision":task["review_memory"]["revision"]}

def flush_usage(task):
    m=task.get("review_memory")
    if not m: return
    with get_session_factory()() as s, s.begin():
        group_for(s,task["user_id"],m["groupId"])
        for r in task.get("memory_usage",{}).values():
            eid=digest([task["id"],r["id"],m["revision"]])[:32]
            if not s.get(MemoryEvent,eid):
                s.add(MemoryEvent(id=eid,group_id=m["groupId"],revision=m["revision"],data={"action":{"type":"reuse","taskId":task["id"]},"record":r},created_at=core.utc_now_iso()))

def building_key(task, key, row_numbers):
    from .unit_service import mapped_sources, mapped_value
    stamp=(id(task.get("rows")),digest(task.get("mapping",{})))
    cached=task.get("_memory_origin_cache")
    if not cached or cached[0]!=stamp:
        sources=mapped_sources(task)
        index={row["_row"]:(mapped_value(row,sources.get("小区",[])),mapped_value(row,sources.get("栋幢",[]))) for row in task.get("rows",[])}
        task["_memory_origin_cache"]=(stamp,index)
    origins=sorted({task["_memory_origin_cache"][1][n] for n in row_numbers if n in task["_memory_origin_cache"][1]})
    return key+"|source:"+digest(origins)

def unit_key(group):
    return digest([group[k] for k in ("estateId","phase","building","rawCommunity","rawBuilding","rawUnit")])

def apply_units(task):
    if not task.get("review_memory"): return
    for g in task["unit_analysis"]["groups"].values():
        r=lookup(task,"unit",unit_key(g))
        if not r:
            if "unit:"+unit_key(g) in task.get("memory_conflicts",{}):
                g.update(status="pending",issues=["历史记忆待核对"],basis="相关字典变化或历史确认冲突")
            continue
        # A split file never establishes full-source cardinality. Keep 1->0 pending.
        if unit_rules.identity(g["rawUnit"])=="1" and unit_rules.identity(r["value"])=="0": continue
        trial=dict(task); trial["unit_confirmations"]={}
        try:
            from .unit_service import confirm
            confirm(trial,{g["key"]:{"mode":r["mode"],"value":r["value"],"evidence":r["evidence"]}},r["actor"])
        except ValueError: continue
        task["unit_confirmations"][g["key"]]={**trial["unit_confirmations"][g["key"]],"memoryId":r["id"],"confirmedAt":r["confirmedAt"],"evidence":r["evidence"]}
        used(task,r,g["rows"])
    flush_usage(task)

def record(task, stage, key, estate_id, value, mode, evidence, raw, rows):
    fp=branch(task,estate_id)
    if not fp: return None
    return {"stage":stage,"key":key,"estateId":estate_id,"estateName":core.estate_output_name(task["_memory_estate_index"][estate_id]),"fingerprint":fp,"value":value,"mode":mode,"evidence":evidence,"raw":raw,"rowCount":len(rows),"sourceTask":task["id"],"sourceName":task.get("original_name",task.get("filename","")),"actor":task.get("username",""),"confirmedAt":core.utc_now_iso(),"version":VERSION}

def collect(task):
    result=[]
    for r in task.get("estate_reviews",[]):
        e=core.resolve_estate_candidate(r.get("candidates",[]),r.get("selected",""))
        if e:
            result.append(record(task,"estate",r["key"],e.get("stable_id",""),e.get("stable_id",""),"manual",core.selection_method_label(r.get("selectionMethod")),r.get("raw","")+" / "+r.get("rawBuilding",""),r.get("rows",[])))
    decisions=core.confirmed_estates(task)
    estate_ids={core.estate_output_name(d["estate"]):d["estate"].get("stable_id","") for d in decisions.values()}
    for r in task.get("building_reviews",[]):
        if r.get("confirmed") and r.get("selectionKind") in {"custom","dictionary"} and not r.get("memoryId"):
            result.append(record(task,"building",building_key(task,r["key"],r.get("rows",[])),r.get("estateId") or estate_ids.get(r["estate"],""),r["selected"],r["selectionKind"],"人工保存栋座确认；字典未覆盖" if r["selectionKind"]=="custom" else "人工选择字典栋座",r.get("raw",""),r.get("rows",[])))
    for key,c in task.get("unit_confirmations",{}).items():
        if c["mode"]=="unmatched" or c.get("memoryId"): continue
        g=task["unit_analysis"]["groups"][key]
        result.append(record(task,"unit",unit_key(g),g["estateId"],c["value"],c["mode"],c["evidence"],g["rawCommunity"]+" / "+g["rawBuilding"]+" / "+g["rawUnit"],g["rows"]))
    return [r for r in result if r]

def merge_records(data, records):
    data=copy.deepcopy(data)
    for r in records:
        items=data["rules"].setdefault(r["stage"]+":"+r["key"],[])
        signature=lambda v: [v[k] for k in ("value","mode","evidence","fingerprint")]
        if not any(not old.get("disabled") and signature(old)==signature(r) for old in items):
            items.append({**r,"id":uuid.uuid4().hex,"disabled":False})
    return data

def commit_data(uid,gid,revision,transform,action):
    with get_session_factory()() as s, s.begin():
        g=group_for(s,uid,gid)
        data=transform(g.data)
        if data==g.data: return g.revision
        if revision!=g.revision: raise mapping_jobs.MappingJobError("资料来源组已变化，请重新选择来源组或新建任务；本次输入保留",409)
        now=core.utc_now_iso()
        changed=s.execute(update(MemoryGroup).where(MemoryGroup.id==gid,MemoryGroup.revision==revision).values(data=data,revision=revision+1,updated_at=now)).rowcount
        if changed!=1: raise mapping_jobs.MappingJobError("确认记忆已变化，请重新加载；本次输入保留",409)
        s.add(MemoryEvent(id=uuid.uuid4().hex,group_id=gid,revision=revision+1,data={"action":action,"snapshot":data},created_at=now))
        return revision+1

def atomic(task, operation):
    if not task.get("review_memory"):
        return operation(task)
    trial=dict(task)
    for k in ("estate_reviews","building_reviews","unit_confirmations","review_memory","memory_usage","memory_conflicts"):
        if k in task: trial[k]=copy.deepcopy(task[k])
    result=operation(trial)
    m=trial["review_memory"]
    records=collect(trial)
    m["writeRevision"]=commit_data(task["user_id"],m["groupId"],m["writeRevision"],lambda data:merge_records(data,records),{"type":"confirmation","taskId":task["id"]})
    trial["memory_saved_records"]=records
    task.clear();task.update(trial)
    return result

def snapshot(task):
    m=task.get("review_memory",{})
    return {"groupId":m.get("groupId"),"groupName":m.get("name"),"revision":m.get("revision"),"used":list(task.get("memory_usage",{}).values()),"conflicts":task.get("memory_conflicts",{}),"confirmedRecords":task.get("memory_saved_records",[])}
