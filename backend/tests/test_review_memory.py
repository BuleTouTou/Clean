from copy import deepcopy
import uuid
import pytest
from sqlalchemy import select
from backend import core, review_memory as m, unit_service as units, mapping_jobs
from backend.auth import ensure_admin
from backend.db import get_session_factory, User
from backend.tests.test_unit_rules import make_task

@pytest.fixture
def owned(make_task):
    ensure_admin()
    with get_session_factory()() as s: uid=s.scalar(select(User.id).where(User.username=="admin"))
    group=m.create_group(uid,"拆分测试"+uuid.uuid4().hex[:8])
    def new(raws=("7",),gid=None):
        t=make_task(raws,units=("1单元",))
        t.update(id=uuid.uuid4().hex[:12],user_id=uid,username="admin")
        m.attach(t,gid or group["id"])
        return t
    return new,group,uid

def confirm_unit(t,value="7单元",evidence="原始资料核实"):
    units.analyze(t)
    k=next(iter(t["unit_analysis"]["groups"]))
    m.atomic(t,lambda trial:units.confirm(trial,{k:{"mode":"manual","value":value,"evidence":evidence}},"测试员",0))
    return k

def test_two_files_reuse_saved_confirmation_before_export(owned):
    new,g,uid=owned
    a=new();confirm_unit(a)
    b=new();units.analyze(b)
    assert units.summary(b)["manual"]==1 and units.summary(b)["unverified"]==0
    assert len(m.snapshot(b)["used"])==1
    assert b["rows"][0]["源总价"]==500
    assert m.snapshot(b)["used"][0]["sourceTask"]==a["id"]
    with get_session_factory()() as s:
        assert s.scalar(select(m.MemoryEvent).where(m.MemoryEvent.group_id==g["id"]))

def test_account_and_source_isolation(owned):
    new,g,uid=owned;confirm_unit(new())
    other=m.create_group(uid,"其他来源")
    t=new(gid=other["id"]);units.analyze(t)
    assert units.summary(t)["unverified"]==1
    with get_session_factory()() as s,pytest.raises(ValueError):m.group_for(s,uid+999,g["id"])

def test_conflict_never_silently_takes_latest(owned):
    new,g,uid=owned;confirm_unit(new())
    t=new();t["review_memory"]["rules"]={} # user cancels the matching rule for a deliberate correction
    confirm_unit(t,"8单元","第二份证据")
    b=new();units.analyze(b)
    assert units.summary(b)["unverified"]==1
    assert m.snapshot(b)["conflicts"]

def test_revision_conflict_keeps_task_unchanged(owned):
    new,g,uid=owned;a=new();b=new();confirm_unit(a)
    units.analyze(b);old=deepcopy(b["unit_confirmations"])
    k=next(iter(b["unit_analysis"]["groups"]))
    with pytest.raises(mapping_jobs.MappingJobError):
        m.atomic(b,lambda trial:units.confirm(trial,{k:{"mode":"manual","value":"8单元","evidence":"依据"}},"审查",0))
    assert b["unit_confirmations"]==old

def test_retry_is_idempotent_and_preserves_time(owned):
    new,g,uid=owned;t=new();k=confirm_unit(t)
    before=m.groups(uid)[0]["revision"]
    with get_session_factory()() as s: old=deepcopy(s.get(m.MemoryGroup,g["id"]).data)
    m.atomic(t,lambda trial:units.confirm(trial,{k:{"mode":"manual","value":"7单元","evidence":"原始资料核实"}},"测试员",0))
    with get_session_factory()() as s: assert s.get(m.MemoryGroup,g["id"]).data==old
    assert m.groups(uid)[0]["revision"]==before

def test_dict_branch_change_invalidates_but_unrelated_alias_does_not(owned):
    new,g,uid=owned;confirm_unit(new())
    t=new();t["_dictionary_snapshot"]["version"]+=1
    t["_dictionary_snapshot"]["aliasRevision"]+=1
    units.analyze(t);assert units.summary(t)["manual"]==1
    b=new();b["_dictionary_snapshot"]["unit_catalog"]["by_identity"]["estate-a"]["5号楼"].add("7单元")
    units.analyze(b);assert units.summary(b)["unverified"]==1

