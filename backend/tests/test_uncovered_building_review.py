from __future__ import annotations

import io
from datetime import date

import openpyxl
import pytest
from fastapi.testclient import TestClient

from backend import core
from backend.app import app
from backend.tests.test_estate_phase_review import estate, install_dictionary, task, unit_catalog


@pytest.mark.parametrize(('raw', 'expected'), [
    ('3栋', '3号楼'), ('3幢', '3号楼'), ('3号楼', '3号楼'), (' ３ 栋 ', '3号楼'),
    ('A座', 'A号楼'), ('A3栋', 'A3号楼'), ('A-3栋', 'A-3号楼'),
    ('东区3幢', '东区3号楼'), ('A区 3栋', 'A区3号楼'), ('12号院3栋', '12号院3号楼'),
    ('三十幢', '三十号楼'), ('003', '3号楼'), ('02座', '2号楼'),
    (' ０２ 座 ', '2号楼'), ('000', '0号楼'), ('东区02座', '东区2号楼'),
    ('02号院003座', '02号院3号楼'), ('A02座', 'A02号楼'), ('02A座', '02A号楼'),
    ('', ''), (None, ''), ('待定', ''), ('1-3栋', ''), ('1号楼、2号楼', ''),
    ('3栋2单元301室', ''), ('3/4栋', ''),
])
def test_suggestions_preserve_identity_without_guessing(raw, expected):
    assert core.suggest_building_name(raw) == expected


def prepare(monkeypatch, *buildings):
    catalog = unit_catalog([('幸福里', '一期', '1号楼', '1单元')])
    install_dictionary(monkeypatch, catalog)
    current = task(*buildings)
    core.estate_review(current)
    choices = {rv['key']: rv['candidates'][0]['candidate_id'] for rv in current['estate_reviews']}
    return current, choices, core.building_review(current, choices)


def test_zero_padded_uncovered_building_review(monkeypatch):
    current, choices, reviews = prepare(monkeypatch, '02座')
    item = reviews[0]
    assert item['raw'] == '02座' and item['suggested'] == '2号楼'
    assert core.suggest_building_name('02座', '幢') == '2幢'
    core.confirm_buildings(current, {item['key']: '2号楼'}, {item['key']: 'custom'})
    assert core.building_review(current, choices)[0]['selected'] == '2号楼'


def test_review_and_regeneration_preserve_manual_value(monkeypatch):
    current, choices, reviews = prepare(monkeypatch, '3栋', '', '1号楼')
    assert len(reviews) == 2
    item = next(x for x in reviews if x['raw'] == '3栋')
    assert item['suggested'] == '3号楼'
    assert item['allowCustom'] and not item['confirmed'] and item['selected'] == ''
    core.confirm_buildings(current, {item['key']: ' 东区3座 '}, {item['key']: 'custom'})
    new = core.building_review(current, choices)
    saved = next(x for x in new if x['key'] == item['key'])
    assert saved['selected'] == '东区3座'
    assert saved['confirmed'] and saved['selectionKind'] == 'custom'
    core.confirm_buildings(current, {})
    assert saved['selected'] == '东区3座'
    other_choices = {rv['key']: rv['candidates'][1]['candidate_id'] for rv in current['estate_reviews']}
    changed = core.building_review(current, other_choices)
    assert all(not item['confirmed'] for item in changed)


def test_invalid_confirmation_is_atomic_and_cannot_fake_dictionary(monkeypatch):
    current, _, reviews = prepare(monkeypatch, '3栋', '4栋')
    first, second = reviews
    with pytest.raises(ValueError, match='候选无效'):
        core.confirm_buildings(current, {first['key']: '3号楼', second['key']: '不存在'}, {first['key']: 'custom', second['key']: 'dictionary'})
    assert all(not item['confirmed'] for item in reviews)
    for value in ('', '  ', '3号楼\n4号楼', '楼' * 101):
        with pytest.raises(ValueError):
            core.confirm_buildings(current, {first['key']: value}, {first['key']: 'custom'})
    with pytest.raises(ValueError, match='审核项无效'):
        core.confirm_buildings(current, {'other-task': '3号楼'}, {'other-task': 'custom'})
    core.confirm_buildings(current, {first['key']: '1号楼'})
    assert first['selectionKind'] == 'dictionary'
    core.confirm_buildings(current, {first['key']: ''}, {first['key']: 'unmatched'})
    assert first['selected'] == '' and first['confirmed']


def test_dictionary_conflict_still_requires_candidate():
    current = {'building_reviews': [{'key': 'x', 'raw': '1', 'candidates': ['1号楼', '1栋'], 'allowCustom': False}]}
    with pytest.raises(ValueError, match='仅字典未覆盖'):
        core.confirm_buildings(current, {'x': '其他栋座'}, {'x': 'custom'})
    core.confirm_buildings(current, {'x': '1栋'})
    assert current['building_reviews'][0]['selected'] == '1栋'


@pytest.mark.parametrize('raw', ['A1栋', '东区1栋', '12号院1栋', '1-3栋', '3栋2单元', '十三栋'])
def test_numeric_core_does_not_erase_identity(raw):
    assert core.matching_buildings(raw, ['1号楼', '3号楼']) == []


