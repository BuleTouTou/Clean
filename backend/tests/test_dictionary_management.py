from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event, current_thread
from types import SimpleNamespace

import openpyxl
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import dictionary_service as service
from backend.dictionary_api import router
from backend.dictionary_models import DictionaryAlias, DictionaryAudit, DictionaryImport, DictionaryVersion
from backend.db import get_session_factory


ADMIN = SimpleNamespace(id=1, name='管理员', username='admin', role='admin')
USER = SimpleNamespace(id=2, name='维护者', username='maintainer', role='user')
ESTATE_HEADERS = ['行政区', '商圈', '小区', '期名', '别名', '来源额外信息']
UNIT_HEADERS = ['行政区', '商圈', '楼盘', '期名', '座栋', '单元', '来源额外信息']


def workbook(path, headers, rows):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = '导出结果'
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    book.save(path)
    return path


@pytest.fixture
def dictionary(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "dictionary.sqlite"}')
    monkeypatch.setenv('WORK_DIR', str(tmp_path / 'work'))
    estates = [['海淀', '学院路', '甲小区', '', '来源甲', '保留甲'], ['朝阳', '望京', '乙小区', '', '来源乙', '保留乙']]
    units = [['海淀', '学院路', '甲小区', '', '1号楼', 0, '零值'],
        ['海淀', '学院路', '甲小区', '', '1号楼', 0, '零值'],
        ['海淀', '学院路', '甲小区', '', '2号楼', None, '空单元'],
        ['海淀', '学院路', '来源未对应', '', '3号楼', 1, '待核对']]
    estate_path = workbook(tmp_path / 'estates.xlsx', ESTATE_HEADERS, estates)
    unit_path = workbook(tmp_path / 'units.xlsx', UNIT_HEADERS, units)
    service.ensure_initialized(estate_path, unit_path)
    records = service.list_dictionary()['items']
    ids = {group['name']: group['records'][0]['id'] for group in records}
    return {'dir': tmp_path, 'estates': estates, 'units': units, 'ids': ids, 'estate_path': estate_path, 'unit_path': unit_path}


def edit(dictionary, extra, override=None):
    estate_id = dictionary['ids']['甲小区']
    record = service.get_record(estate_id)
    return service.save_aliases(estate_id, record['revision'], extra, override, USER)


def preview(dictionary, alias):
    estates = [list(row) for row in dictionary['estates']]
    estates[0][4] = alias
    path = workbook(dictionary['dir'] / 'incoming.xlsx', ESTATE_HEADERS, estates)
    return service.create_preview(ADMIN, estate_file=path, use_current_unit=True)


def publish(batch, resolutions=None):
    return service.publish_preview(batch['id'], batch['baseVersion'], resolutions or {}, ADMIN)


def test_complete_source_zero_empty_duplicates_and_no_units(dictionary):
    result = service.list_dictionary(q='甲小区', page_size=1)
    record = result['items'][0]['records'][0]
    assert result['exactQuery'] and record['buildingCount'] == 2
    assert record['unitCount'] == 1 and record['rawUnitCount'] == 3
    assert record['sourceFields']['来源额外信息'] == '保留甲'
    assert {(row['building'], row['unit'], row['rawCount']) for row in record['rows']} == {('1号楼', '0', 2), ('2号楼', '', 1)}
    assert result['counts']['rawUnits'] == 4 and result['counts']['unassociated'] == 1
    assert service.get_record(dictionary['ids']['乙小区'])['rows'] == []
    snapshot = service.dictionary_snapshot()
    assert snapshot['unit_catalog']['by_identity'][dictionary['ids']['甲小区']]['1号楼'] == {'0'}
    assert snapshot['unit_catalog']['by_identity'][dictionary['ids']['乙小区']] == {}


