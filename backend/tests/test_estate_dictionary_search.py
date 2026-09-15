from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import core
from backend.app import app, ready_user
from backend.tests.test_estate_phase_review import unit_catalog


def estate(name, alias=""):
    return {"楼盘": name, "别名": alias, "行政区": "西城区", "商圈": "阜成门", "期名": ""}


def task(*buildings):
    return {"mapping": {"小区": "小区", "栋座": "栋幢"}, "rows": [
        {"_row": i + 2, "小区": "百万庄", "栋座": building} for i, building in enumerate(buildings)
    ]}


@pytest.fixture
def dictionary(monkeypatch):
    estates = [estate("百万庄"), estate("百万庄北里"), estate("百万庄生肖区")]
    estates += [estate(f"百万庄{i}号院") for i in range(1, 14)]
    estates += [estate(f"其他楼盘{i:02d}", "外部别名") for i in range(25)]
    catalog = unit_catalog([
        ("百万庄", "", "99号楼", ""),
        ("百万庄北里", "", "7号楼", ""),
        ("百万庄生肖区", "", "丑区20-23单元", ""),
        ("其他楼盘24", "", "7号楼", ""),
    ])
    monkeypatch.setattr(core, "load_estates", lambda: estates)
    monkeypatch.setattr(core, "load_unit_catalog", lambda: catalog)
    monkeypatch.setattr(core, "jload", lambda path, default: default)
    return estates


def test_exact_uncovered_expands_all_related_and_ranks_coverage(dictionary):
    current = task("7号楼", "丑区")
    groups, _ = core.estate_review(current)
    candidates = groups[0]["candidates"]
    assert len(candidates) == 16  # Related estates must not be cut to eight.
    assert candidates[0]["estate"] == "百万庄北里"
    assert candidates[0]["coverageCount"] == 1
    assert candidates[0]["canApplyAll"] is False
    assert next(c for c in candidates if c["estate"] == "百万庄")["coverageCount"] == 0
    assert not current["estate_auto"]
    assert all(not r["selected"] for r in current["estate_reviews"])


@pytest.mark.parametrize("kind", ["sale", "rent"])
@pytest.mark.parametrize("name", ["幸福家园", "绿洲", "星河小区"])
def test_common_rule_applies_to_every_community_and_business_kind(monkeypatch, kind, name):
    estates = [estate(name)] + [estate(f"{name}{i}号院") for i in range(1, 13)]
    monkeypatch.setattr(core, "load_estates", lambda: estates)
    monkeypatch.setattr(core, "load_unit_catalog", lambda: unit_catalog([
        (name, "", "99号楼", ""), (f"{name}12号院", "", "7号楼", ""),
    ]))
    monkeypatch.setattr(core, "jload", lambda path, default: default)
    current = task("7号楼")
    current["kind"] = kind
    current["rows"][0]["小区"] = name
    group = core.estate_review(current)[0][0]
    assert len(group["candidates"]) == 13
    assert group["candidates"][0]["estate"] == f"{name}12号院"
    assert group["candidates"][0]["coverageCount"] == 1
    assert not current["estate_auto"]


def test_exact_covered_stays_automatic_and_saved_choice_wins(dictionary, monkeypatch):
    current = task("99号楼", "7号楼")
    core.estate_review(current)
    assert len(current["estate_auto"]) == 1
    assert len(current["estate_reviews"]) == 1
    key = core.community_decision_key("百万庄", "7号楼")
    saved = {"estates": {key: core.estate_candidate_id(estate("百万庄"))}}
    monkeypatch.setattr(core, "jload", lambda path, default: saved)
    core.estate_review(current)
    assert current["estate_auto"][key]["estate"]["楼盘"] == "百万庄"


def test_global_search_is_read_only_paginated_alias_aware_and_ranked(dictionary):
    current = task("7号楼")
    group = core.estate_review(current)[0][0]
    before = deepcopy(current)
    first = core.search_estate_dictionary(current, group["key"], "外部别名", 1, 20)
    second = core.search_estate_dictionary(current, group["key"], "外部别名", 2, 20)
    assert first["total"] == 25
    assert len(first["items"]) == 20 and len(second["items"]) == 5
    assert first["items"][0]["estate"] == "其他楼盘24"
    assert len({c["id"] for c in first["items"] + second["items"]}) == 25
    assert core.search_estate_dictionary(current, group["key"], "不存在")["total"] == 0
    assert current == before