def test_manual_result_survives_later_dictionary_coverage(monkeypatch):
    current, choices, reviews = prepare(monkeypatch, '3栋')
    key = reviews[0]['key']
    core.confirm_buildings(current, {key: '东区3座'}, {key: 'custom'})
    monkeypatch.setattr(core, 'load_unit_catalog', lambda: unit_catalog([('幸福里', '一期', '3号楼', '1单元')]))
    regenerated = core.building_review(current, choices)
    assert regenerated[0]['selected'] == '东区3座'
    assert regenerated[0]['selectionKind'] == 'custom'


def test_custom_result_does_not_become_global_dictionary_rule(monkeypatch):
    current, _, reviews = prepare(monkeypatch, '3栋')
    current['source_key'] = 'synthetic'
    key = reviews[0]['key']
    core.confirm_buildings(current, {key: '3号楼'}, {key: 'custom'})
    written = []
    monkeypatch.setattr(core, 'jsave', lambda path, value: written.append(value))
    core.save_rules(current)
    assert key not in written[0]['buildings']
    assert core.rule_snapshot(current)['栋座匹配'][0]['标准栋座'] == '3号楼'


def test_api_saved_review_export_and_history(monkeypatch):
    # Exercise pre-existing tasks with the original unit rules.
    monkeypatch.setenv("UNIT_RULES_ENABLED", "false")
    install_dictionary(monkeypatch, unit_catalog([('幸福里', '一期', '1号楼', '1单元')]))
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = '原始数据'
    sheet.append(['楼盘', '栋号', '单元', '售价'])
    sheet.append(['幸福里', '3栋', '2单元', 500])
    sheet.append(['幸福里', '', '', 600])
    payload = io.BytesIO()
    workbook.save(payload)
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'}).status_code == 200
        task_id = client.post('/api/task', json={'kind': 'sale'}).json()['taskId']
        uploaded = client.post('/api/upload', content=payload.getvalue(), headers={'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'X-Task-Id': task_id, 'X-Filename': 'uncovered.xlsx'})
        assert uploaded.status_code == 200
        assert client.post('/api/select-sheet', json={'taskId': task_id, 'sheet': '原始数据', 'headerRow': 1}).status_code == 200
        mapped = client.post('/api/mapping', json={'taskId': task_id, 'mapping': {'楼盘': '小区', '栋号': '栋幢', '单元': '单元', '售价': '总价(万)'}})
        assert mapped.status_code == 200
        choices = {item['key']: group['candidates'][0]['id'] for group in mapped.json()['reviews'] for item in group['buildings']}
        reviews = client.post('/api/building-review', json={'taskId': task_id, 'selected': choices}).json()['reviews']
        assert len(reviews) == 2
        # Draft suggestions never flow into export.
        draft = client.post('/api/export', json={'taskId': task_id}).json()
        assert draft['report']['阻断异常数量'] == 2
        selected = {item['key']: '东区3座' if item['raw'] else 'A座' for item in reviews}
        kinds = {item['key']: 'custom' for item in reviews}
        confirmed = client.post('/api/building-confirm', json={'taskId': task_id, 'selected': selected, 'buildingSelectionKinds': kinds, 'entrustDate': str(date.today()), 'persistRules': False})
        assert confirmed.status_code == 200
        saved = client.get(f'/api/tasks/{task_id}/building-review').json()['reviews']
        assert {item['key']: item['selected'] for item in saved} == selected
        assert all(item['confirmed'] for item in saved)
        exported = client.post('/api/export', json={'taskId': task_id, 'cleanOnly': False}).json()
        assert exported['report']['阻断异常数量'] == 1
        downloaded = client.get(exported['downloadUrl'])
        assert downloaded.status_code == 200
        output = openpyxl.load_workbook(io.BytesIO(downloaded.content), data_only=True)['房源']
        records = list(output.values)
        headers = records[0]
        building_col, unit_col, reason_col = [headers.index(x) for x in ('栋幢', '单元', '未匹配原因')]
        assert records[1][building_col] == '东区3座'
        assert records[1][unit_col] == '2单元'
        assert records[1][reason_col] == '栋座字典未覆盖，单元未核验'
        assert records[2][building_col] == 'A座'
        assert records[2][reason_col] is None
        snapshot = exported['report']['清洗规则']['栋座匹配']
        assert snapshot[0]['原始栋座'] == '3栋'
        assert snapshot[0]['标准栋座'] == '东区3座'
        assert snapshot[0]['确认方式'] == '人工确认（字典未覆盖）'
        assert not snapshot[0]['字典匹配']
        history = client.get('/api/reports', params={'page': 1, 'pageSize': 100}).json()
        report = next(x for x in history['items'] if x['task_id'] == task_id)
        assert report['report']['清洗规则']['栋座匹配'] == snapshot
        # Existing ownership protection also guards resumed reviews.
        original_owner = core.TASKS[task_id]['user_id']
        core.TASKS[task_id]['user_id'] = -1
        assert client.get(f'/api/tasks/{task_id}/building-review').status_code == 404
        core.TASKS[task_id]['user_id'] = original_owner
