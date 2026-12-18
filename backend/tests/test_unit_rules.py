from __future__ import annotations

from pathlib import Path
import io
import time
from copy import deepcopy

import openpyxl
import pytest
from fastapi.testclient import TestClient

from backend import core, mapping_jobs, unit_rules as rules, unit_service as service
from backend.app import app


@pytest.mark.parametrize("raw,units,source,unknown,final,status", [
    ("1", ["10单元", "11单元"], ["1"], 0, "1单元", "pending"),
    ("7", ["1单元", "2单元"], ["7"], 0, "7单元", "pending"),
    ("10", ["10单元", "11单元"], ["10"], 0, "10单元", "auto"),
    ("0单元", ["无单元"], ["0"], 0, "0单元", "auto"),
    (0, ["无单元"], ["0"], 0, "0单元", "auto"),
    ("1单元", ["无单元"], ["1"], 0, "0单元", "auto"),
    ("1单元", ["无单元"], ["1", "2"], 0, "1单元", "pending"),
    ("1单元", ["无单元"], ["1"], 1, "1单元", "pending"),
    ("1单元", ["1单元"], ["1"], 0, "1单元", "auto"),
    ("1单元", [""], ["1"], 0, "1单元", "pending"),
    ("", ["无单元"], [], 1, "", "pending"),
    ("1", ["无单元", "1单元"], ["1"], 0, "1单元", "auto"),
    ("0", ["无单元", "1单元"], ["0"], 0, "0单元", "auto"),
    ("1", ["2单元"], ["1"], 0, "1单元", "pending"),
    ("11", ["十一单元"], ["11"], 0, "十一单元", "auto"),
    ("北", ["北楼"], ["北"], 0, "北楼", "auto"),
    ("甲", ["甲单元", "甲楼"], ["甲"], 0, "甲", "pending"),
    ("A", ["A1单元"], ["A"], 0, "A单元", "pending"),
    ("1", ["底商", "商铺"], ["1"], 0, "1单元", "pending"),
    ("2", ["无单元"], ["2"], 0, "2单元", "pending"),
])
def test_prd_unit_cases(raw, units, source, unknown, final, status):
    result = rules.decide(raw, units, source, unknown)
    assert result["final"] == final
    assert result["status"] == status
    assert bool(result["issues"]) == (status != "auto")


@pytest.mark.parametrize("raw,buildings,phase,expected", [
    ("八区1号楼", ["8区1号楼"], "", ["8区1号楼"]),
    ("三期2", ["三期2#"], "三期", ["三期2#"]),
    ("三期2", ["2号楼"], "三期", ["2号楼"]),
    ("十三栋", ["13号楼"], "", ["13号楼"]),
    ("10号院1号楼", ["7号院1号楼"], "", []),
    ("10号院1号楼", ["1号楼"], "", []),
    ("1、5、7号楼", ["7号楼"], "", []),
    ("1-3栋", ["1号楼", "3号楼"], "", []),
    ("15", ["5号楼"], "", []),
    ("1", ["二里1号楼", "二里11号楼"], "二里", ["二里1号楼"]),
    (" ０１ 栋 ", ["二里1号楼"], "二里", ["二里1号楼"]),
    ("十一幢", ["二里11号楼"], "二里", ["二里11号楼"]),
    ("1号楼", ["3期1号楼"], "三期", ["3期1号楼"]),
    ("A1座", ["东区A1号楼"], "东区", ["东区A1号楼"]),
    ("1", ["10号院1号楼"], "10号院", ["10号院1号楼"]),
    ("1", ["二里1号楼"], "", []),
    ("1", ["三里1号楼"], "二里", []),
    ("三里1", ["二里1号楼"], "二里", []),
    ("10号院1号楼", ["7号院1号楼"], "7号院", []),
    ("1", ["21号楼"], "2", []),
    ("1", ["1号楼", "二里1号楼"], "二里", ["1号楼", "二里1号楼"]),
    ("1", ["二里1号楼", "二里1栋"], "二里", ["二里1号楼", "二里1栋"]),
])
def test_building_identity_guards(raw, buildings, phase, expected):
    assert rules.matching_buildings(raw, buildings, phase) == expected


