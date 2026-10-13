"""A baseline export is available even when personnel assignment is unfinished."""
import io
from copy import deepcopy

import openpyxl
import pytest
from fastapi.testclient import TestClient

from backend import core, role_service
from backend.app import app
from backend.tests.test_review_navigation import prepare_review


@pytest.mark.parametrize("enter_roles", [False, True])
@pytest.mark.parametrize("units", [False, True])
@pytest.mark.parametrize("roster", [False, True])
def test_skip_preserves_original_roles_and_reviewed_buildings(monkeypatch, enter_roles, units, roster):
    with TestClient(app) as client:
        tid, _, _, selected, methods, _ = prepare_review(client, monkeypatch)
        task = core.TASKS[tid]
        if not units:
            task.pop("unit_rules_version", None)
        original = []
        for index, row in enumerate(task["rows"]):
            fields = {"房源编号": f"optional-{index}", "录入人": f"未在册测试人员-{index}",
                      "录入人工号": f"旧工号-{index}", "录入部门": "原部门", "录入部门代码": "原代码"}
            row.update(fields)
            task["mapping"].update({key: key for key in fields})
            original.append(fields)
        review = client.post("/api/building-review", json={"taskId": tid, "selected": selected, "selectionMethods": methods})
        assert review.status_code == 200, review.text
        choices = {r["key"]: r["suggested"] for r in review.json()["reviews"]}
        confirmed = client.post("/api/building-confirm", json={"taskId": tid, "selected": choices,
            "buildingSelectionKinds": {key: "custom" for key in choices}, "persistRules": False})
        assert confirmed.status_code == 200, confirmed.text
        saved = deepcopy(task["building_reviews"])
        if units:
            from backend import unit_rules, unit_service
            task["unit_rules_version"] = unit_rules.VERSION
            unit_service.analyze(task)
        if enter_roles:
            from backend.tests.test_personnel_roles import import_files, user
            u = user()
            group = import_files(u)[0] if roster else role_service.create_group(u, "空花名册", "可选导出测试")
            monkeypatch.setattr(role_service, "current_group", lambda _user: role_service.get_group(group["id"], u.id))
            prepared = client.post(f"/api/tasks/{tid}/roles/prepare")
            assert prepared.status_code == 200, prepared.text
            analysis = prepared.json()
            assert analysis["counts"]["unassignedNames"] > 0 if roster else analysis["missingRoster"]
            blocked = client.post(f"/api/tasks/{tid}/roles/export", json={"analysisVersion": analysis["analysisVersion"],
                "cleanOnly": False, "requestKey": "unfinished-roles"})
            assert blocked.status_code == 409
        monkeypatch.setattr(role_service, "analyze_input", lambda *_args: pytest.fail("Skip must not match personnel"))
        exported = client.post("/api/export", json={"taskId": tid, "cleanOnly": False})
        assert exported.status_code == 200, exported.text
        result = exported.json()
        assert result["report"]["最终输出记录数"] == len(original)
        assert not result.get("roleDownloadUrl")
        assert "角色信息统计" not in result["report"]
        downloaded = client.get(result["downloadUrl"])
        assert downloaded.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(downloaded.content), read_only=True, data_only=True)
        values = list(wb["房源"].values)
        columns = {value: index for index, value in enumerate(values[0])}
        for row, source in zip(values[1:], original, strict=True):
            for field, expected in source.items():
                assert row[columns[field]] == expected
        for review in saved:
            for source_row in review["rows"]:
                assert values[source_row - 1][columns["栋幢"]] == review["selected"]
        assert task["building_reviews"] == saved
        assert client.get(result["downloadUrl"]).content == downloaded.content
        wb.close()