def test_supplements_survive_change_clear_overlap_restore_and_reinitialization(dictionary):
    original_version = service.current_version()
    edit(dictionary, ['来源甲', '补充一', '补充二'])
    old_task = service.dictionary_snapshot()
    first = preview(dictionary, '补充一')
    assert first['summary']['sourceConflicts'] == 0
    publish(first)
    record = service.get_record(dictionary['ids']['甲小区'])
    assert record['extraAliases'] == ['来源甲', '补充一', '补充二']
    assert record['effectiveAliases'] == ['补充一', '来源甲', '补充二']
    assert old_task['estates'][0]['aliases'] == ['来源甲', '补充一', '补充二']
    assert service.dictionary_snapshot(old_task['version'])['estates'][0]['source_alias'] == '来源甲'
    publish(preview(dictionary, ''))
    assert service.get_record(dictionary['ids']['甲小区'])['extraAliases'] == ['来源甲', '补充一', '补充二']
    edit(dictionary, ['来源甲', '补充一', '补充二', '后来补充'])
    restored = service.create_restore_preview(original_version, ADMIN)
    publish(restored)
    record = service.get_record(dictionary['ids']['甲小区'])
    assert record['sourceAlias'] == '来源甲' and record['extraAliases'][-1] == '后来补充'
    head = service.current_version()
    service.ensure_initialized(dictionary['estate_path'], dictionary['unit_path'])
    assert service.current_version() == head
    with get_session_factory()() as session:
        assert len(list(session.scalars(select(DictionaryAlias).where(DictionaryAlias.active.is_(True))))) == 4


def test_source_three_way_uses_latest_source_baseline_and_never_deletes_supplements(dictionary):
    edit(dictionary, ['用户保留'], '用户修正')
    batch = preview(dictionary, '上游二版')
    conflict = next(item for item in batch['conflicts'] if item['type'] == 'source_override')
    with pytest.raises(service.DictionaryError) as blocked:
        publish(batch)
    assert blocked.value.status == 409
    assert service.get_record(dictionary['ids']['甲小区'])['sourceAlias'] == '来源甲'
    publish(batch, {conflict['id']: {'action': 'keep_user'}})
    assert service.get_record(dictionary['ids']['甲小区'])['effectiveAliases'] == ['用户修正', '用户保留']
    unchanged_source = preview(dictionary, '上游二版')
    assert unchanged_source['summary']['sourceConflicts'] == 0
    publish(unchanged_source)
    third = preview(dictionary, '上游三版')
    conflict = next(item for item in third['conflicts'] if item['type'] == 'source_override')
    assert (conflict['base'], conflict['user'], conflict['incoming']) == ('上游二版', '用户修正', '上游三版')
    publish(third, {conflict['id']: {'action': 'use_source'}})
    record = service.get_record(dictionary['ids']['甲小区'])
    assert record['sourceOverride'] is None and record['extraAliases'] == ['用户保留']


def test_empty_source_override_is_a_deliberate_suppression(dictionary):
    edit(dictionary, ['用户保留'], '')
    assert service.get_record(dictionary['ids']['甲小区'])['effectiveAliases'] == ['用户保留']
    publish(preview(dictionary, '来源甲'))
    assert service.get_record(dictionary['ids']['甲小区'])['sourceOverride'] == ''
    changed = preview(dictionary, '新来源')
    conflict = next(item for item in changed['conflicts'] if item['type'] == 'source_override')
    assert conflict['user'] == ''
    publish(changed, {conflict['id']: {'action': 'manual', 'value': ''}})
    assert service.get_record(dictionary['ids']['甲小区'])['effectiveAliases'] == ['用户保留']


def test_concurrent_users_cannot_overwrite_each_other(dictionary):
    estate_id = dictionary['ids']['甲小区']
    revision = service.get_record(estate_id)['revision']
    barrier = Barrier(2)
    def save(value):
        barrier.wait()
        try:
            return ('saved', service.save_aliases(estate_id, revision, [value], None, USER))
        except service.DictionaryError as exc:
            return ('rejected', exc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(save, ['维护者一', '维护者二']))
    assert sorted(item[0] for item in outcomes) == ['rejected', 'saved']
    winner = next(item[1] for item in outcomes if item[0] == 'saved')
    loser = next(item[1] for item in outcomes if item[0] == 'rejected')
    assert loser.status == 409 and loser.detail['latest']['extraAliases'] == winner['extraAliases']
    assert service.get_record(estate_id)['extraAliases'] == winner['extraAliases']
    with get_session_factory()() as session:
        assert len(list(session.scalars(select(DictionaryAudit).where(DictionaryAudit.action == 'aliases')))) == 1