@pytest.fixture
def make_task(monkeypatch, tmp_path):
    headers = ["房源编号", "小区", "城区", "商圈", "栋幢", "单元", "总价(万)", "委托日期", "等级"]
    workbook = openpyxl.Workbook()
    workbook.active.title = "房源"
    workbook.active.append(headers)
    template = tmp_path / "template.xlsx"
    workbook.save(template)
    monkeypatch.setattr(core, "template_info", lambda _kind: {"path": template, "headers": headers, "signature": "unit-test"})
    monkeypatch.setattr(core, "OUTPUTS", tmp_path / "outputs")
    monkeypatch.setattr(core, "get_storage", lambda: None)
    monkeypatch.setattr(core, "register_download", lambda _p: "unit-download")
    reports = []
    monkeypatch.setattr(core, "save_report", lambda *_args: reports.append(_args) or 55)
    monkeypatch.setattr(core, "jload", lambda _p, default: default)

    def make(raws, units=("无单元",), building="5号楼", estate_id="estate-a", district="朝阳"):
        e = {"楼盘": "测试花园", "期名": "一期", "行政区": district, "商圈": "样例商圈", "stable_id": estate_id}
        e = core.prepare_estate(e)
        rows = [{"_row": i + 2, "源小区": "测试花园", "源栋座": building, "源单元": raw, "源总价": 500}
                for i, raw in enumerate(raws)]
        dictionary = {building: set(units)}
        catalog = {"by_identity": {estate_id: dictionary}, "by_estate": {"测试花园": dictionary},
                   "by_estate_phase": {(core.estate_norm("测试花园", True), core.estate_norm("一期", True)): dictionary}}
        return {"id": "unit-test", "kind": "sale", "managed_dictionary": True, "unit_rules_version": rules.VERSION,
                "user_id": 1, "username": "unit-test", "template_signature": "unit-test",
                "original_name": "sample.xlsx", "started": core.utc_now_iso(), "entrust_date": "2026-10-07", "source_key": "unit-test",
                "mapping": {"源小区": "小区", "源栋座": "栋幢", "源单元": "单元", "源总价": "总价(万)"},
                "rows": rows, "building_reviews": [], "estate_reviews": [],
                "estate_auto": {core.community_decision_key("测试花园", building): {"estate": e, "method": "测试确认", "confidence": 1}},
                "_dictionary_snapshot": {"version": 11, "sourceVersion": 21, "aliasRevision": 31, "unit_catalog": catalog, "estates": [e]},
                "reports": reports}
    return make


def test_confirmed_phase_prefix_skips_review_and_flows_into_export(make_task):
    current = make_task(["1"], units=("1单元",), building="二里1号楼")
    e = current["_dictionary_snapshot"]["estates"][0]
    e.update(楼盘="行宫园", 期名="二里")
    e.update(core.prepare_estate(e))
    current["rows"][0].update(源小区="行宫园二里", 源栋座="1")
    assert core.estate_review(current)[0] == []
    assert core.building_review(current, {}) == []
    service.analyze(current)
    result = service.row_result(current, 2)
    assert result["building"] == "二里1号楼"
    assert result["covered"] and result["buildingIssues"] == []
    assert result["status"] == "auto"
    exported = core.build_output(current)
    assert exported["report"]["阻断异常数量"] == 0
    building_audit = next(a for a in exported["report"]["审计记录"] if a["字段名称"] == "栋幢")
    assert building_audit["原始值"] == "1" and building_audit["最终值"] == "二里1号楼"
    assert not building_audit["是否人工确认"]
    workbook = openpyxl.load_workbook(exported["file"], data_only=True)
    records = list(workbook["房源"].values)
    assert records[1][records[0].index("小区")] == "行宫园二里"
    assert records[1][records[0].index("栋幢")] == "二里1号楼"
    assert not records[1][records[0].index("未匹配原因")]


