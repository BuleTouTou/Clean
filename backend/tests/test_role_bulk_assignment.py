from copy import deepcopy
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from backend import core, role_service as service
from backend.app import app
from backend.role_engine import analyze
from backend.tests.test_personnel_roles import HEADERS, import_files, person, source, state, user


def named(result):
    return [r for r in result['records'] if r['original']['name']]


def test_duplicate_prefers_department_of_independent_people_and_is_order_invariant():
    people = [person('同名', '111', '甲店'), person('同名', '222', '乙店'), person('甲同事', '333', '甲店')]
    rows = [{'_row': 2, '录入人': '同名'}, {'_row': 3, '维护人': '甲同事'}]
    s = state(people, {'甲店': ['A'], '乙店': ['B']})
    for order in [rows, list(reversed(rows))]:
        result = analyze(source(order), HEADERS, s)
        resolved = next(r for r in named(result) if r['original']['name'] == '同名')
        assert resolved['final'] == {'name': '同名', 'id': 111, 'dept': '甲店', 'code': 'A'}
        assert '本批次其他人员同部门优先' in resolved['method']
        assert result['counts']['manualNames'] == 0


def test_repeated_roles_and_projects_do_not_outvote_distinct_people():
    people = [person('同名', '111', '甲店'), person('同名', '222', '乙店'),
              person('甲同事', '333', '甲店'), person('乙同事一', '444', '乙店'), person('乙同事二', '555', '乙店')]
    rows = [{'_row': i + 2, '小区': f'项目{i}', '录入人': '甲同事', '维护人': '甲同事'} for i in range(30)]
    rows += [{'_row': 40, '录入人': '乙同事一'}, {'_row': 41, '维护人': '乙同事二'}, {'_row': 42, '录入人': '同名'}]
    r = next(r for r in named(analyze(source(rows), HEADERS, state(people, {'甲店': ['A'], '乙店': ['B']}))) if r['original']['name'] == '同名')
    assert r['final']['id'] == 222


@pytest.mark.parametrize('extra', [[], [person('乙同事', '444', '乙店')], [person('同名', '555', '甲店')]])
def test_no_evidence_ties_and_same_department_duplicates_remain_manual(extra):
    people = [person('同名', '111', '甲店'), person('同名', '222', '乙店')]
    rows = [{'_row': 2, '录入人': '同名'}]
    if extra:
        people += [person('甲同事', '333', '甲店'), *extra]
        rows += [{'_row': 3, '录入人': '甲同事'}]
        if extra[0]['name'] == '乙同事': rows += [{'_row': 4, '录入人': '乙同事'}]
    result = analyze(source(rows), HEADERS, state(people))
    r = next(r for r in named(result) if r['original']['name'] == '同名')
    assert r['final']['id'] is None and result['counts']['unassignedNames'] == 1


def test_explicit_id_and_manual_identity_take_priority_over_batch_department():
    people = [person('同名', '111', '甲店'), person('同名', '222', '乙店'), person('甲同事', '333', '甲店')]
    rows = [{'_row': 2, '录入人': '同名', '录入人工号': '222'}, {'_row': 3, '维护人': '甲同事'}]
    s = state(people, {'甲店': ['A'], '乙店': ['B']})
    assert named(analyze(source(rows), HEADERS, s))[0]['final']['id'] == 222
    rows[0].pop('录入人工号')
    s['assignments']['["同名",""]'] = {**people[1], 'active': True}
    assert named(analyze(source(rows), HEADERS, s))[0]['final']['id'] == 222


def test_unique_roster_replaces_stale_fields_and_code_only_gaps_are_hidden():
    task = source([{'_row': 2, '录入人': '在册甲', '录入人工号': '旧工号', '录入部门': '旧部门', '录入部门代码': '旧代码'},
                   {'_row': 3, '录入人': '未知'}])
    task['role_state'] = state(codes={})
    task['role_analysis'] = analyze(task['role_source'], HEADERS, task['role_state'])
    r = named(task['role_analysis'])[0]
    assert r['final'] == {'name': '在册甲', 'id': 12345, 'dept': '总公司门店A', 'code': None}
    assert [g['name'] for g in service.task_result(task)['groups']] == ['未知']
    assert task['role_analysis']['counts']['manualNames'] == 1
    assert service.task_result(task, q='在册甲')['groups'] == []
    assert task['role_analysis']['departmentGaps'] == ['总公司门店A']