def test_user_edit_after_preview_refreshes_and_preserves_new_content(dictionary):
    batch = preview(dictionary, '新来源')
    edit(dictionary, ['预览后新增'])
    with pytest.raises(service.DictionaryError) as stale:
        publish(batch)
    refreshed = stale.value.detail['preview']
    assert refreshed['baseVersion'] > batch['baseVersion']
    published = publish(refreshed)
    assert service.get_record(dictionary['ids']['甲小区'])['extraAliases'] == ['预览后新增']
    assert publish(refreshed)['publishedVersion'] == published['publishedVersion']


def test_real_publish_race_cannot_miss_user_write(dictionary, monkeypatch):
    batch = preview(dictionary, '新来源')
    at_claim, release = Event(), Event()
    original = service._claim_head
    def interleave(session, expected):
        if current_thread().name.startswith('importer'):
            at_claim.set()
            assert release.wait(10)
        return original(session, expected)
    monkeypatch.setattr(service, '_claim_head', interleave)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='importer') as pool:
        future = pool.submit(publish, batch)
        assert at_claim.wait(10)
        edit(dictionary, ['并发新增必须保留'])
        release.set()
        with pytest.raises(service.DictionaryError) as result:
            future.result()
    assert result.value.status == 409
    assert result.value.detail['preview']['baseVersion'] == service.current_version()
    record = service.get_record(dictionary['ids']['甲小区'])
    assert record['sourceAlias'] == '来源甲' and record['extraAliases'] == ['并发新增必须保留']
    assert service.get_preview(batch['id'])['publishedVersion'] is None


def test_same_batch_published_during_stale_check_returns_published(dictionary, monkeypatch):
    batch = preview(dictionary, '新来源')
    current = service.current_version
    raced = False
    def interleave():
        nonlocal raced
        if not raced:
            raced = True
            publish(batch)
        return current()
    monkeypatch.setattr(service, 'current_version', interleave)
    result = publish(batch)
    assert result['state'] == 'published'
    assert result['publishedVersion'] == current()
    with get_session_factory()() as session:
        assert len(list(session.scalars(select(DictionaryVersion)))) == 2


def test_concurrent_edits_to_different_estates_preserve_both_user_layers(dictionary):
    ids = list(dictionary['ids'].values())
    barrier = Barrier(2)
    def save(row_id):
        record = service.get_record(row_id)
        barrier.wait()
        return service.save_aliases(row_id, record['revision'], ['独立别名' + row_id], None, USER)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(save, ids))
    assert len(saved) == 2
    snapshot = service.dictionary_snapshot()
    by_id = {row['stable_id']: row for row in snapshot['estates']}
    assert all(by_id[row_id]['extra_aliases'] == ['独立别名' + row_id] for row_id in ids)


def test_admin_identity_mapping_preserves_stable_and_legacy_candidate_ids(dictionary):
    initial = edit(dictionary, ['不能转移到猜测楼盘'])
    estates = [list(row) for row in dictionary['estates']]
    estates[0][2] = '甲小区新名称'
    path = workbook(dictionary['dir'] / 'rename.xlsx', ESTATE_HEADERS, estates)
    batch = service.create_preview(ADMIN, estate_file=path, use_current_unit=True)
    identity = next(item for item in batch['conflicts'] if item['type'] == 'identity')
    resolutions = {item['id']: {'action': 'confirm'} for item in batch['conflicts'] if item['type'] not in {'identity', 'duplicate_identity'}}
    resolutions[identity['id']] = {'action': 'map', 'estateId': initial['id']}
    publish(batch, resolutions)
    record = service.get_record(initial['id'])
    assert record['name'] == '甲小区新名称' and record['candidateId'] == initial['candidateId']
    assert record['extraAliases'] == initial['extraAliases']


def test_deactivation_keeps_permanent_aliases_and_restore_reactivates(dictionary):
    original_version = service.current_version()
    edit(dictionary, ['停用也必须保留'])
    path = workbook(dictionary['dir'] / 'without-a.xlsx', ESTATE_HEADERS, [dictionary['estates'][1]])
    batch = service.create_preview(ADMIN, estate_file=path, use_current_unit=True)
    with pytest.raises(service.DictionaryError):
        publish(batch)
    resolutions = {item['id']: {'action': 'confirm'} for item in batch['conflicts']}
    publish(batch, resolutions)
    record = service.get_record(dictionary['ids']['甲小区'])
    assert not record['active'] and record['extraAliases'] == ['停用也必须保留']
    with get_session_factory()() as session:
        alias = session.scalar(select(DictionaryAlias).where(DictionaryAlias.estate_id == record['id']))
        assert alias.active
    restored = service.create_restore_preview(original_version, ADMIN)
    publish(restored, {item['id']: {'action': 'confirm'} for item in restored['conflicts']})
    assert service.get_record(record['id'])['active']
    assert service.get_record(record['id'])['extraAliases'] == ['停用也必须保留']