def test_phase_prefix_conflict_still_requires_building_review(make_task):
    current = make_task(["1"], units=("1单元",), building="二里1号楼")
    e = current["_dictionary_snapshot"]["estates"][0]
    e["期名"] = "二里"
    current["_dictionary_snapshot"]["unit_catalog"]["by_identity"][e["stable_id"]]["1号楼"] = {"1单元"}
    current["rows"][0]["源栋座"] = "1"
    current["estate_auto"] = {core.community_decision_key("测试花园", "1"):
        {"estate": e, "method": "测试确认", "confidence": 1}}
    review = core.building_review(current, {})[0]
    assert set(review["candidates"]) == {"1号楼", "二里1号楼"}
    assert not review["confirmed"] and review["selected"] == ""
    service.analyze(current)
    assert service.row_result(current, 2)["buildingIssues"] == ["栋座无法确认"]


@pytest.mark.parametrize("kind,selected", [("unmatched", ""), ("custom", "人工核实1座")])
def test_phase_prefix_auto_match_preserves_saved_manual_decision(make_task, kind, selected):
    current = make_task(["1"], building="二里1号楼")
    e = current["_dictionary_snapshot"]["estates"][0]
    e["期名"] = "二里"
    current["rows"][0]["源栋座"] = "1"
    current["estate_auto"] = {core.community_decision_key("测试花园", "1"):
        {"estate": e, "method": "测试确认", "confidence": 1}}
    current["building_reviews"] = [{"key": core.building_decision_key(e, "1"),
        "selectionKind": kind, "selected": selected, "confirmed": True}]
    review = core.building_review(current, {})[0]
    assert review["confirmed"] and review["selectionKind"] == kind and review["selected"] == selected
    service.analyze(current)
    result = service.row_result(current, 2)
    assert result["building"] == selected and not result["covered"]


def test_whole_source_count_deduplicates_spellings_and_rows(make_task):
    current = make_task(["1", "1单元", "1 单元", "一单元"])
    original = deepcopy(current["rows"])
    service.analyze(current)
    assert service.summary(current) == {"auto": 4, "manual": 0, "unverified": 0, "totalRows": 4,
        "totalGroups": 4, "dictionaryVersion": {"version": 11, "sourceVersion": 21, "aliasRevision": 31}, "ruleVersion": "1.0"}
    assert all(service.row_result(current, row["_row"])["final"] == "0单元" for row in current["rows"])
    assert current["rows"] == original
    assert service.page(current, state="all", page_size=1)["items"][0]["sourceUnitCount"] == 1
    assert service.detail(current, service.page(current, state="all")["items"][0]["key"])["sourceRows"] == [2, 3, 4, 5]


@pytest.mark.parametrize("raws", [["1", "2"], ["1", ""], ["1", "待定"], ["0", "1"]])
def test_multiple_or_unknown_source_units_prevent_conversion_even_if_filtered(make_task, raws):
    current = make_task(raws)
    service.analyze(current)
    result = service.page(current, q="1", state="all", page_size=1)["items"][0]
    assert result["final"] == "1单元" and result["status"] == "pending"
    with pytest.raises(ValueError, match="只有一个已知单元"):
        service.confirm(current, {result["key"]: {"mode": "dictionary", "value": "0单元"}}, "reviewer", 0)


def test_empty_value_and_zero_are_distinct(make_task):
    current = make_task([0, "0", "0单元", None])
    service.analyze(current)
    assert service.summary(current)["auto"] == 3
    assert service.summary(current)["unverified"] == 1
    assert service.row_result(current, 5)["final"] == ""