def test_disable_affects_future_tasks_only(owned):
    new,g,uid=owned;confirm_unit(new());pinned=new()
    with get_session_factory()() as s:
        data=s.get(m.MemoryGroup,g["id"]).data
        rid=next(iter(data["rules"].values()))[0]["id"]
    def disable(data):
        d=deepcopy(data)
        for vs in d["rules"].values():
            for r in vs:
                if r["id"]==rid:r["disabled"]=True
        return d
    m.commit_data(uid,g["id"],1,disable,{"type":"disable"})
    units.analyze(pinned);assert units.summary(pinned)["manual"]==1
    later=new();units.analyze(later);assert units.summary(later)["unverified"]==1

def test_split_source_never_auto_converts_one_to_zero(owned):
    new,g,uid=owned;t=new(("1",))
    t["_dictionary_snapshot"]["unit_catalog"]["by_identity"]["estate-a"]["5号楼"]={"无单元"}
    units.analyze(t);item=units.page(t,state="all")["items"][0]
    assert item["final"]=="1单元" and item["status"]=="pending"
    with pytest.raises(ValueError,match="完整来源"):
        units.confirm(t,{item["key"]:{"mode":"dictionary","value":"0单元"}},"审查",0)
    m.atomic(t,lambda trial:units.confirm(trial,{item["key"]:{"mode":"manual","value":"0单元","evidence":"已核实完整原始来源，整栋无单元"}},"审查",0))
    later=new(("1",));later["_dictionary_snapshot"]["unit_catalog"]["by_identity"]["estate-a"]["5号楼"]={"无单元"}
    units.analyze(later);assert units.summary(later)["unverified"]==1

def test_estate_and_custom_building_reuse(owned,monkeypatch):
    new,g,uid=owned;t=new()
    e=next(iter(t["estate_auto"].values()))["estate"]
    key=core.community_decision_key("陌生来源小区","A1楼")
    t["rows"][0].update(源小区="陌生来源小区",源栋座="A1楼")
    t["estate_auto"]={}
    t["estate_reviews"]=[{"key":key,"raw":"陌生来源小区","rawBuilding":"A1楼","candidates":[e],"selected":e["candidate_id"],"selectionMethod":"manual","rows":[2]}]
    core.building_review(t,{key:e["candidate_id"]})
    bk=t["building_reviews"][0]["key"]
    m.atomic(t,lambda trial:core.confirm_buildings(trial,{bk:"A1号楼"},{bk:"custom"}))
    b=new();b["rows"][0].update(源小区="陌生来源小区",源栋座="A1楼");b["estate_auto"]={}
    core.estate_review(b)
    assert b["estate_auto"][key]["method"]=="已复用历史确认"
    reviews=core.building_review(b,{})
    assert reviews[0]["confirmed"] and reviews[0]["selected"]=="A1号楼"
    assert reviews[0]["selectionKind"]=="custom"
    assert len(m.snapshot(b)["used"])==2


def test_api_management_history_preview_and_cancel(owned,monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.db import save_report
    new,g,uid=owned;t=new();confirm_unit(t)
    core.TASKS[t["id"]]=t
    monkeypatch.setattr("backend.dictionary_service.dictionary_snapshot",lambda *args,**kwargs:t["_dictionary_snapshot"])
    report={"原始文件名":"memory-source.xlsx","任务开始时间":core.utc_now_iso(),"完成时间":core.utc_now_iso(),"清洗规则":core.rule_snapshot(t)}
    rid=save_report(uid,t["id"],"sale",report,None,0)
    with TestClient(app) as c:
        assert c.get("/api/review-memory/groups").status_code==401
        assert c.post("/api/auth/login",json={"username":"admin","password":"test-admin-password"}).status_code==200
        assert c.get("/api/review-memory/groups/unknown").status_code==400
        p=c.get(f"/api/review-memory/history/{rid}")
        assert p.status_code==200 and len(p.json()["items"])==1
        other=m.create_group(uid,"history"+uuid.uuid4().hex[:8])
        imported=c.post(f'/api/review-memory/groups/{other["id"]}/import',json={"revision":0,"reportId":rid})
        assert imported.status_code==200 and imported.json()["imported"]==1
        rows=c.get(f'/api/review-memory/groups/{other["id"]}').json()
        assert len(rows["items"])==1
        r=rows["items"][0]
        assert c.put(f'/api/review-memory/groups/{other["id"]}',json={"revision":1,"id":r["id"],"disabled":True}).status_code==200
        assert c.get(f'/api/review-memory/tasks/{t["id"]}').json()["groupId"]==g["id"]
    core.TASKS.pop(t["id"])