def test_source_identity_groups_are_not_collapsed_into_one_roster_person():
    rows = [{'_row': 2, '录入人': '同名', '录入人工号': '111'}, {'_row': 3, '录入人': '同名', '录入人工号': '222'}]
    result = analyze(source(rows), HEADERS, state([person('同名', '111', '甲店')], {'甲店': ['A']}))
    assert named(result)[0]['final']['id'] == 111
    assert named(result)[1]['final']['id'] is None
    assert result['counts']['unassignedNames'] == 1


def setup_task():
    u = user(); group, _, _ = import_files(u)
    task = source([{'_row': 2, '房源编号': '房1', '小区': '项目甲', '录入人': '待分配甲', '维护人': '待分配乙'},
                   {'_row': 3, '房源编号': '房2', '小区': '项目乙', '录入人': '待分配甲'}])
    task['user_id'] = u.id
    service.analyze_task(task, u, group['id'], group['revision'])
    target = next(p for p in group['data']['roster'] if p['name'] == '在册甲')
    keys = [g['key'] for g in task['role_analysis']['groups']]
    return u, group, task, target, keys


def test_batch_assigns_all_projects_and_roles_in_one_revision_and_retry_once():
    u, group, task, target, keys = setup_task(); key = uuid.uuid4().hex
    result = service.replace_many(task, u, keys, target['key'], 1, group['revision'], True, key)
    assert result['affectedNames'] == 2 and result['affectedPositions'] == 3 and result['affectedHouses'] == 2
    assert result['counts']['unassignedNames'] == 0 and result['groups'] == []
    assert all(r['final']['name'] == '在册甲' and r['final']['id'] == 12345 for r in named(task['role_analysis']))
    saved = service.get_group(group['id'], u.id)
    assert saved['revision'] == group['revision'] + 1
    assert len([v for v in saved['history'] if v['action'] == 'batch_assignments']) == 1
    assert service.replace_many(task, u, list(reversed(keys)), target['key'], 1, group['revision'], True, key) == result
    assert service.get_group(group['id'], u.id)['revision'] == saved['revision']
    another = source(task['rows']); another['user_id'] = u.id
    assert service.analyze_task(another, u, group['id'])['counts']['unassignedNames'] == 0
    with pytest.raises(service.RoleError, match='请求标识'):
        service.replace_many(task, u, keys[:1], target['key'], 1, group['revision'], True, key)


@pytest.mark.parametrize('problem', ['group', 'target', 'analysis', 'revision'])
def test_invalid_batch_has_no_partial_mutation(problem):
    u, group, task, target, keys = setup_task(); before = deepcopy(task)
    args = [keys, target['key'], 1, group['revision']]
    if problem == 'group': args[0] = [keys[0], 'missing']
    if problem == 'target': args[1] = 'missing'
    if problem == 'analysis': args[2] = 2
    if problem == 'revision': args[3] += 1
    with pytest.raises(service.RoleError):
        service.replace_many(task, u, *args, True, uuid.uuid4().hex)
    assert task == before
    assert service.get_group(group['id'], u.id)['revision'] == group['revision']


def test_batch_local_only_and_persistence_failure_leave_other_state_intact(monkeypatch):
    u, group, task, target, keys = setup_task()
    before = deepcopy(task)
    def fail(*args): raise service.RoleError('并发更新', 409)
    monkeypatch.setattr(service, 'save_assignments', fail)
    with pytest.raises(service.RoleError):
        service.replace_many(task, u, keys, target['key'], 1, group['revision'], True, uuid.uuid4().hex)
    assert task == before
    r = service.replace_many(task, u, keys, target['key'], 1, group['revision'], False, uuid.uuid4().hex)
    assert r['counts']['unassignedNames'] == 0
    assert service.get_group(group['id'], u.id)['revision'] == group['revision']


def test_batch_api_validates_size_ownership_and_hidden_people():
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'}).status_code == 200
        u, group, task, target, keys = setup_task(); core.TASKS[task['id']] = task
        body = {'groupKeys': keys, 'targetKey': target['key'], 'analysisVersion': 1, 'revision': group['revision'],
                'persist': True, 'requestKey': uuid.uuid4().hex}
        assert client.post(f'/api/tasks/{task["id"]}/roles/replace-batch', json={**body, 'groupKeys': []}).status_code == 422
        task['user_id'] = -1
        assert client.post(f'/api/tasks/{task["id"]}/roles/replace-batch', json=body).status_code in [403, 404]
        task['user_id'] = u.id
        response = client.post(f'/api/tasks/{task["id"]}/roles/replace-batch', json=body)
        assert response.status_code == 200, response.text
        assert client.get(f'/api/tasks/{task["id"]}/roles').json()['groups'] == []
        assert client.post(f'/api/tasks/{task["id"]}/roles/replace-batch', json=body).json() == response.json()
        current = response.json()
        rejected = client.post(f'/api/tasks/{task["id"]}/roles/replace-batch', json={**body,
            'analysisVersion': current['analysisVersion'], 'revision': current['revision'], 'requestKey': uuid.uuid4().hex})
        assert rejected.status_code == 409