def test_district_identity_not_merged(make_task):
    current = make_task(["1"])
    other = make_task(["2"], estate_id="estate-b", district="海淀")
    other["rows"][0].update(_row=3, 源小区="另一来源名")
    decision = next(iter(other["estate_auto"].values()))
    current["estate_auto"][core.community_decision_key("另一来源名", "5号楼")] = decision
    current["_dictionary_snapshot"]["unit_catalog"]["by_identity"].update(other["_dictionary_snapshot"]["unit_catalog"]["by_identity"])
    current["rows"].extend(other["rows"])
    service.analyze(current)
    assert service.row_result(current, 2)["final"] == "0单元"
    assert service.row_result(current, 3)["final"] == "2单元"
    assert len(current["unit_analysis"]["stats"]) == 2


def test_missing_phase_does_not_fall_back_to_another_phase(make_task):
    current = make_task(["1"])
    current["_dictionary_snapshot"]["unit_catalog"]["by_identity"] = {}
    result = service.analyze(current)
    group = next(iter(result["groups"].values()))
    assert not group["covered"] and group["status"] == "pending"


def test_review_atomic_validation_idempotency_revision_and_manual_coverage(make_task):
    current = make_task(["7", "8"], units=("1单元", "2单元"))
    service.analyze(current)
    first, second = service.page(current)["items"]
    with pytest.raises(ValueError, match="核实依据"):
        service.confirm(current, {first["key"]: {"mode": "manual", "value": "7单元", "evidence": "实地核对"},
                                 second["key"]: {"mode": "manual", "value": "8单元"}}, "user", 0)
    assert current["unit_confirmations"] == {}
    change = {first["key"]: {"mode": "manual", "value": "7单元", "evidence": "实地核对"}}
    service.confirm(current, change, "user", 0)
    saved = deepcopy(current["unit_confirmations"])
    service.confirm(current, change, "user", 0)
    assert current["unit_confirmations"] == saved
    result = service.detail(current, first["key"])
    assert result["coverage"] == "uncovered" and result["status"] == "manual" and result["issues"] == []
    with pytest.raises(mapping_jobs.MappingJobError, match="已变化"):
        service.confirm(current, {second["key"]: {"mode": "unmatched"}}, "other", 0)
    service.confirm(current, {second["key"]: {"mode": "unmatched"}}, "user", 1)
    assert service.summary(current)["manual"] == 1 and service.summary(current)["unverified"] == 1


def test_export_preserves_other_issues_reports_identity_and_is_idempotent(make_task):
    current = make_task(["0单元", "1单元"])
    current["rows"][0]["源总价"] = ""
    result = core.build_output(current)
    assert result["report"]["阻断异常数量"] == 2
    assert result["report"]["单元核验统计"]["auto"] == 1
    audit = [a for a in result["report"]["审计记录"] if a["字段名称"] == "单元"]
    assert len(audit) == 2
    assert audit[0]["原始值"] == audit[0]["最终值"] == "0单元"
    assert audit[0]["楼盘ID"] == "estate-a" and audit[0]["规则版本"] == "1.0"
    assert result["exceptions"][0]["异常"] == "完全缺失总价(万)"
    assert core.build_output(current) == result and len(current["reports"]) == 1
    clean = core.build_output(current, True)
    assert clean["report"]["最终输出记录数"] == 0
    assert openpyxl.load_workbook(Path(clean["file"]), read_only=True).active.max_row == 1
    assert openpyxl.load_workbook(Path(result["file"]), read_only=True).active.max_row == 3


def test_export_zero_single_unit_and_saved_review_roundtrip(make_task):
    current = make_task(["1", "1单元"])
    output = core.build_output(current)
    assert output["report"]["阻断异常数量"] == 0
    ws = openpyxl.load_workbook(next((core.OUTPUTS / current["id"]).glob("*.xlsx")), read_only=True)["房源"]
    rows = list(ws.values)
    assert [r[rows[0].index("单元")] for r in rows[1:]] == ["0单元", "0单元"]
    assert output["report"]["单元统计依据"]


def test_input_invalidation_and_background_operation_guards(make_task):
    current = make_task(["1"])
    service.analyze(current)
    first = service.page(current, state="all")["items"][0]
    service.confirm(current, {first["key"]: {"mode": "dictionary", "value": "0单元"}}, "user", 0)
    service.invalidate(current)
    assert "unit_analysis" not in current and "unit_confirmations" not in current
    current["_unit_running"] = True
    with pytest.raises(mapping_jobs.MappingJobError, match="单元正在分析"):
        with mapping_jobs.result_operation(current):
            pass


