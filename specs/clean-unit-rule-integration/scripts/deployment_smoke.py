"""Anonymous API/workbook verification in an isolated side process.

It never uses live provider calls, object storage, sessions or report writes.
The running HTTP process and its task dictionary are untouched.
"""
import io
import json
import os
from pathlib import Path
import tempfile
import time

assert os.getenv('PHONE_WORKER_ENABLED') == 'false'
os.environ['WORK_DIR'] = tempfile.mkdtemp(prefix='clean-unit-smoke-')
os.environ['STORAGE_BACKEND'] = 'disabled'

import openpyxl
from fastapi.testclient import TestClient
from backend import core, dictionary_service
from backend.app import app, ready_user
from backend.db import User

core.get_storage = lambda: None
core.save_report = lambda *args: 1
core.register_download = lambda path: 'anonymous-test-download'
core.jload = lambda path, default: default
user = User(id=999999, username='anonymous-unit-smoke', name='Anonymous smoke', role='user', must_change_password=False)
app.dependency_overrides[ready_user] = lambda: user
estate = core.prepare_estate({'楼盘': '匿名验收小区', '期名': '一期', '行政区': '样例区', '商圈': '样例商圈', 'stable_id': 'smoke-identity'})
buildings = {'1号楼': {'无单元'}, '2号楼': {'无单元'}, '3号楼': {'10单元', '11单元'}}
estate_key, phase_key = core.estate_norm('匿名验收小区', True), core.estate_norm('一期', True)
catalog = {'by_identity': {'smoke-identity': buildings}, 'by_estate': {'匿名验收小区': buildings},
    'by_estate_norm': {estate_key: buildings}, 'by_estate_phase': {(estate_key, phase_key): buildings},
    'phases_by_estate': {estate_key: {phase_key: buildings}}, 'phase_labels': {estate_key: {phase_key: '一期'}}}
dictionary_service.dictionary_snapshot = lambda version=None: {'version': 1, 'estates': [estate], 'unit_catalog': catalog}
book = openpyxl.Workbook()
book.active.title = 'source'
headers = ['小区', '栋幢', '单元', '总价(万)']
book.active.append(headers)
for building, unit, price in [('1号楼', '0', None), ('2号楼', '1', 500), ('3号楼', '1', 500), ('3号楼', '7', 500)]:
    book.active.append(['匿名验收小区', building, unit, price])
payload = io.BytesIO()
book.save(payload)
client = TestClient(app)  # No lifespan: never initializes administrators/workers.


def post(path, body):
    response = client.post(path, json=body)
    assert response.status_code == 200, (path, response.status_code, response.text)
    return response.json()


created = post('/api/task', {'kind': 'sale'})
assert created['unitRulesEnabled']
task_id = created['taskId']
response = client.post('/api/upload', content=payload.getvalue(), headers={'X-Task-Id': task_id, 'X-Filename': 'anonymous-source.xlsx'})
assert response.status_code == 200, response.text
post('/api/select-sheet', {'taskId': task_id, 'sheet': 'source', 'headerRow': 1})
post('/api/mapping', {'taskId': task_id, 'mapping': {header: header for header in headers}})
review = post('/api/building-review', {'taskId': task_id})
assert not review['reviews'], review
post('/api/building-confirm', {'taskId': task_id, 'persistRules': False})
assert client.post(f'/api/tasks/{task_id}/unit-analysis').status_code in {200, 202}
for attempt in range(200):
    state = client.get(f'/api/tasks/{task_id}/unit-analysis').json()
    if state['state'] == 'complete':
        break
    time.sleep(.01)
assert state['state'] == 'complete', state
page = client.get(f'/api/tasks/{task_id}/unit-review?state=all').json()
assert page['summary']['auto'] == 2 and page['summary']['unverified'] == 2
item = next(item for item in page['items'] if item['rawUnit'] == '7')
response = client.put(f'/api/tasks/{task_id}/unit-review', json={'revision': page['revision'],
    'changes': {item['key']: {'mode': 'manual', 'value': '7单元', 'evidence': 'Anonymous fixture confirmation'}}})
assert response.status_code == 200, response.text
readback = client.get(f'/api/tasks/{task_id}/unit-review?state=all').json()
assert readback['summary']['manual'] == 1 and readback['summary']['unverified'] == 1
exported = post('/api/export', {'taskId': task_id})
assert exported['report']['最终输出记录数'] == 4 and exported['report']['阻断异常数量'] == 2
output = openpyxl.load_workbook(exported['file'], read_only=True)
rows = list(output.active.values)
index = rows[0].index('单元')
assert [row[index] for row in rows[1:]] == ['0单元', '0单元', '1单元', '7单元']
assert len([a for a in exported['report']['审计记录'] if a['字段名称'] == '单元']) == 4
output.close()
clean = post('/api/export', {'taskId': task_id, 'cleanOnly': True})
assert clean['report']['最终输出记录数'] == 2
assert post('/api/export', {'taskId': task_id}) == exported
user.id += 1
assert client.get(f'/api/tasks/{task_id}/unit-review').status_code == 404
print(json.dumps({'apiWorkbookSmoke': 'passed', 'outputRows': 4, 'cleanRows': 2,
    'auto': 2, 'manual': 1, 'unverified': 1, 'liveProviderCalls': 0, 'productionReportWrites': 0}))
