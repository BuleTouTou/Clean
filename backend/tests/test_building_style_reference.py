from __future__ import annotations

import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from backend import core
from backend.app import app
from backend.tests.test_estate_phase_review import estate, install_managed_dictionary, task, unit_catalog


def prepare(monkeypatch, dictionary, buildings, phase='一期'):
    monkeypatch.setattr(core, 'load_estates', lambda: [estate(phase)])
    monkeypatch.setattr(core, 'load_unit_catalog', lambda: unit_catalog(dictionary))
    monkeypatch.setattr(core, 'jload', lambda path, default: default)
    install_managed_dictionary(monkeypatch)
    current = task(*buildings)
    core.estate_review(current)
    choices = {item['key']: item['candidates'][0]['candidate_id'] for item in current['estate_reviews']}
    return current, choices, core.building_review(current, choices)


def records(*names, phase='一期'):
    return [('幸福里', phase, name, '') for name in names]


def test_thirteen_buildings_use_three_covered_buildings_as_reference(monkeypatch):
    current, _, reviews = prepare(monkeypatch, records('1幢', '2幢', '3幢'), [f'{i}栋' for i in range(1, 14)])
    assert len(reviews) == 10
    assert [item['suggested'] for item in reviews] == [f'{i}幢' for i in range(4, 14)]
    assert all('本批次同楼盘同一期名已覆盖的 3 个栋座（1幢、2幢、3幢）' in item['suggestionBasis'] for item in reviews)
    assert all(not item['confirmed'] and item['selected'] == '' for item in reviews)
    first = reviews[0]
    core.confirm_buildings(current, {first['key']: '东区4座'}, {first['key']: 'custom'})
    snapshot = core.rule_snapshot(current)['栋座匹配'][0]
    assert snapshot['规范化建议'] == '4幢'
    assert snapshot['建议依据'] == first['suggestionBasis']
    assert snapshot['标准栋座'] == '东区4座'


def test_covered_samples_take_priority_over_other_dictionary_styles(monkeypatch):
    _, _, reviews = prepare(monkeypatch, records('1幢', '2幢', '3幢', '20号楼'), ['1栋', '4栋'])
    assert reviews[0]['suggested'] == '4幢'
    assert '已覆盖的 1 个栋座' in reviews[0]['suggestionBasis']


@pytest.mark.parametrize('dictionary, expected', [
    (['1幢', '2幢', '3幢'], '4幢'),
    (['1座', '2座'], '4座'),
    (['1', '2'], '4'),
    (['1号栋', '2号栋'], '4号栋'),
    (['1号楼', '2号楼'], '4号楼'),
])
def test_without_covered_rows_use_same_phase_dictionary(monkeypatch, dictionary, expected):
    _, _, reviews = prepare(monkeypatch, records(*dictionary), ['4栋'])
    assert reviews[0]['suggested'] == expected
    assert '参考同楼盘同一期名字典' in reviews[0]['suggestionBasis']


def test_mixed_covered_styles_fall_back_without_row_count_vote(monkeypatch):
    _, _, reviews = prepare(monkeypatch, records('1幢', '2栋', '3幢'), ['1号楼'] * 20 + ['2号楼', '4栋'])
    assert reviews[0]['suggested'] == '4号楼'
    assert '写法混杂' in reviews[0]['suggestionBasis']


@pytest.mark.parametrize('dictionary', [
    records('1幢', '2幢', phase='二期'),
    [('另一楼盘', '一期', '1幢', '')],
    [],
])
def test_never_borrow_style_from_other_phase_or_estate(monkeypatch, dictionary):
    _, _, reviews = prepare(monkeypatch, dictionary, ['4栋'])
    assert reviews[0]['suggested'] == '4号楼'
    assert '暂无同楼盘同一期名' in reviews[0]['suggestionBasis']


def test_unit_is_not_a_building_style(monkeypatch):
    _, _, reviews = prepare(monkeypatch, records('1单元', '2单元'), ['4栋'])
    assert reviews[0]['suggested'] == '4号楼'
    assert '无法明确识别' in reviews[0]['suggestionBasis']


def test_preserve_identity_and_manual_override_when_reference_changes(monkeypatch):
    current, choices, reviews = prepare(monkeypatch, records('1幢', '2幢'), ['东区A4栋', '', '4-5栋'])
    assert [item['suggested'] for item in reviews] == ['东区A4幢', '', '']
    first = reviews[0]
    core.confirm_buildings(current, {first['key']: '东区A4座'}, {first['key']: 'custom'})
    monkeypatch.setattr(core, 'load_unit_catalog', lambda: unit_catalog(records('1栋', '2栋')))
    updated = core.building_review(current, choices)
    assert updated[0]['suggested'] == '东区A4栋'
    assert updated[0]['selected'] == '东区A4座'
    assert updated[0]['confirmed']


def test_api_thirteen_building_export(monkeypatch):
    # Exercise pre-existing tasks with the original unit rules.
    monkeypatch.setenv("UNIT_RULES_ENABLED", "false")
    prepare(monkeypatch, records('1幢', '2幢', '3幢'), [])
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = '原始数据'
    sheet.append(['楼盘', '栋号', '售价'])
    for number in range(1, 14):
        sheet.append(['幸福里', f'{number}栋', 500])
    payload = io.BytesIO()
    workbook.save(payload)
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'}).status_code == 200
        task_id = client.post('/api/task', json={'kind': 'sale'}).json()['taskId']
        assert client.post('/api/upload', content=payload.getvalue(), headers={'X-Task-Id': task_id, 'X-Filename': '13-buildings.xlsx', 'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}).status_code == 200
        assert client.post('/api/select-sheet', json={'taskId': task_id, 'sheet': '原始数据', 'headerRow': 1}).status_code == 200
        mapped = client.post('/api/mapping', json={'taskId': task_id, 'mapping': {'楼盘': '小区', '栋号': '栋幢', '售价': '总价(万)'}}).json()
        assert mapped['autoCount'] == 3
        choices = {item['key']: group['candidates'][0]['id'] for group in mapped['reviews'] for item in group['buildings']}
        reviews = client.post('/api/building-review', json={'taskId': task_id, 'selected': choices}).json()['reviews']
        assert len(reviews) == 10
        confirmed = client.post('/api/building-confirm', json={'taskId': task_id, 'selected': {item['key']: item['suggested'] for item in reviews}, 'buildingSelectionKinds': {item['key']: 'custom' for item in reviews}, 'persistRules': False})
        assert confirmed.status_code == 200
        saved = client.get(f'/api/tasks/{task_id}/building-review').json()['reviews']
        assert [item['selected'] for item in saved] == [f'{i}幢' for i in range(4, 14)]
        exported = client.post('/api/export', json={'taskId': task_id, 'cleanOnly': True}).json()
        assert exported['report']['最终输出记录数'] == 13
        assert exported['report']['阻断异常数量'] == 0
        downloaded = client.get(exported['downloadUrl'])
        result = openpyxl.load_workbook(io.BytesIO(downloaded.content), data_only=True)['房源']
        rows = list(result.values)
        column = rows[0].index('栋幢')
        assert [row[column] for row in rows[1:]] == [f'{i}幢' for i in range(1, 14)]
        assert all('XX幢' in rule['建议依据'] for rule in exported['report']['清洗规则']['栋座匹配'])