def test_legacy_and_rental_batch_remain_unenabled(make_task):
    current = make_task(["1"])
    current.pop("unit_rules_version")
    assert not service.enabled(current)
    current.update(unit_rules_version="1.0", kind="rent")
    assert not service.enabled(current)


def test_api_analysis_page_save_readback_and_account_isolation(make_task):
    from backend.app import ready_user
    from backend.db import User
    current = make_task(["7"], units=("1单元", "2单元"))
    current["user_id"] = 990
    core.TASKS[current["id"]] = current
    user = User(id=990, username="reviewer", name="核对员", role="user", must_change_password=False)
    app.dependency_overrides[ready_user] = lambda: user
    try:
        with TestClient(app) as client:
            started = client.post(f'/api/tasks/{current["id"]}/unit-analysis')
            assert started.status_code in (200, 202), started.text
            for _ in range(200):
                status = client.get(f'/api/tasks/{current["id"]}/unit-analysis').json()
                if status["state"] not in ("queued", "processing") and not current.get("_unit_running"):
                    break
                time.sleep(.005)
            assert status["state"] == "complete", status
            page = client.get(f'/api/tasks/{current["id"]}/unit-review').json()
            item = page["items"][0]
            detail = client.get(f'/api/tasks/{current["id"]}/unit-review/{item["key"]}').json()
            assert detail["rows"] == [2]
            body = {"revision": page["revision"], "changes": {item["key"]: {"mode": "manual", "value": "7单元", "evidence": "现场核实"}}}
            saved = client.put(f'/api/tasks/{current["id"]}/unit-review', json=body)
            assert saved.status_code == 200, saved.text
            assert client.put(f'/api/tasks/{current["id"]}/unit-review', json=body).status_code == 200
            readback = client.get(f'/api/tasks/{current["id"]}/unit-review?state=manual').json()
            assert readback["items"][0]["coverage"] == "uncovered"
            assert readback["summary"]["manual"] == 1
            user.id = 991
            assert client.get(f'/api/tasks/{current["id"]}/unit-review').status_code == 404
            assert client.get(f'/api/tasks/{current["id"]}/unit-analysis').status_code == 404
    finally:
        app.dependency_overrides.clear()
        core.TASKS.pop(current["id"], None)


