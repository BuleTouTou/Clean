from copy import deepcopy
from unittest.mock import Mock

import pytest

from backend import core
from backend.tests.test_estate_phase_review import unit_catalog


def estate(name, phase="", alias=""):
    return {"楼盘": name, "期名": phase, "别名": alias, "行政区": "朝阳", "商圈": "示例"}


def task(*pairs):
    return {
        "mapping": {"来源小区": "小区", "来源栋座": "栋幢"},
        "rows": [{"_row": index + 2, "来源小区": name, "来源栋座": building}
                 for index, (name, building) in enumerate(pairs)],
    }


def install(monkeypatch, estates, records=(), rules=None):
    monkeypatch.setattr(core, "load_estates", lambda: deepcopy(estates))
    monkeypatch.setattr(core, "load_unit_catalog", lambda: unit_catalog(list(records)))
    monkeypatch.setattr(core, "jload", lambda _path, _default: rules or {})


def test_repeated_buildings_reuse_name_scoring_and_preparation(monkeypatch):
    estates = [estate(f"幸福里{letter}花苑", alias=f"幸福{letter}苑") for letter in "ABCDEFGHIJKL"]
    install(monkeypatch, estates)
    prepare_names = Mock(wraps=core.estate_match_names)
    compare_names = Mock(wraps=core.SequenceMatcher)
    monkeypatch.setattr(core, "estate_match_names", prepare_names)
    monkeypatch.setattr(core, "SequenceMatcher", compare_names)

    core.estate_review(task(("幸福里花园", "1号楼")))
    comparisons_for_one_building = compare_names.call_count
    assert comparisons_for_one_building > 0
    assert prepare_names.call_count == len(estates)
    prepare_names.reset_mock()
    compare_names.reset_mock()

    current = task(*[("幸福里花园", f"{index}号楼") for index in range(1, 41)])
    groups, errors = core.estate_review(current)

    assert not errors
    assert len(current["estate_reviews"]) == 40
    assert groups[0]["buildingCount"] == 40
    assert prepare_names.call_count == len(estates)
    assert compare_names.call_count == comparisons_for_one_building


def test_cached_recall_still_ranks_each_building_independently(monkeypatch):
    estates = [estate(f"朝阳社区{letter}苑") for letter in "ABCDEFGHIJKL"]
    records = [(item["楼盘"], "", f"{index}号楼", "1单元")
               for index, item in enumerate(estates, 1)]
    install(monkeypatch, estates, records)
    pairs = [("朝阳园林", "11号楼"), ("朝阳园林", "12号楼")]
    current = task(*pairs)
    core.estate_review(current)

    for pair, review in zip(pairs, current["estate_reviews"]):
        independent = task(pair)
        core.estate_review(independent)
        assert review["candidates"] == independent["estate_reviews"][0]["candidates"]
        assert len(review["candidates"]) == 8
        assert review["candidates"][0]["buildingState"] == "unique"
        assert review["candidates"][0]["matchedBuildings"] == [pair[1]]
    assert current["estate_reviews"][0]["candidates"][0]["candidate_id"] != current["estate_reviews"][1]["candidates"][0]["candidate_id"]


def test_recall_cache_separates_raw_name_and_building_phase_hint(monkeypatch):
    estates = [estate("紫竹园", "A区"), estate("紫竹园", "B区")]
    install(monkeypatch, estates)
    pairs = [("紫竹", "A区1号楼"), ("紫竹", "B区1号楼"), ("紫竹A区", "1号楼")]
    current = task(*pairs)
    core.estate_review(current)

    candidate_scores = []
    for pair, review in zip(pairs, current["estate_reviews"]):
        independent = task(pair)
        core.estate_review(independent)
        assert review["candidates"] == independent["estate_reviews"][0]["candidates"]
        candidate_scores.append({item["期名"]: item["score"] for item in review["candidates"]})
    assert candidate_scores[0]["A区"] > candidate_scores[0]["B区"]
    assert candidate_scores[1]["B区"] > candidate_scores[1]["A区"]
    assert candidate_scores[0] != candidate_scores[2]


def test_prepared_alias_courtyard_prefix_and_saved_rule_keep_semantics(monkeypatch):
    estates = [estate("晴云里", "二区", "晴云家园"), estate("晴云里", "一区", "晴云家园")]
    records = [("晴云里", "二区", "3号院1号楼", "1单元"),
               ("晴云里", "一区", "5号院1号楼", "1单元")]
    saved_key = core.community_decision_key("曾用名", "未知栋座")
    install(monkeypatch, estates, records, {"estates": {saved_key: {"candidateId": core.estate_candidate_id(estates[0])}}})
    current = task(("晴云家园B区3号院", "3号院1号楼"), ("曾用名", "未知栋座"))

    groups, errors = core.estate_review(current)

    assert groups == [] and errors == []
    courtyard = current["estate_auto"][core.community_decision_key("晴云家园B区3号院", "3号院1号楼")]
    assert courtyard["estate"]["期名"] == "二区"
    assert courtyard["community_building_prefix"] == "3号院"
    assert courtyard["method"] == "名称与栋座联合唯一匹配"
    assert current["estate_auto"][saved_key]["method"] == "已确认栋座规则"


def test_dictionary_and_rule_caches_do_not_leak_between_checks(monkeypatch):
    estates = [estate("星河雅苑")]
    install(monkeypatch, estates)
    first = task(("星河雅园", "1号楼"))
    core.estate_review(first)
    assert first["estate_reviews"][0]["candidates"][0]["楼盘"] == "星河雅苑"

    estates[:] = [estate("星河家园")]
    second = task(("星河雅园", "1号楼"))
    core.estate_review(second)
    assert second["estate_reviews"][0]["candidates"][0]["楼盘"] == "星河家园"


@pytest.mark.parametrize("pairs", [[], [("星河雅苑", "")], [("星河雅园", "1号楼"), ("星河雅园", "2号楼")]])
def test_progress_reports_completion_for_automatic_and_manual_groups(monkeypatch, pairs):
    install(monkeypatch, [estate("星河雅苑")])
    progress = Mock()
    current = task(*pairs)

    core.estate_review(current, progress=progress)

    events = [call.args for call in progress.call_args_list]
    assert events[0] == ("正在加载楼盘字典", 0, 1)
    assert events[-1] == ("楼盘检查完成", len(pairs), len(pairs))
    checked = [(done, total) for stage, done, total in events if stage == "正在检查楼盘"]
    assert checked[0] == (0, len(pairs))
    if pairs:
        assert checked[-1] == (len(pairs), len(pairs))
    assert all(0 <= done <= total for done, total in checked)