def test_durable_retry_recovers_after_commit_but_before_task_readback(monkeypatch):
    u, group, task, target, keys = setup_task(); request_key = uuid.uuid4().hex
    original_analyze = service.analyze_input; calls = 0
    def fail_once(*args):
        nonlocal calls
        calls += 1
        if calls == 2: raise RuntimeError('simulated interruption after durable commit')
        return original_analyze(*args)
    monkeypatch.setattr(service, 'analyze_input', fail_once)
    before = deepcopy(task['role_state'])
    with pytest.raises(RuntimeError):
        service.replace_many(task, u, keys, target['key'], 1, group['revision'], True, request_key)
    assert task['role_state'] == before
    assert service.get_group(group['id'], u.id)['revision'] == group['revision'] + 1
    result = service.replace_many(task, u, keys, target['key'], 1, group['revision'], True, request_key)
    assert result['counts']['unassignedNames'] == 0
    assert service.get_group(group['id'], u.id)['revision'] == group['revision'] + 1


def test_local_batch_refuses_a_new_roster_revision_without_partial_changes():
    u, group, task, target, keys = setup_task()
    before = deepcopy(task)
    service.save_rule(group['id'], group['revision'], 'assignments', '其他原姓名', target['key'], True, uuid.uuid4().hex, u)
    with pytest.raises(service.RoleError, match='已更新'):
        service.replace_many(task, u, keys, target['key'], 1, group['revision'], False, uuid.uuid4().hex)
    assert task == before


def test_role_filter_paginates_people_but_assignment_updates_every_role_and_project():
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'}).status_code == 200
        u, group, task, target, _ = setup_task()
        task['role_source']['rows'][1]['维护人'] = '待分配甲'
        task['role_source']['rows'].append({'_row': 4, '房源编号': '房3', '小区': '项目丙', '录入人': '待分配丙'})
        service.analyze_task(task, u, group['id'], group['revision'])
        core.TASKS[task['id']] = task
        url = f'/api/tasks/{task["id"]}/roles'
        original = deepcopy(task['role_analysis'])
        filtered = client.get(url, params={'roles': '维护', 'pageSize': 1}).json()
        assert filtered['total'] == 2 and len(filtered['groups']) == 1
        second = client.get(url, params={'roles': '维护', 'pageSize': 1, 'page': 2}).json()
        assert {g['name'] for g in filtered['groups'] + second['groups']} == {'待分配甲', '待分配乙'}
        combined = client.get(url, params=[('roles', '维护'), ('roles', '录入')]).json()
        assert combined['total'] == 3  # A person appearing in both roles appears once.
        assert client.get(url, params={'roles': '图片'}).json()['total'] == 0
        assert client.get(url, params={'roles': '维护', 'q': '丙'}).json()['total'] == 0
        assert client.get(url, params={'roles': '未知角色'}).status_code == 400
        assert client.get(url).json()['total'] == 3
        assert task['role_analysis'] == original  # Filtering never narrows the analysis/export.
        selected = client.get(url, params={'roles': '维护', 'q': '甲'}).json()
        assert selected['groups'][0]['roles'] == ['录入', '维护']
        assert selected['groups'][0]['positions'] == 3
        assert selected['counts'] == combined['counts']  # Remaining work is always batch-wide.
        body = {'groupKeys': [g['key'] for g in selected['groups']], 'targetKey': target['key'],
                'analysisVersion': selected['analysisVersion'], 'revision': group['revision'],
                'persist': False, 'requestKey': uuid.uuid4().hex}
        changed = client.post(url + '/replace-batch', json=body)
        assert changed.status_code == 200, changed.text
        assert changed.json()['affectedPositions'] == 3
        assert changed.json()['affectedHouses'] == 2
        records = named(task['role_analysis'])
        assert all(r['final'] == {'name': '在册甲', 'id': 12345, 'dept': '总公司门店A', 'code': '000A'}
                   for r in records if r['original']['name'] == '待分配甲')
        assert all(r['final']['name'] == r['original']['name'] for r in records if r['original']['name'] != '待分配甲')
        assert client.get(url, params={'roles': '维护'}).json()['total'] == 1