def test_new_sale_workflow_upload_review_export_and_rental_flag(make_task, monkeypatch):
    from backend.app import ready_user
    from backend.db import User
    from backend import dictionary_service
    sample = make_task(["1", "1单元"])
    monkeypatch.setattr(dictionary_service, "dictionary_snapshot", lambda version=None: sample["_dictionary_snapshot"])
    user = User(id=992, username="e2e", name="核对员", role="user", must_change_password=False)
    app.dependency_overrides[ready_user] = lambda: user
    book = openpyxl.Workbook()
    book.active.title = "源表"
    book.active.append(["源小区", "源栋座", "源单元", "源总价"])
    for row in sample["rows"]:
        book.active.append([row[name] for name in ["源小区", "源栋座", "源单元", "源总价"]])
    payload = io.BytesIO()
    book.save(payload)
    try:
        with TestClient(app) as client:
            created = client.post('/api/task', json={"kind": "sale"}).json()
            assert created["unitRulesEnabled"]
            tid = created["taskId"]
            uploaded = client.post('/api/upload', content=payload.getvalue(), headers={"X-Task-Id": tid, "X-Filename": "unit-source.xlsx"})
            assert uploaded.status_code == 200, uploaded.text
            assert client.post('/api/select-sheet', json={"taskId": tid, "sheet": "源表", "headerRow": 1}).status_code == 200
            mapped = client.post('/api/mapping', json={"taskId": tid, "mapping": sample["mapping"]})
            assert mapped.status_code == 200, mapped.text
            choices = {b["key"]: g["candidates"][0]["id"] for g in mapped.json()["reviews"] for b in g["buildings"]}
            reviewed = client.post('/api/building-review', json={"taskId": tid, "selected": choices})
            assert reviewed.status_code == 200 and not reviewed.json()["reviews"]
            assert client.post('/api/building-confirm', json={"taskId": tid, "persistRules": False}).status_code == 200
            client.post(f'/api/tasks/{tid}/unit-analysis')
            for _ in range(200):
                status = client.get(f'/api/tasks/{tid}/unit-analysis').json()
                if status["state"] == "complete" and not core.TASKS[tid].get("_unit_running"):
                    break
                time.sleep(.005)
            units = client.get(f'/api/tasks/{tid}/unit-review?state=all').json()
            assert units["summary"]["auto"] == 2 and all(g["final"] == "0单元" for g in units["items"])
            recovery = client.get(f'/api/tasks/{tid}/building-review').json()
            assert recovery["unitRulesEnabled"] and recovery["unitAnalysisReady"]
            exported = client.post('/api/export', json={"taskId": tid}).json()
            assert exported["report"]["最终输出记录数"] == 2 and exported["report"]["阻断异常数量"] == 0
            assert Path(exported["report"]["原始上传文件"]["本地路径"]).read_bytes() == payload.getvalue()
            assert client.post('/api/export', json={"taskId": tid}).json()["downloadUrl"] == exported["downloadUrl"]
            assert not client.post('/api/task', json={"kind": "rent"}).json()["unitRulesEnabled"]
            monkeypatch.setenv("UNIT_RULES_ENABLED", "false")
            assert not client.post('/api/task', json={"kind": "sale"}).json()["unitRulesEnabled"]
    finally:
        app.dependency_overrides.clear()


def test_pinned_dictionary_changes_only_after_explicit_refresh(make_task, monkeypatch):
    from backend import dictionary_service
    task = make_task(["1"])
    service.analyze(task)
    saved = deepcopy(task["unit_analysis"])
    newer = deepcopy(task["_dictionary_snapshot"])
    newer["version"] = 12
    newer["unit_catalog"]["by_identity"]["estate-a"]["5号楼"] = {"1单元"}
    monkeypatch.setattr(dictionary_service, "dictionary_snapshot", lambda version=None: newer)
    assert service.row_result(task, 2)["final"] == "0单元"
    assert task["unit_analysis"] == saved
    def submit(current, mapping):
        assert current["_dictionary_snapshot"]["version"] == 12
        for key in mapping_jobs.DOWNSTREAM_KEYS:
            current.pop(key, None)
    monkeypatch.setattr(mapping_jobs, "submit", submit)
    assert service.refresh_dictionary(task) == {"changed": True}
    assert "unit_analysis" not in task and "building_reviews" not in task
    task["building_reviews"] = []
    task["estate_auto"] = make_task(["1"])["estate_auto"]
    service.analyze(task)
    assert service.row_result(task, 2)["final"] == "1单元"
    assert service.refresh_dictionary(task) == {"changed": False}
    assert task["unit_analysis"]["dictionaryVersion"]["version"] == 12


def test_refresh_queue_failure_preserves_all_confirmed_results(make_task, monkeypatch):
    from backend import dictionary_service
    current = make_task(["7"], ("1单元",))
    service.analyze(current)
    key = service.page(current)["items"][0]["key"]
    service.confirm(current, {key: {"mode": "manual", "value": "7单元", "evidence": "核实"}}, "核对员")
    original = dict(current)
    newer = dict(current["_dictionary_snapshot"], version=12)
    monkeypatch.setattr(dictionary_service, "dictionary_snapshot", lambda version=None: newer)
    def fail(*args):
        raise mapping_jobs.MappingJobError("队列已满", 429)
    monkeypatch.setattr(mapping_jobs, "submit", fail)
    with pytest.raises(mapping_jobs.MappingJobError):
        service.refresh_dictionary(current)
    assert current == original


