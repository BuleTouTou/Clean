from copy import deepcopy

import pytest

from backend import core
from backend.tests.test_estate_phase_review import unit_catalog


def estate(name):
    return {"楼盘": name, "别名": "", "行政区": "示例区", "商圈": "示例商圈", "期名": ""}


@pytest.fixture
def similar_dictionary(monkeypatch):
    target = estate("幸福里花苑")
    alternatives = [estate(f"幸福里{letter}花园") for letter in "ABCDEFGH"]
    estates = [target, *alternatives]
    catalog = unit_catalog([(item["楼盘"], "", "1号楼", "") for item in alternatives]
                           + [(target["楼盘"], "", "2号楼", "")])
    monkeypatch.setattr(core, "load_estates", lambda: estates)
    monkeypatch.setattr(core, "load_unit_catalog", lambda: catalog)
    monkeypatch.setattr(core, "jload", lambda path, default: default)
    return target, estates


def task(*buildings):
    return {"mapping": {"小区": "小区", "栋座": "栋幢"}, "rows": [
        {"_row": index + 2, "小区": "幸福里花园", "栋座": building}
        for index, building in enumerate(buildings)
    ]}


@pytest.mark.parametrize("building", ["1号楼", "东区1号楼"])
def test_similar_name_survives_eight_covered_candidates_and_building_hint(similar_dictionary, building):
    target, _ = similar_dictionary
    current = task(building)
    group = core.estate_review(current)[0][0]
    cid = core.estate_candidate_id(target)
    candidate = next(item for item in group["candidates"] if item["id"] == cid)
    assert len(group["candidates"]) == 9
    assert candidate["coverageCount"] == 0
    assert cid in group["buildings"][0]["candidateIds"]
    assert not current["estate_auto"]
    key = group["buildings"][0]["key"]
    for method in ("batch-all", "batch-compatible"):
        with pytest.raises(ValueError):
            core.apply_estate_selections(current, {key: cid}, {key: method})
    reviews = core.building_review(current, {key: cid}, {key: "manual"})
    assert len(reviews) == 1 and reviews[0]["allowCustom"]
    assert not reviews[0]["confirmed"]
    core.confirm_buildings(current, {reviews[0]["key"]: building}, {reviews[0]["key"]: "custom"})
    assert current["building_reviews"][0]["selected"] == building
    assert current["building_reviews"][0]["confirmed"]
    assert core.rule_snapshot(current)["栋座匹配"][0]["标准栋座"] == building


def test_related_name_does_not_hide_other_similar_names(similar_dictionary):
    target, estates = similar_dictionary
    estates.append(estate("幸福里花园东区"))
    current = task("1号楼")
    group = core.estate_review(current)[0][0]
    assert {target["楼盘"], "幸福里花园东区"} <= {c["estate"] for c in group["candidates"]}
    assert not current["estate_auto"]


def test_old_partial_candidate_can_be_added_to_all_without_changing_choices(similar_dictionary):
    target, _ = similar_dictionary
    current = task("1号楼", "2号楼")
    core.estate_review(current)
    cid = core.estate_candidate_id(target)
    # 已打开的旧任务可能只给部分栋座召回了此候选。
    first, second = current["estate_reviews"]
    first["candidates"] = [item for item in first["candidates"] if item["candidate_id"] != cid]
    other = first["candidates"][0]["candidate_id"]
    first["selected"], first["selectionMethod"] = other, "manual"
    second["selected"], second["selectionMethod"] = cid, "manual"
    current["estate_review_groups"] = core.group_estate_reviews(current["estate_reviews"])
    group = current["estate_review_groups"][0]
    assert cid not in group["buildings"][0]["candidateIds"]
    before = deepcopy(current)
    assert core.search_estate_dictionary(current, group["key"], target["楼盘"])["total"] == 1
    assert current == before
    updated = core.add_estate_dictionary_candidate(current, group["key"], cid)
    assert all(cid in item["candidateIds"] for item in updated["buildings"])
    assert first["selected"] == other and second["selected"] == cid
    before = deepcopy(current)
    assert core.add_estate_dictionary_candidate(current, group["key"], cid) == updated
    assert current == before
    choices = {item["key"]: cid for item in updated["buildings"]}
    reviews = core.building_review(current, choices, {key: "batch-manual" for key in choices})
    assert len(reviews) == 1 and reviews[0]["raw"] == "1号楼"
    assert reviews[0]["allowCustom"] and not reviews[0]["confirmed"]