def test_added_candidate_can_be_selected_and_keeps_prior_decisions(dictionary):
    current = task("7号楼", "丑区")
    group = core.estate_review(current)[0][0]
    first = current["estate_reviews"][0]
    first["selected"] = core.estate_candidate_id(estate("百万庄北里"))
    first["selectionMethod"] = "manual"
    candidate_id = core.estate_candidate_id(estate("其他楼盘24"))
    updated = core.add_estate_dictionary_candidate(current, group["key"], candidate_id)
    assert all(candidate_id in b["candidateIds"] for b in updated["buildings"])
    assert first["selected"] == core.estate_candidate_id(estate("百万庄北里"))
    assert first["selectionMethod"] == "manual"
    snapshot = deepcopy(current)
    assert core.add_estate_dictionary_candidate(current, group["key"], candidate_id) == updated
    assert current == snapshot
    with pytest.raises(ValueError, match="候选无效"):
        core.add_estate_dictionary_candidate(current, group["key"], "forged")
    assert current == snapshot
    choices = {r["key"]: candidate_id for r in current["estate_reviews"]}
    with pytest.raises(ValueError, match="安全条件"):
        core.apply_estate_selections(current, choices, {k: "batch-all" for k in choices})
    reviews = core.building_review(current, choices, {k: "batch-manual" for k in choices})
    assert len(reviews) == 1 and reviews[0]["raw"] == "丑区"
    assert reviews[0]["allowCustom"] and not reviews[0]["confirmed"]


def test_api_search_add_confirm_and_ownership(dictionary, monkeypatch):
    current = task("7号楼")
    current.update(user_id=987, entrust_date="2026-09-15", kind="sale")
    group = core.estate_review(current)[0][0]
    monkeypatch.setitem(core.TASKS, "dictionary-test", current)
    client = TestClient(app)
    url = "/api/tasks/dictionary-test"
    params = {"groupKey": group["key"], "q": "外部别名"}
    assert client.get(url + "/estate-dictionary", params=params).status_code == 401
    app.dependency_overrides[ready_user] = lambda: SimpleNamespace(id=987)
    try:
        response = client.get(url + "/estate-dictionary", params=params)
        assert response.status_code == 200 and response.json()["total"] == 25
        candidate_id = response.json()["items"][0]["id"]
        body = {"groupKey": group["key"], "candidateId": candidate_id}
        assert client.post(url + "/estate-candidates", json=body).status_code == 200
        choices = {r["key"]: candidate_id for r in current["estate_reviews"]}
        result = client.post("/api/building-review", json={"taskId": "dictionary-test", "selected": choices})
        assert result.status_code == 200 and result.json()["reviews"] == []
        assert current["estate_reviews"][0]["selected"] == candidate_id
        for invalid in ({"page": 0}, {"pageSize": 51}, {"q": "x" * 101}):
            assert client.get(url + "/estate-dictionary", params={**params, **invalid}).status_code == 422
        assert client.post(url + "/estate-candidates", json={**body, "candidateId": "fake"}).status_code == 400
        assert client.get(url + "/estate-dictionary", params={**params, "groupKey": "missing"}).status_code == 400
        current["user_id"] = -1
        assert client.get(url + "/estate-dictionary", params=params).status_code == 404
        assert client.post(url + "/estate-candidates", json=body).status_code == 404
    finally:
        app.dependency_overrides.pop(ready_user, None)


def test_real_baiwanzhuang_dictionary_regression(monkeypatch):
    monkeypatch.setattr(core, "jload", lambda path, default: default)
    current = task("7号楼", "36门", "未区", "午区", "丑区")
    group = core.estate_review(current)[0][0]
    expected = {e["楼盘"] for e in core.load_estates() if "百万庄" in e["楼盘"]}
    assert len(expected) == 15
    assert expected <= {c["estate"] for c in group["candidates"]}
    assert group["candidates"][0]["coverageCount"] > 0
    results = core.search_estate_dictionary(current, group["key"], "百万庄")["items"]
    assert expected <= {c["estate"] for c in results}  # Aliases may recall additional estates.