def test_unconfirmed_estate_has_unit_audit_and_preserves_issue(make_task):
    current = make_task(["7"])
    current["estate_auto"] = {}
    result = core.build_output(current)
    audit = [a for a in result["report"]["审计记录"] if a["字段名称"] == "单元"]
    assert len(audit) == 1 and audit[0]["核验状态"] == "pending"
    assert audit[0]["最终值"] == "7单元"


def test_paged_large_source_unit_set_is_bounded_but_evidence_is_complete(make_task):
    current = make_task([str(i) for i in range(200)], ("无单元",))
    service.analyze(current)
    page = service.page(current)
    assert len(page["items"]) == 20
    assert all(len(g["sourceUnits"]) == 50 and g["sourceUnitCount"] == 200 for g in page["items"])
    assert len(service.detail(current, page["items"][0]["key"])["sourceUnits"]) == 200


@pytest.mark.parametrize("source_phase,dictionary_phase", [("三期","3期"),("十一区","11区"),("八区","8区")])
def test_complete_chinese_phase_numbers_match_with_fixed_identity(make_task, source_phase, dictionary_phase):
    current=make_task(["1"])
    e=current["_dictionary_snapshot"]["estates"][0]
    e["期名"]=dictionary_phase
    catalog=current["_dictionary_snapshot"]["unit_catalog"]
    catalog["phases_by_estate"]={core.estate_norm("测试花园",True):{core.estate_norm(dictionary_phase,True):catalog["by_identity"]["estate-a"]}}
    catalog["phase_labels"]={core.estate_norm("测试花园",True):{core.estate_norm(dictionary_phase,True):dictionary_phase}}
    catalog["by_estate_norm"]={core.estate_norm("测试花园",True):catalog["by_identity"]["estate-a"]}
    catalog["by_estate_phase"]={(core.estate_norm("测试花园",True),core.estate_norm(dictionary_phase,True)):catalog["by_identity"]["estate-a"]}
    current["rows"][0]["源小区"]="测试花园"+source_phase
    reviews,errors=core.estate_review(current)
    assert not errors and not reviews
    assert next(iter(core.confirmed_estates(current).values()))["estate"]["期名"]==dictionary_phase


def test_new_estate_auto_match_rejects_partial_building_number(make_task):
    current=make_task(["1"],building="5号楼")
    current["rows"][0]["源栋座"]="15号楼"
    catalog=current["_dictionary_snapshot"]["unit_catalog"]
    catalog.update(by_estate_norm={core.estate_norm("测试花园",True):catalog["by_identity"]["estate-a"]}, phases_by_estate={},phase_labels={})
    reviews,errors=core.estate_review(current)
    assert not errors and reviews and not current["estate_auto"]


def test_resolving_unit_preserves_unrelated_original_source_issues(make_task):
    current=make_task(["0单元"])
    current["rows"][0]["未匹配原因"]="单元无法确认；业主电话待补充，面积待核实；完全缺失总价(万)"
    result=core.build_output(current)
    assert result["exceptions"][0]["异常"]=="业主电话待补充；面积待核实"
    assert current["rows"][0]["未匹配原因"].startswith("单元无法确认")
    assert rules.retained_source_issues("单元为空，待核对；栋座字典未覆盖，单元未核验")==[]


def test_building_audit_uses_building_confirmation_separately_from_units(make_task):
    current=make_task(["1"],("1单元",))
    decision=next(iter(current["estate_auto"].values()))
    current["estate_auto"]={"测试花园":decision}
    current["rows"][0]["源栋座"]="5"
    current["building_reviews"]=[{"key":core.building_decision_key(decision["estate"],"5"),"selected":"5号楼","confirmed":True,"selectionKind":"dictionary"}]
    result=core.build_output(current)
    audit=result["report"]["审计记录"]
    assert next(a for a in audit if a["字段名称"]=="栋幢")["是否人工确认"]
    assert not next(a for a in audit if a["字段名称"]=="单元")["是否人工确认"]
