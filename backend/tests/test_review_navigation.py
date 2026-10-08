import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from backend import core
from backend.app import app
from backend.tests.test_estate_phase_review import estate, install_managed_dictionary, unit_catalog
from backend.tests.test_upload_reliability import login_task, post_upload


def prepare_review(client, monkeypatch, covered=True):
    monkeypatch.setattr(core, 'load_estates', lambda: [estate('一期')])
    catalog = unit_catalog([('幸福里', '一期', '1幢', '')] if covered else [])
    monkeypatch.setattr(core, 'load_unit_catalog', lambda: catalog)
    monkeypatch.setattr(core, 'jload', lambda path, default: default)
    install_managed_dictionary(monkeypatch)
    workbook = openpyxl.Workbook()
    for sheet in [workbook.active, workbook.create_sheet('另一表')]:
        sheet.append(['楼盘', '栋号', '售价'])
        for number in range(1, 5):
            sheet.append(['幸福里', f'0{number}座', 500])
    payload = io.BytesIO()
    workbook.save(payload)
    tid = login_task(client)
    assert post_upload(client, tid, payload.getvalue()).status_code == 200
    sheet_body = {'taskId': tid, 'sheet': 'Sheet', 'headerRow': 1}
    assert client.post('/api/select-sheet', json=sheet_body).status_code == 200
    mapping = {'楼盘': '小区', '栋号': '栋幢', '售价': '总价(万)'}
    mapped = client.post('/api/mapping', json={'taskId': tid, 'mapping': mapping}).json()
    selected = {b['key']: g['candidates'][0]['id'] for g in mapped['reviews'] for b in g['buildings']}
    methods = {key: 'batch-manual' for key in selected}
    return tid, payload.getvalue(), mapping, selected, methods, mapped


@pytest.mark.parametrize('covered', [True, False])
def test_manual_batch_allows_uncovered_and_keeps_building_confirmation(monkeypatch, covered):
    with TestClient(app) as client:
        tid, _, _, selected, methods, mapped = prepare_review(client, monkeypatch, covered)
        assert mapped['autoCount'] == (1 if covered else 0)
        body = {'taskId': tid, 'selected': selected, 'selectionMethods': methods}
        response = client.post('/api/building-review', json=body)
        assert response.status_code == 200
        reviews = response.json()['reviews']
        assert len(reviews) == (3 if covered else 4)
        assert all(r['allowCustom'] and not r['confirmed'] for r in reviews)
        assert reviews[0]['suggested'] == ('2幢' if covered else '1号楼')
        snapshot = core.rule_snapshot(core.TASKS[tid])
        assert '批量人工确认楼盘' in str(snapshot)
        invalid = client.post('/api/building-review', json={**body, 'selected': {next(iter(selected)): 'not-a-candidate'}})
        assert invalid.status_code == 400
        false_coverage = client.post('/api/building-review', json={**body, 'selectionMethods': {key: 'batch-compatible' for key in selected}})
        assert false_coverage.status_code == 400


def test_restore_and_revisit_preserve_confirmed_results_even_after_source_cleanup(monkeypatch):
    # Exercise pre-existing tasks with the original unit rules.
    monkeypatch.setenv("UNIT_RULES_ENABLED", "false")
    with TestClient(app) as client:
        tid, _, mapping, selected, methods, _ = prepare_review(client, monkeypatch)
        reviews = client.post('/api/building-review', json={'taskId': tid, 'selected': selected, 'selectionMethods': methods}).json()['reviews']
        final = {r['key']: r['suggested'] for r in reviews}
        assert client.post('/api/building-confirm', json={'taskId': tid, 'selected': final, 'buildingSelectionKinds': {key: 'custom' for key in final}, 'persistRules': False}).status_code == 200
        saved = client.get(f'/api/tasks/{tid}/building-review').json()
        assert saved['workflow']['estateSelected'] == selected
        assert saved['workflow']['estateSelectionMethods'] == methods
        assert saved['workflow']['mapping'] == mapping
        assert saved['workflow']['sheetResult']['rows'] == 4
        assert len(saved['workflow']['sheets']) == 2
        # Export removes the local source; returning to the same sheet must still work.
        exported = client.post('/api/export', json={'taskId': tid}).json()
        assert exported['report']['阻断异常数量'] == 0
        assert client.get(exported['downloadUrl']).status_code == 200
        completed = client.get(f'/api/tasks/{tid}/building-review').json()
        assert completed['lastExport']['downloadUrl'] == exported['downloadUrl']
        monkeypatch.setattr(core, 'read_table', lambda *args: pytest.fail('same sheet must reuse its loaded data'))
        assert client.post('/api/select-sheet', json={'taskId': tid, 'sheet': 'Sheet', 'headerRow': 1}).json()['rows'] == 4
        assert client.post('/api/mapping', json={'taskId': tid, 'mapping': mapping}).status_code == 200
        restored = client.get(f'/api/tasks/{tid}/building-review').json()
        assert all(r['confirmed'] and r['selected'] == final[r['key']] for r in restored['reviews'])
        assert not restored['workflow']['sourceAvailable']
        changed = client.post('/api/select-sheet', json={'taskId': tid, 'sheet': '另一表', 'headerRow': 1})
        assert changed.status_code == 400 and '重新上传' in changed.json()['error']
        core.TASKS[tid]['user_id'] = -1
        assert client.get(f'/api/tasks/{tid}/building-review').status_code == 404


@pytest.mark.parametrize('change', ['mapping', 'sheet', 'file'])
def test_upstream_changes_clear_downstream_reviews(monkeypatch, change):
    with TestClient(app) as client:
        tid, payload, mapping, selected, methods, _ = prepare_review(client, monkeypatch)
        assert client.post('/api/building-review', json={'taskId': tid, 'selected': selected, 'selectionMethods': methods}).status_code == 200
        if change == 'mapping':
            response = client.post('/api/mapping', json={'taskId': tid, 'mapping': {**mapping, '售价': '__ignore__'}})
        elif change == 'sheet':
            response = client.post('/api/select-sheet', json={'taskId': tid, 'sheet': '另一表', 'headerRow': 1})
        else:
            response = post_upload(client, tid, payload)
        assert response.status_code == 200
        assert 'building_reviews' not in core.TASKS[tid]
        assert client.get(f'/api/tasks/{tid}/building-review').status_code == 400
