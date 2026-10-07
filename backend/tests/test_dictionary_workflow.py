"""Exercise one dictionary version across the complete cleaning workflow."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import openpyxl
import pytest

from backend import core, dictionary_service, mapping_jobs
from backend.tests.test_estate_phase_review import unit_catalog


@pytest.fixture
def published_dictionary(monkeypatch):
    def estate(name, aliases, stable_id):
        row = {
            "楼盘": name, "期名": "一期", "行政区": "朝阳", "商圈": "示例商圈",
            "别名": aliases, "stable_id": stable_id,
        }
        return {**row, "candidate_id": core.estate_candidate_id(row)}

    def snapshot(version, first_aliases, second_aliases, buildings):
        estates = [estate("晨曦花园", first_aliases, "morning"),
                   estate("海棠花园", second_aliases, "begonia")]
        catalog = unit_catalog([
            (row["楼盘"], row["期名"], building, unit)
            for row in estates for building, unit in buildings
        ])
        catalog["by_identity"] = {
            row["stable_id"]: catalog["by_estate_phase"][
                (core.estate_norm(row["楼盘"], True), core.estate_norm(row["期名"], True))
            ] for row in estates
        }
        catalog["identity_estates"] = estates
        return {"version": version, "sourceVersion": 500 + version,
                "aliasRevision": 800 + version, "estates": estates, "unit_catalog": catalog}

    versions = {
        101: snapshot(101, "来源晨曦名、用户晨曦名一、用户晨曦名二", "旧海棠名",
                      [("1号楼", "1单元"), ("1栋", "1单元")]),
        102: snapshot(102, "新版晨曦名", "新版海棠名", [("9号楼", "2单元")]),
    }
    active = {"version": 101}
    requests = []

    def load(version=None):
        requests.append(version)
        return versions[active["version"] if version is None else version]

    monkeypatch.setattr(dictionary_service, "dictionary_snapshot", load)
    monkeypatch.setattr(core, "jload", lambda _path, default: default)
    return active, versions, requests


def task(names, building="1号楼"):
    return {
        "id": "dictionary-workflow", "managed_dictionary": True,
        "mapping": {"来源小区": "小区", "来源栋座": "栋幢", "来源单元": "单元",
                    "来源总价": "总价(万)"},
        "rows": [{"_row": index + 2, "来源小区": name, "来源栋座": building,
                  "来源单元": "1", "来源总价": 500}
                 for index, name in enumerate(names)],
    }


def test_every_effective_alias_is_used_and_new_tasks_receive_the_new_version(published_dictionary):
    active, versions, requests = published_dictionary
    current = task(["来源晨曦名", "用户晨曦名一", "用户晨曦名二一期"])
    groups, errors = core.estate_review(current)

    assert not groups and not errors
    assert len(current["estate_auto"]) == 3
    assert {decision["estate"]["candidate_id"] for decision in current["estate_auto"].values()} == {
        core.estate_candidate_id(versions[101]["estates"][0])
    }
    assert current["dictionary_version"] == 101

    active["version"] = 102
    fresh = task(["新版晨曦名"], building="9号楼")
    assert core.estate_review(fresh) == ([], [])
    assert fresh["dictionary_version"] == 102
    assert fresh["estate_auto"][core.community_decision_key("新版晨曦名", "9号楼")][
        "estate"]["candidate_id"] == core.estate_candidate_id(versions[101]["estates"][0])
    assert requests == [None, None]


def test_search_add_building_review_and_export_keep_the_original_version(
    published_dictionary, monkeypatch, tmp_path,
):
    active, versions, requests = published_dictionary
    current = task(["待核对项目"], building="1")
    groups, errors = core.estate_review(current)
    assert len(groups) == 1 and not errors
    group_key = groups[0]["key"]
    active["version"] = 102

    results = core.search_estate_dictionary(current, group_key, "旧海棠名")
    assert results["total"] == 1
    assert results["items"][0]["outputName"] == "海棠花园一期"
    assert core.search_estate_dictionary(current, group_key, "新版海棠名")["total"] == 0
    candidate_id = core.estate_candidate_id(versions[101]["estates"][1])
    added = core.add_estate_dictionary_candidate(current, group_key, candidate_id)
    assert candidate_id in added["buildings"][0]["candidateIds"]

    choices = {review["key"]: candidate_id for review in current["estate_reviews"]}
    reviews = core.building_review(current, choices)
    assert len(reviews) == 1
    assert set(reviews[0]["candidates"]) == {"1号楼", "1栋"}
    assert reviews[0]["allowCustom"] is False
    core.confirm_buildings(current, {reviews[0]["key"]: "1号楼"},
                          {reviews[0]["key"]: "dictionary"})

    headers = ["小区", "城区", "商圈", "栋幢", "单元", "总价(万)", "委托日期", "等级"]
    workbook = openpyxl.Workbook()
    workbook.active.title = "房源"
    workbook.active.append(headers)
    template = tmp_path / "template.xlsx"
    workbook.save(template)
    workbook.close()
    monkeypatch.setattr(core, "template_info", lambda _kind: {
        "path": template, "headers": headers, "signature": "workflow-template",
    })
    monkeypatch.setattr(core, "OUTPUTS", tmp_path / "outputs")
    monkeypatch.setattr(core, "get_storage", lambda: None)
    monkeypatch.setattr(core, "register_download", lambda _path: "workflow-download")
    monkeypatch.setattr(core, "save_report", lambda *_args: 123)
    current.update(kind="sale", template_signature="workflow-template", user_id=1,
                   username="workflow-test", source_key="workflow-source",
                   entrust_date="2026-10-07", started="2026-10-07T00:00:00Z",
                   original_name="workflow.xlsx")
    exported = core.build_output(current)
    output = next((tmp_path / "outputs" / current["id"]).glob("*.xlsx"))
    result = openpyxl.load_workbook(output, read_only=True, data_only=True)
    rows = result["房源"].iter_rows(values_only=True)
    output_headers = next(rows)
    record = dict(zip(output_headers, next(rows)))
    result.close()

    assert record["小区"] == "海棠花园一期"
    assert record["栋幢"] == "1号楼"
    assert record["单元"] == "1单元"
    assert not record["未匹配原因"]
    assert exported["report"]["阻断异常数量"] == 0
    metadata = {"version": 101, "sourceVersion": 601, "aliasRevision": 901}
    assert exported["report"]["楼盘字典版本"] == metadata
    assert exported["report"]["清洗规则"]["楼盘字典版本"] == metadata
    serialized = json.dumps(exported["report"], ensure_ascii=False)
    assert "unit_catalog" not in serialized
    assert "_dictionary_snapshot" not in serialized
    assert requests == [None]


def test_mapping_worker_publishes_the_pin_and_keeps_it_after_input_and_mapping_changes(
    published_dictionary, monkeypatch,
):
    active, _versions, requests = published_dictionary
    current = task(["用户晨曦名一"])
    mapping = current.pop("mapping")
    monkeypatch.setattr(mapping_jobs, "slots", threading.BoundedSemaphore(4))
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(mapping_jobs, "executor", executor)
        first = mapping_jobs.submit(current, mapping).result(timeout=5)
        assert not first["reviews"] and first["autoCount"] == 1
        assert current["dictionary_version"] == 101
        assert current["_dictionary_snapshot"]["version"] == 101

        active["version"] = 102
        changed_mapping = {**mapping, "备注": "__ignore__"}
        second = mapping_jobs.submit(current, changed_mapping).result(timeout=5)
        assert not second["reviews"] and second["autoCount"] == 1
        assert current["dictionary_version"] == 101

        with mapping_jobs.input_change(current):
            mapping_jobs.invalidate(current)
            current["rows"] = [{"_row": 2, "来源小区": "用户晨曦名二",
                                "来源栋座": "1号楼"}]
        third = mapping_jobs.submit(current, mapping).result(timeout=5)
        assert not third["reviews"] and third["autoCount"] == 1
        assert current["dictionary_version"] == 101
        assert requests == [None]


def test_a_task_with_only_version_metadata_reloads_that_version(published_dictionary):
    active, _versions, requests = published_dictionary
    active["version"] = 102
    current = task(["用户晨曦名一"])
    current["dictionary_version"] = 101

    assert core.estate_review(current) == ([], [])
    assert current["_dictionary_snapshot"]["version"] == 101
    assert requests == [101]


def test_a_confirmed_source_rename_keeps_the_historical_candidate_rule(
    published_dictionary, monkeypatch,
):
    active, versions, _requests = published_dictionary
    active["version"] = 102
    renamed = versions[102]["estates"][0]
    historical_id = renamed["candidate_id"]
    renamed["楼盘"] = "晨曦新城"
    raw_name = "以前使用的来源名称"
    key = core.community_decision_key(raw_name, "9号楼")
    monkeypatch.setattr(core, "jload", lambda _path, _default: {
        "estates": {key: {"candidateId": historical_id, "outputName": "晨曦花园一期"}},
    })
    current = task([raw_name], building="9号楼")

    assert core.estate_review(current) == ([], [])
    chosen = current["estate_auto"][key]
    assert chosen["estate"]["candidate_id"] == historical_id
    assert chosen["estate"]["match_name"] == "晨曦新城一期"
    assert chosen["method"] == "已确认栋座规则"


def test_managed_buildings_stay_with_their_strict_estate_identity(published_dictionary):
    _active, versions, _requests = published_dictionary
    morning = versions[101]["estates"][0]
    other = {**morning, "楼盘": "晨曦 花园", "行政区": "海淀", "别名": "另一楼盘别名",
             "stable_id": "other"}
    other.pop("candidate_id")
    other["candidate_id"] = core.estate_candidate_id(other)
    catalog = unit_catalog([
        (morning["楼盘"], "一期", "1号楼", "1单元"),
        (other["楼盘"], "一期", "9号楼", "2单元"),
    ])
    catalog["by_identity"] = {"morning": {"1号楼": {"1单元"}},
                              "other": {"9号楼": {"2单元"}}}
    versions[101]["estates"] = [morning, other]
    versions[101]["unit_catalog"] = catalog
    catalog["identity_estates"] = [morning, other]
    current = task(["来源晨曦名"], building="9号楼")

    groups, errors = core.estate_review(current)

    assert not errors and len(groups) == 1
    assert not current["estate_auto"]
    review = current["estate_reviews"][0]
    candidate = next(item for item in review["candidates"] if item["stable_id"] == "morning")
    assert candidate["buildingState"] == "incompatible"
    building_reviews = core.building_review(current, {review["key"]: morning["candidate_id"]})
    assert len(building_reviews) == 1
    assert building_reviews[0]["allowCustom"] is True
    assert "9号楼" not in building_reviews[0]["candidates"]
    assert building_reviews[0]["suggestionBasis"].find("1号楼") >= 0


def test_same_name_and_phase_in_different_districts_keep_separate_building_decisions(
    published_dictionary,
):
    _active, versions, _requests = published_dictionary
    morning = versions[101]["estates"][0]
    morning["别名"] += "、共享晨曦名"
    other = {**morning, "行政区": "海淀", "别名": "海淀晨曦名、共享晨曦名", "stable_id": "other"}
    other.pop("candidate_id")
    other["candidate_id"] = core.estate_candidate_id(other)
    catalog = unit_catalog([
        (morning["楼盘"], "一期", "1号楼", "1单元"),
        (other["楼盘"], "一期", "9座", "2单元"),
    ])
    catalog["by_identity"] = {"morning": {"1号楼": {"1单元"}},
                              "other": {"9座": {"2单元"}}}
    catalog["identity_estates"] = [morning, other]
    versions[101]["estates"] = [morning, other]
    versions[101]["unit_catalog"] = catalog
    current = task(["来源晨曦名", "海淀晨曦名"], building="3")
    assert not core.estate_review(current)[1]
    choices = {
        review["key"]: morning["candidate_id"] if review["raw"] == "来源晨曦名" else other["candidate_id"]
        for review in current["estate_reviews"]
    }

    reviews = core.building_review(current, choices)

    assert len(reviews) == 2
    assert len({review["key"] for review in reviews}) == 2
    assert {review["suggested"] for review in reviews} == {"3号楼", "3座"}
    first = next(review for review in reviews if review["suggested"] == "3号楼")
    core.confirm_buildings(current, {first["key"]: "3号楼"}, {first["key"]: "custom"})
    assert first["confirmed"] and first["selected"] == "3号楼"
    second = next(review for review in reviews if review["suggested"] == "3座")
    assert not second["confirmed"] and second["selected"] == ""

    regenerated = core.building_review(current, choices)
    assert next(review for review in regenerated if review["key"] == first["key"])["selected"] == "3号楼"
    assert next(review for review in regenerated if review["key"] == second["key"])["selected"] == ""

    shared = task(["共享晨曦名", "共享晨曦名"])
    shared["rows"][1]["来源栋座"] = "9座"
    assert core.estate_review(shared) == ([], [])
    assert shared["estate_auto"][core.community_decision_key("共享晨曦名", "1号楼")][
        "estate"]["stable_id"] == "morning"
    assert shared["estate_auto"][core.community_decision_key("共享晨曦名", "9座")][
        "estate"]["stable_id"] == "other"