def test_new_shared_alias_requires_confirmation_and_retains_candidates(dictionary):
    estate_id = dictionary['ids']['甲小区']
    record = service.get_record(estate_id)
    with pytest.raises(service.DictionaryError) as conflict:
        service.save_aliases(estate_id, record['revision'], ['乙小区'], None, USER)
    keys = [item['id'] for item in conflict.value.detail['conflicts']]
    service.save_aliases(estate_id, record['revision'], ['乙小区'], None, USER, keys)
    result = service.list_dictionary(q='乙小区')
    assert {record['id'] for group in result['items'] for record in group['records']} == set(dictionary['ids'].values())
    snapshot = service.dictionary_snapshot()
    assert len(snapshot['estates']) == 2


def test_api_permissions_field_allowlist_and_conflict_response(dictionary):
    app = FastAPI()
    def admin_only():
        raise HTTPException(403, '仅管理员可操作')
    app.include_router(router(lambda: USER, admin_only))
    with TestClient(app) as client:
        result = client.get('/api/dictionary', params={'q': '甲小区'})
        assert result.status_code == 200
        record = result.json()['items'][0]['records'][0]
        response = client.put(f'/api/dictionary/{record["id"]}/aliases', json={
            'revision': record['revision'], 'extraAliases': ['API保存'], 'sourceOverride': None, 'name': '越权名称'})
        assert response.status_code == 422
        response = client.put(f'/api/dictionary/{record["id"]}/aliases', json={
            'revision': record['revision'], 'extraAliases': ['API保存'], 'sourceOverride': None})
        assert response.status_code == 200
        stale = client.put(f'/api/dictionary/{record["id"]}/aliases', json={
            'revision': record['revision'], 'extraAliases': ['过期内容'], 'sourceOverride': None})
        assert stale.status_code == 409 and stale.json()['detail']['latest']['extraAliases'] == ['API保存']
        assert client.get('/api/dictionary/versions').status_code == 403
        assert client.post('/api/dictionary/imports/preview').status_code == 403
        assert client.post('/api/dictionary/versions/1/restore-preview').status_code == 403


def test_archive_failure_leaves_head_and_aliases_intact(dictionary, monkeypatch):
    edit(dictionary, ['保存后不能丢'])
    head = service.current_version()
    class BrokenStorage:
        def upload_file(self, path, key):
            raise RuntimeError('object store unavailable')
    monkeypatch.setattr(service, 'get_storage', lambda: BrokenStorage())
    with pytest.raises(RuntimeError):
        preview(dictionary, '未归档不能发布')
    assert service.current_version() == head
    assert service.get_record(dictionary['ids']['甲小区'])['extraAliases'] == ['保存后不能丢']
    versions = service.list_versions()
    assert all('localPath' not in metadata and 'objectKey' not in metadata for version in versions['items'] for metadata in version['files'].values())


def test_undo_selected_edit_preserves_later_supplements_and_rejects_newer_source_override(dictionary):
    first = edit(dictionary, ['第一条'], '第一修正')
    event_id = first['history'][0]['id']
    second = edit(dictionary, ['第一条', '后续新增'], '第一修正')
    restored = service.undo_alias_change(first['id'], event_id, second['revision'], USER)
    assert restored['extraAliases'] == ['后续新增'] and restored['sourceOverride'] is None
    correction = edit(dictionary, ['后续新增'], '旧来源修正')
    event_id = correction['history'][0]['id']
    newer = edit(dictionary, ['后续新增'], '新来源修正')
    with pytest.raises(service.DictionaryError) as conflict:
        service.undo_alias_change(first['id'], event_id, newer['revision'], USER)
    assert conflict.value.status == 409
    assert service.get_record(first['id'])['sourceOverride'] == '新来源修正'
