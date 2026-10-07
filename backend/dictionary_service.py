"""Versioned dictionary maintenance; upstream refreshes never write user alias rows."""
from __future__ import annotations

import copy
import gzip
import io
import hashlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
import weakref
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timezone

import openpyxl
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError

from .db import get_database_schema, get_database_url, get_session_factory, init_db
from .dictionary_models import (DictionaryAlias, DictionaryAudit, DictionaryEstate,
    DictionaryHead, DictionaryImport, DictionarySource, DictionaryVersion)
from .storage import get_storage

ROOT = Path(__file__).resolve().parent.parent
RESOURCE_FILES = {'estate': ROOT / 'resources/北京楼盘字典.xlsx', 'unit': ROOT / 'resources/北京楼盘-单元.xlsx'}
_INITIALIZE_LOCK = threading.RLock()
_SOURCE_LOCK = threading.RLock()
_LIVE_SOURCES = weakref.WeakValueDictionary()
_READY_DATABASES: set[tuple] = set()
ALIAS_SEPARATOR = re.compile(r'[,，、;/；|]')


class DictionaryError(ValueError):
    def __init__(self, message, status=400, **details):
        super().__init__(message)
        self.status = status
        self.detail = {'message': message, **details}


def _key():
    return get_database_url(), get_database_schema()


def _text(value):
    return '' if value is None else str(value).strip()


def _time(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _pack(data):
    # Stream raw rows to avoid allocating one enormous Unicode/UTF-8 JSON document.
    lists = {key: value for key, value in data.items() if isinstance(value, list)}
    meta = {key: value for key, value in data.items() if not isinstance(value, list)}
    header = {'format': 'dictionary-rows-v1', 'meta': meta, 'lists': {key: len(value) for key, value in lists.items()}}
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode='wb', mtime=0) as stream:
        stream.write((json.dumps(header, ensure_ascii=False, separators=(',', ':'), default=str) + '\n').encode())
        for rows in lists.values():
            buffer, size = [], 0
            for row in rows:
                encoded = (json.dumps(row, ensure_ascii=False, separators=(',', ':'), default=str) + '\n').encode()
                buffer.append(encoded)
                size += len(encoded)
                if size >= 512 * 1024:
                    stream.write(b''.join(buffer))
                    buffer, size = [], 0
            if buffer:
                stream.write(b''.join(buffer))
    return output.getvalue()


def _unpack(data, reused_lists=None):
    # Repeated districts/community/building/unit strings are shared across 391k rows.
    strings = {}
    def intern_values(record):
        for key, value in record.items():
            if isinstance(value, str):
                record[key] = strings.setdefault(value, value)
        return record
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode='rb') as stream:
        first = stream.readline()
        header = json.loads(first, object_hook=intern_values)
        if header.get('format') != 'dictionary-rows-v1':
            # Compatibility for snapshots written before the streaming representation.
            return header
        result = header['meta']
        for key, count in header['lists'].items():
            reused = (reused_lists or {}).get(key)
            if reused is not None and len(reused) == count:
                for _ in range(count):
                    stream.readline()
                result[key] = reused
            else:
                result[key] = [json.loads(stream.readline(), object_hook=intern_values) for _ in range(count)]
        return result


def aliases(value):
    values = value if isinstance(value, list) else ALIAS_SEPARATOR.split(_text(value))
    return list(dict.fromkeys(_text(item) for item in values if _text(item)))


def _alias_set(value):
    return frozenset(aliases(value))


def _name(fields):
    return _text(fields.get('小区', fields.get('楼盘')))


def _identity(fields):
    # Exact source values establish identity; aliases and file ordering never do.
    return tuple((_text(fields.get('行政区')), _text(fields.get('商圈')), _name(fields), _text(fields.get('期名'))))


def _norm(value, compact=False):
    text = unicodedata.normalize('NFKC', _text(value)).replace('\r', '').replace('\n', '').casefold()
    if compact:
        text = re.sub(r'[（(][^）)]*[）)]', '', text)
        text = re.sub(r'[\s·•,，.。\-_—/\\#号座栋幢楼]', '', text)
    return text


def _estate_norm(value, compact=False):
    text = re.sub(r'[（）()]', '', _text(value))
    zones = {'一': 'A', '二': 'B', '两': 'B', '三': 'C', '四': 'D', '五': 'E', '六': 'F', '七': 'G', '八': 'H', '九': 'I', '十': 'J'}
    def replace(match):
        token = match.group(1).upper()
        if token.isdigit() and 1 <= int(token) <= 26:
            token = chr(64 + int(token))
        return zones.get(token, token) + '区'
    text = re.sub(r'(?<![A-Za-z0-9一二两三四五六七八九十])([A-Za-z]|\d{1,2}|[一二两三四五六七八九十])区', replace, text, flags=re.I)
    return _norm(text, compact)


def _candidate_id(fields):
    values = [_name(fields), fields.get('期名'), fields.get('行政区'), fields.get('商圈')]
    return hashlib.sha256('\x1f'.join(_norm(item, True) for item in values).encode()).hexdigest()[:20]


def _read_xlsx(path, kind):
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        worksheet = workbook['导出结果'] if '导出结果' in workbook.sheetnames else workbook[workbook.sheetnames[0]]
        worksheet.reset_dimensions()  # WPS sometimes reports A1:A1 despite a complete file.
        iterator = worksheet.iter_rows(values_only=True)
        headers = [_text(value) for value in next(iterator, ())]
        required = ['行政区', '商圈', '期名'] + (['别名'] if kind == 'estate' else ['座栋', '单元'])
        missing = [item for item in required if item not in headers]
        if '小区' not in headers and '楼盘' not in headers:
            missing.append('小区或楼盘')
        if missing or len(headers) != len(set(headers)) or any(not item for item in headers):
            raise DictionaryError('字典表头无效或缺少必要字段：' + '、'.join(missing or ['空白或重复表头']))
        records, strings = [], {}
        for row_number, values in enumerate(iterator, 2):
            fields = {header: (values[index] if index < len(values) else None) for index, header in enumerate(headers)}
            for key, value in fields.items():
                if isinstance(value, str):
                    fields[key] = strings.setdefault(value, value)
            if not any(value is not None and value != '' for value in fields.values()):
                continue
            if not _name(fields):
                raise DictionaryError(f'第 {row_number} 行未提供楼盘名称')
            records.append({'fields': fields, 'row': row_number})
        if not records:
            raise DictionaryError('字典文件没有有效资料行')
        return records
    finally:
        workbook.close()


def _file_archive(path, kind, batch_id):
    directory = Path(os.getenv('WORK_DIR', str(ROOT / 'data'))) / 'dictionary-files' / batch_id
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'{kind}.xlsx'
    if path.resolve() != target.resolve():
        shutil.copyfile(path, target)
    checksum = hashlib.sha256()
    with target.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            checksum.update(chunk)
    digest = checksum.hexdigest()
    info = {'name': path.name, 'sha256': digest, 'size': target.stat().st_size, 'localPath': str(target.resolve())}
    storage = get_storage()
    if storage:
        object_key = f'housing-cleaner/dictionary/{batch_id}/{kind}.xlsx'
        storage.upload_file(target, object_key)
        info['objectKey'] = object_key
    return info


def _actor(user):
    return (getattr(user, 'id', None), getattr(user, 'name', '') or getattr(user, 'username', ''))


def _audit(session, estate_id, version, action, user, before, after):
    actor_id, actor_name = _actor(user)
    session.add(DictionaryAudit(id=uuid.uuid4().hex, estate_id=estate_id, version_id=version,
        action=action, actor_id=actor_id, actor_name=actor_name, before=before, after=after, created_at=time.time()))


def _new_version(session, source_id, overlays, action, user=None, restored_from=None):
    actor_id, actor_name = _actor(user)
    version = DictionaryVersion(source_id=source_id, overlays=copy.deepcopy(overlays), action=action,
        actor_id=actor_id, actor_name=actor_name, restored_from=restored_from, created_at=time.time())
    session.add(version)
    session.flush()
    return version


def _claim_head(session, expected):
    # The no-op CAS obtains a row/write lock before examining or changing user layers.
    claimed = session.execute(update(DictionaryHead).where(DictionaryHead.id == 1,
        DictionaryHead.version_id == expected).values(version_id=expected)).rowcount
    if claimed != 1:
        raise DictionaryError('字典已变化，请重新预览后发布', 409, latestVersion=current_version())


def ensure_initialized(estate_path=None, unit_path=None):
    """Initialize once; later image/resource updates cannot replace database content."""
    with _INITIALIZE_LOCK:
        if _key() not in _READY_DATABASES:
            init_db()
            _READY_DATABASES.add(_key())
        Session = get_session_factory()
        with Session() as session:
            head = session.get(DictionaryHead, 1)
            if head:
                return head.version_id
        estate_rows = _read_xlsx(Path(estate_path or RESOURCE_FILES['estate']), 'estate')
        unit_rows = _read_xlsx(Path(unit_path or RESOURCE_FILES['unit']), 'unit')
        identities = [_identity(row['fields']) for row in estate_rows]
        if len(identities) != len(set(identities)):
            raise DictionaryError('初始化楼盘身份重复，必须先核对')
        batch_id = uuid.uuid4().hex
        files = {kind: _file_archive(Path(path), kind, batch_id) for kind, path in
            [('estate', estate_path or RESOURCE_FILES['estate']), ('unit', unit_path or RESOURCE_FILES['unit'])]}
        now = time.time()
        for row in estate_rows:
            row.update(id=uuid.uuid4().hex, candidateId=_candidate_id(row['fields']), active=True)
        data = {'estates': estate_rows, 'units': unit_rows}
        counts = _source_counts(data)
        try:
            with Session.begin() as session:
                # The singleton unique key also protects initialization across application workers.
                if session.get(DictionaryHead, 1):
                    return session.get(DictionaryHead, 1).version_id
                source = DictionarySource(id=batch_id, data=_pack(data), files=files, counts=counts, created_at=now)
                session.add(source)
                session.flush()
                session.execute(DictionaryEstate.__table__.insert(), [{'id': row['id'], 'candidate_id': row['candidateId'],
                    'revision': 1, 'active': True, 'source_override': None, 'override_base': _text(row['fields'].get('别名')),
                    'updated_at': now, 'updated_by': None} for row in estate_rows])
                version = _new_version(session, source.id, {}, 'initialize')
                session.add(DictionaryHead(id=1, version_id=version.id))
                return version.id
        except IntegrityError:
            with Session() as session:
                head = session.get(DictionaryHead, 1)
                if head:
                    return head.version_id
            raise


def current_version():
    Session = get_session_factory()
    with Session() as session:
        head = session.get(DictionaryHead, 1)
        return head.version_id if head else ensure_initialized()


def _source_counts(data):
    """Count raw/source data without constructing a second full matching catalog."""
    identities, raw_associated = {}, 0
    for row in data['estates']:
        if row.get('active', True):
            identities.setdefault(_identity(row['fields']), []).append(row['id'])
    by_record, signatures = {}, set()
    for raw in data['units']:
        fields = raw['fields']
        signature = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str).encode()).digest()
        signatures.add(signature)
        associated = identities.get(_identity(fields), [])
        if len(associated) == 1:
            raw_associated += 1
            by_record.setdefault(associated[0], set()).add((_text(fields.get('座栋')), _text(fields.get('单元'))))
    return {'estates': sum(row.get('active', True) for row in data['estates']),
        'buildings': sum(len({building for building, unit in rows if building}) for rows in by_record.values()),
        'units': sum(sum(unit != '' for building, unit in rows) for rows in by_record.values()),
        'rawUnits': len(data['units']), 'associatedRawUnits': raw_associated,
        'unassociated': len(data['units']) - raw_associated, 'uniqueRawUnits': len(signatures)}


def _derive(data):
    records = {row['id']: row for row in data['estates']}
    identities = {}
    for row in data['estates']:
        if row.get('active', True):
            identities.setdefault(_identity(row['fields']), []).append(row['id'])
    rows_by_id = {row_id: {} for row_id in records}
    unassociated = {}
    by_estate_norm, by_estate_phase, phases_by_estate, phase_labels, estate_labels = {}, {}, {}, {}, {}
    by_identity = {row_id: {} for row_id, row in records.items() if row.get('active', True)}
    raw_associated = 0
    for raw in data['units']:
        fields = raw['fields']
        name, phase = _name(fields), _text(fields.get('期名'))
        building, unit = _text(fields.get('座栋')), _text(fields.get('单元'))
        associated = identities.get(_identity(fields), [])
        signature = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str).encode()).digest()
        bucket = rows_by_id[associated[0]] if len(associated) == 1 else unassociated
        if signature not in bucket:
            bucket[signature] = {'building': building, 'unit': unit, 'rawCount': 0, 'sourceFields': fields, 'sourceRow': raw['row']}
        bucket[signature]['rawCount'] += 1
        if len(associated) == 1:
            raw_associated += 1
            if building:
                by_identity.setdefault(associated[0], {}).setdefault(building, set()).add(unit)
        if not name or not building:
            continue
        estate_key, phase_key = _estate_norm(name, True), _estate_norm(phase, True)
        estate_labels.setdefault(estate_key, name)
        by_estate_norm.setdefault(estate_key, {}).setdefault(building, set()).add(unit)
        by_estate_phase.setdefault((estate_key, phase_key), {}).setdefault(building, set()).add(unit)
        phases_by_estate.setdefault(estate_key, {}).setdefault(phase_key, set()).add(building)
        if phase_key:
            phase_labels.setdefault(estate_key, {})[phase_key] = phase
    catalog = {'by_estate': {name: by_estate_norm[key] for key, name in estate_labels.items()},
        'by_estate_norm': by_estate_norm, 'by_estate_phase': by_estate_phase,
        'phases_by_estate': phases_by_estate, 'phase_labels': phase_labels, 'by_identity': by_identity}
    identity_estates, identity_groups = [], {}
    for row_id, row in records.items():
        if not row.get('active', True):
            continue
        fields = row['fields']
        estate = {'楼盘': _name(fields), '期名': _text(fields.get('期名')), '行政区': _text(fields.get('行政区')),
            '商圈': _text(fields.get('商圈')), 'stable_id': row_id}
        identity_estates.append(estate)
        identity_groups.setdefault((estate['楼盘'], estate['行政区'], estate['商圈']), []).append(estate)
    catalog['identity_estates'] = identity_estates
    catalog['identity_groups'] = identity_groups
    rows_by_id = {key: list(value.values()) for key, value in rows_by_id.items()}
    building_count = sum(len({row['building'] for row in rows if row['building']}) for rows in rows_by_id.values())
    unit_count = sum(len({(row['building'], row['unit']) for row in rows if row['unit'] != ''}) for rows in rows_by_id.values())
    return {'records': records, 'rows': rows_by_id,
        'unassociated': list(unassociated.values()), 'unit_catalog': catalog,
        'counts': {'estates': sum(row.get('active', True) for row in records.values()), 'buildings': building_count,
            'units': unit_count, 'rawUnits': len(data['units']), 'associatedRawUnits': raw_associated,
            'unassociated': len(data['units']) - raw_associated,
            'uniqueRawUnits': sum(len(value) for value in rows_by_id.values()) + len(unassociated)}}


class _SourceView(dict):
    __slots__ = ('__weakref__',)


def _same_unit_source(files):
    digest = files.get('unit', {}).get('sha256')
    with _SOURCE_LOCK:
        return next((view for (database_key, source_id), view in list(_LIVE_SOURCES.items())
            if database_key == _key() and digest and view['files'].get('unit', {}).get('sha256') == digest), None)


def _unpack_import(batch):
    reusable = _same_unit_source(batch.files)
    return _unpack(batch.data, {'units': reusable['data']['units']} if reusable else None)


@lru_cache(maxsize=2)
def _source_view(database_key, source_id):
    # Serialize cold builds so simultaneous requests do not materialize duplicate 391k-row caches.
    with _SOURCE_LOCK:
        existing = _LIVE_SOURCES.get((database_key, source_id))
        if existing is not None:
            return existing
        with get_session_factory()() as session:
            source = session.get(DictionarySource, source_id)
            if source is None:
                raise DictionaryError('来源版本不存在', 404)
            reusable = _same_unit_source(source.files)
            data = _unpack(source.data, {'units': reusable['data']['units']} if reusable else None)
            identity_layout = frozenset((row['id'], _identity(row['fields']), row.get('active', True)) for row in data['estates'])
            if reusable and identity_layout == reusable['identity_layout']:
                derived = {key: reusable[key] for key in ['rows', 'unassociated', 'unit_catalog', 'counts']}
                derived['records'] = {row['id']: row for row in data['estates']}
            else:
                derived = _derive(data)
            view = _SourceView(data=data, files=source.files, identity_layout=identity_layout, **derived)
            _LIVE_SOURCES[(database_key, source_id)] = view
            return view


def _effective(fields, overlay):
    source = overlay.get('sourceOverride')
    return aliases(aliases(fields.get('别名')) if source is None else aliases(source)) + [
        item for item in overlay.get('extraAliases', []) if item not in aliases(fields.get('别名') if source is None else source)]


@lru_cache(maxsize=12)
def _snapshot(database_key, version_id):
    with get_session_factory()() as session:
        version = session.get(DictionaryVersion, version_id)
        if version is None:
            raise DictionaryError('字典版本不存在', 404)
        source = _source_view(database_key, version.source_id)
        estates = []
        for raw in source['data']['estates']:
            if not raw.get('active', True):
                continue
            fields, stable_id = raw['fields'], raw['id']
            overlay = version.overlays.get(stable_id, {})
            effective = _effective(fields, overlay)
            estates.append({**fields, '楼盘': _name(fields), '别名': '、'.join(effective),
                '行政区': _text(fields.get('行政区')), '商圈': _text(fields.get('商圈')), '期名': _text(fields.get('期名')),
                'id': raw['candidateId'], 'stable_id': stable_id, 'candidate_id': raw['candidateId'],
                'aliases': effective, 'source_alias': _text(fields.get('别名')),
                'extra_aliases': list(overlay.get('extraAliases', [])), 'source_override': overlay.get('sourceOverride')})
        return {'version': version_id, 'sourceVersion': version.source_id, 'aliasRevision': version_id,
            'estates': estates, 'unit_catalog': source['unit_catalog']}


def dictionary_snapshot(version=None):
    ensure_initialized()
    version = current_version() if version is None else int(version)
    return _snapshot(_key(), version)


def _record_view(raw, source, overlay, master=None, warnings=None):
    fields, row_id = raw['fields'], raw['id']
    rows = source['rows'].get(row_id, [])
    return {'id': row_id, 'candidateId': raw['candidateId'], 'revision': master.revision if master else overlay.get('revision', 1),
        'name': _name(fields), 'phase': _text(fields.get('期名')), 'district': _text(fields.get('行政区')),
        'businessArea': _text(fields.get('商圈')), 'sourceAlias': _text(fields.get('别名')),
        'extraAliases': list(overlay.get('extraAliases', [])), 'sourceOverride': overlay.get('sourceOverride'),
        'effectiveAliases': _effective(fields, overlay), 'sourceFields': fields, 'active': raw.get('active', True),
        'rows': rows, 'warnings': warnings or [], 'buildingCount': len({row['building'] for row in rows if row['building']}),
        'unitCount': len({(row['building'], row['unit']) for row in rows if row['unit'] != ''}), 'rawUnitCount': sum(row['rawCount'] for row in rows)}


def list_dictionary(q='', district='', business_area='', phase='', page=1, page_size=20, include_inactive=False):
    ensure_initialized()
    with get_session_factory()() as session:
        head = session.get(DictionaryHead, 1)
        version = session.get(DictionaryVersion, head.version_id)
        source = _source_view(_key(), version.source_id)
        groups = {}
        q_norm = _norm(q)
        for raw in source['data']['estates']:
            if not raw.get('active', True) and not include_inactive:
                continue
            fields = raw['fields']
            if district and _text(fields.get('行政区')) != district:
                continue
            if business_area and _text(fields.get('商圈')) != business_area:
                continue
            if phase and _text(fields.get('期名')) != phase:
                continue
            overlay = version.overlays.get(raw['id'], {})
            search_values = [_name(fields), _name(fields) + _text(fields.get('期名'))] + _effective(fields, overlay)
            if q_norm and not any(q_norm in _norm(value) for value in search_values):
                continue
            group_key = json.dumps([_name(fields), _text(fields.get('行政区'))], ensure_ascii=False)
            groups.setdefault(group_key, {'key': group_key, 'name': _name(fields),
                'district': _text(fields.get('行政区')), 'raws': []})['raws'].append(raw)
        all_groups = list(groups.values())
        exact = bool(q and any(_norm(group['name']) == q_norm for group in all_groups))
        # Exact named communities show every matching district/phase in one result.
        selected = all_groups if exact else all_groups[(page - 1) * page_size: page * page_size]
        selected_ids = [raw['id'] for group in selected for raw in group['raws']]
        masters = {row.id: row for row in session.scalars(select(DictionaryEstate).where(DictionaryEstate.id.in_(selected_ids)))}
        warnings = _record_warnings(source['data'], version.overlays)
        items = [{'key': group['key'], 'name': group['name'], 'district': group['district'],
            'records': [_record_view(raw, source, version.overlays.get(raw['id'], {}), masters.get(raw['id']), warnings.get(raw['id'])) for raw in group['raws']]} for group in selected]
        active_fields = [raw['fields'] for raw in source['data']['estates'] if raw.get('active', True)]
        unassociated = [row for row in source['unassociated'] if (not q_norm or q_norm in _norm(_name(row['sourceFields']))) and
            (not district or _text(row['sourceFields'].get('行政区')) == district) and
            (not business_area or _text(row['sourceFields'].get('商圈')) == business_area) and
            (not phase or _text(row['sourceFields'].get('期名')) == phase)]
        return {'items': items, 'total': len(all_groups), 'page': page, 'pageSize': page_size,
            'dictionaryVersion': version.id, 'exactQuery': exact, 'counts': source['counts'],
            'filteredCounts': {'estates': sum(len(group['raws']) for group in all_groups),
                'buildings': sum(item['buildingCount'] for group in items for item in group['records']),
                'units': sum(item['unitCount'] for group in items for item in group['records'])},
            'filters': {'districts': sorted({_text(fields.get('行政区')) for fields in active_fields if fields.get('行政区')}),
                'businessAreas': sorted({_text(fields.get('商圈')) for fields in active_fields if fields.get('商圈')}),
                'phases': sorted({_text(fields.get('期名')) for fields in active_fields if fields.get('期名')})},
            'unassociated': unassociated}


def get_record(estate_id):
    ensure_initialized()
    with get_session_factory()() as session:
        version = session.get(DictionaryVersion, session.get(DictionaryHead, 1).version_id)
        source = _source_view(_key(), version.source_id)
        raw = source['records'].get(estate_id)
        master = session.get(DictionaryEstate, estate_id)
        if raw is None or master is None:
            raise DictionaryError('楼盘资料不存在', 404)
        result = _record_view(raw, source, version.overlays.get(estate_id, {}), master,
            _record_warnings(source['data'], version.overlays).get(estate_id))
        history = session.scalars(select(DictionaryAudit).where(DictionaryAudit.estate_id == estate_id).order_by(DictionaryAudit.created_at.desc()).limit(100))
        result['history'] = [{'id': event.id, 'action': event.action, 'actor': event.actor_name, 'actorId': event.actor_id,
            'createdAt': _time(event.created_at), 'version': event.version_id, 'before': event.before, 'after': event.after} for event in history]
        result['dictionaryVersion'] = version.id
        return result


def _ambiguities(data, overlays):
    names = {}
    for row in data['estates']:
        if not row.get('active', True):
            continue
        values = [_name(row['fields'])] + _effective(row['fields'], overlays.get(row['id'], {}))
        for value in values:
            names.setdefault(_norm(value), {'alias': value, 'ids': set()})['ids'].add(row['id'])
    return {key: value for key, value in names.items() if len(value['ids']) > 1}


def _record_warnings(data, overlays):
    records = {row['id']: row for row in data['estates'] if row.get('active', True)}
    warnings = {}
    def related(ids):
        return [{'id': row_id, 'name': _name(records[row_id]['fields']),
            'district': _text(records[row_id]['fields'].get('行政区')), 'businessArea': _text(records[row_id]['fields'].get('商圈')),
            'phase': _text(records[row_id]['fields'].get('期名'))} for row_id in sorted(ids)]
    for item in _ambiguities(data, overlays).values():
        warning = {'type': 'ambiguity', 'alias': item['alias'], 'message': f'名称「{item["alias"]}」存在多个楼盘候选', 'related': related(item['ids'])}
        for row_id in item['ids']:
            warnings.setdefault(row_id, []).append(warning)
    candidate_groups = {}
    for row in records.values():
        candidate_groups.setdefault(row['candidateId'], set()).add(row['id'])
    for ids in candidate_groups.values():
        if len(ids) < 2:
            continue
        warning = {'type': 'candidate_normalization', 'message': '历史候选编号归一化重名；字典记录仍按各自稳定 ID 分开维护', 'related': related(ids)}
        for row_id in ids:
            warnings.setdefault(row_id, []).append(warning)
    return warnings


def _new_ambiguities(data, before, after):
    old = _ambiguities(data, before)
    new = _ambiguities(data, after)
    return [(key, value) for key, value in new.items() if key not in old or value['ids'] != old[key]['ids']]


def save_aliases(estate_id, revision, extra_aliases, source_override, user, acknowledged_conflicts=None, _attempt=0):
    ensure_initialized()
    extras = aliases(extra_aliases)
    if len(extras) > 100 or any(len(item) > 200 or re.search(r'[\x00-\x1f\x7f]', item) for item in extras):
        raise DictionaryError('补充别名最多 100 条，每条不超过 200 字且不能含控制字符')
    if source_override is not None:
        source_override = '、'.join(aliases(source_override))
        if len(source_override) > 1000 or re.search(r'[\x00-\x1f\x7f]', source_override):
            raise DictionaryError('来源修正内容过长或包含控制字符')
    Session = get_session_factory()
    try:
        with Session.begin() as session:
            head = session.get(DictionaryHead, 1)
            _claim_head(session, head.version_id)
            version = session.get(DictionaryVersion, head.version_id)
            source = _source_view(_key(), version.source_id)
            master = session.get(DictionaryEstate, estate_id)
            raw = source['records'].get(estate_id)
            if master is None or raw is None:
                raise DictionaryError('楼盘资料不存在', 404)
            if master.revision != revision:
                raise DictionaryError('其他用户已经修改此楼盘，请核对最新别名', 409, latest=_record_view(raw, source, version.overlays.get(estate_id, {}), master))
            before = copy.deepcopy(version.overlays.get(estate_id, {}))
            overlay = {'extraAliases': extras, 'sourceOverride': source_override, 'revision': revision + 1,
                'updatedAt': time.time(), 'updatedBy': _actor(user)[1]}
            after = {**version.overlays, estate_id: overlay}
            conflicts = []
            for key, value in _new_ambiguities(source['data'], version.overlays, after):
                conflict_id = hashlib.sha256((key + '\x1f' + '\x1f'.join(sorted(value['ids']))).encode()).hexdigest()[:20]
                conflicts.append({'id': conflict_id, 'type': 'ambiguity', 'alias': value['alias'], 'message': f'别名「{value["alias"]}」对应多个楼盘',
                    'related': [_record_view(source['records'][row_id], source, after.get(row_id, {})) for row_id in sorted(value['ids'])]})
            unacknowledged = [item for item in conflicts if item['id'] not in (acknowledged_conflicts or [])]
            if unacknowledged:
                raise DictionaryError('新增别名存在共享名称，请核对关联楼盘后确认', 409, conflicts=conflicts)
            actor_id, _ = _actor(user)
            stored = {row.value: row for row in session.scalars(select(DictionaryAlias).where(DictionaryAlias.estate_id == estate_id))}
            for value, row in stored.items():
                if row.active != (value in extras):
                    row.active = value in extras
                    row.updated_by = actor_id
                    row.updated_at = time.time()
            for value in extras:
                if value not in stored:
                    session.add(DictionaryAlias(id=uuid.uuid4().hex, estate_id=estate_id, value=value, active=True,
                        created_at=time.time(), updated_at=time.time(), updated_by=actor_id))
            master.revision += 1
            master.source_override = source_override
            master.override_base = _text(raw['fields'].get('别名'))
            master.updated_at, master.updated_by = time.time(), actor_id
            published = _new_version(session, version.source_id, after, 'aliases', user)
            head.version_id = published.id
            _audit(session, estate_id, published.id, 'aliases', user, before, overlay)
    except DictionaryError as exc:
        if exc.status == 409 and not exc.detail.get('latest') and not exc.detail.get('conflicts'):
            latest = get_record(estate_id)
            if 'latestVersion' in exc.detail and latest['revision'] == revision and _attempt < 3:
                # Another estate changed the shared head: rebuild from that version, without
                # rejecting a valid per-estate revision or overwriting the other user's layer.
                return save_aliases(estate_id, revision, extra_aliases, source_override, user,
                    acknowledged_conflicts, _attempt=_attempt + 1)
            raise DictionaryError(str(exc), 409, latest=latest) from None
        raise
    except OperationalError as exc:
        if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
            raise DictionaryError('字典正在被其他用户修改，请重新读取后保存', 409) from None
        raise
    return get_record(estate_id)


def _conflict(kind, key, message, **details):
    return {'id': hashlib.sha256((kind + '\x1f' + str(key)).encode()).hexdigest()[:24],
        'type': kind, 'message': message, **details}


def _plan_import(current_data, overlays, incoming_data, resolutions=None):
    """Calculate a complete proposal without mutating source or permanent user rows."""
    resolutions = resolutions or {}
    current_by_id = {row['id']: row for row in current_data['estates']}
    current_identities, incoming_identities = {}, {}
    for row in current_data['estates']:
        current_identities.setdefault(_identity(row['fields']), []).append(row)
    for row in incoming_data['estates']:
        incoming_identities.setdefault(_identity(row['fields']), []).append(row)
    conflicts, changes, proposed, assigned = [], [], [], set()
    next_overlays = copy.deepcopy(overlays)
    summary = {'added': 0, 'modified': 0, 'deactivated': 0, 'unchanged': 0,
        'sourceCleared': 0, 'extraAliasesRetained': sum(len(value.get('extraAliases', [])) for value in overlays.values())}

    def add(conflict, allowed):
        resolution = resolutions.get(conflict['id'], {})
        action = resolution.get('action')
        conflict['resolved'] = action in allowed
        if action and action not in allowed:
            raise DictionaryError(f'冲突处理方式无效：{conflict["message"]}')
        if action:
            conflict['resolution'] = resolution
        conflicts.append(conflict)
        return resolution

    for original in incoming_data['estates']:
        row = copy.deepcopy(original)
        identity = _identity(row['fields'])
        candidates = current_identities.get(identity, [])
        # Restore previews carry trusted saved stable IDs; ordinary XLSX does not.
        if row.get('id') in current_by_id and incoming_data.get('restore'):
            old = current_by_id[row['id']]
        elif len(candidates) == 1 and len(incoming_identities[identity]) == 1:
            old = candidates[0]
        else:
            kind = 'duplicate_identity' if len(candidates) > 1 or len(incoming_identities[identity]) > 1 else 'identity'
            conflict = _conflict(kind, row['_proposedId'], '来源没有稳定 ID，请确认此行是新增楼盘还是已有楼盘资料变化',
                incomingKey=row['_proposedId'], incomingFields=row['fields'], sourceRow=row['row'],
                related=[{'id': item['id'], 'name': _name(item['fields']), 'district': _text(item['fields'].get('行政区')),
                    'businessArea': _text(item['fields'].get('商圈')), 'phase': _text(item['fields'].get('期名'))} for item in candidates])
            resolution = add(conflict, {'map', 'new'})
            if resolution.get('action') == 'map':
                old = current_by_id.get(resolution.get('estateId'))
                if old is None:
                    raise DictionaryError('身份对应的旧楼盘不存在')
            else:
                old = None
        row_id = old['id'] if old else row['_proposedId']
        if row_id in assigned:
            raise DictionaryError('两条来源记录不能同时对应同一个稳定楼盘 ID，请重新核对身份')
        assigned.add(row_id)
        row.update(id=row_id, candidateId=old['candidateId'] if old else _candidate_id(row['fields']), active=row.get('active', True))
        row.pop('_proposedId', None)
        proposed.append(row)
        before_source = _text(old['fields'].get('别名')) if old else ''
        incoming_source = _text(row['fields'].get('别名'))
        if before_source and not incoming_source:
            summary['sourceCleared'] += 1
        overlay = copy.deepcopy(next_overlays.get(row_id, {}))
        override = overlay.get('sourceOverride')
        if override is not None and old:
            baseline, user_value, incoming = _alias_set(before_source), _alias_set(override), _alias_set(incoming_source)
            if user_value == baseline or user_value == incoming:
                # A correction that upstream has adopted no longer needs a current override.
                overlay['sourceOverride'] = None
            elif incoming != baseline:
                conflict = _conflict('source_override', row_id, '上游别名更新与用户来源修正存在差异',
                    estateId=row_id, name=_name(row['fields']), base=before_source, user=override,
                    incoming=incoming_source, extraAliases=overlay.get('extraAliases', []),
                    updatedBy=overlay.get('updatedBy', ''), updatedAt=overlay.get('updatedAt'))
                resolution = add(conflict, {'keep_user', 'use_source', 'manual'})
                if resolution.get('action') == 'use_source':
                    overlay['sourceOverride'] = None
                elif resolution.get('action') == 'manual':
                    value = resolution.get('value')
                    if not isinstance(value, str) or len(value) > 1000 or re.search(r'[\x00-\x1f\x7f]', value):
                        raise DictionaryError('手工来源修正必须提供不超过 1000 字的有效文本，可明确填写空值')
                    overlay['sourceOverride'] = '、'.join(aliases(value))
        if overlay:
            next_overlays[row_id] = overlay
        if old and old.get('active', True) and not row['active'] and (overlay.get('extraAliases') or overlay.get('sourceOverride') is not None):
            add(_conflict('deactivation', row_id, '恢复来源版本将停用含用户维护内容的楼盘，用户别名仍保留',
                estateId=row_id, name=_name(old['fields']), extraAliases=overlay.get('extraAliases', []),
                sourceOverride=overlay.get('sourceOverride')), {'confirm'})
        if not old:
            change = 'added'
        elif old['fields'] != row['fields'] or old.get('active', True) != row['active'] or overlay != overlays.get(row_id, {}):
            change = 'modified'
        else:
            change = 'unchanged'
        summary[change] += 1
        if change != 'unchanged':
            changes.append({'type': change, 'estateId': row_id, 'before': old['fields'] if old else None, 'after': row['fields']})
    for row_id, old in current_by_id.items():
        if row_id in assigned:
            continue
        row = copy.deepcopy(old)
        row['active'] = False
        proposed.append(row)
        if not old.get('active', True):
            continue
        summary['deactivated'] += 1
        changes.append({'type': 'deactivated', 'estateId': row_id, 'before': old['fields'], 'after': None})
        overlay = overlays.get(row_id, {})
        if overlay.get('extraAliases') or overlay.get('sourceOverride') is not None:
            add(_conflict('deactivation', row_id, '拟停用楼盘存在用户别名或来源修正，用户内容将保留在原稳定 ID',
                estateId=row_id, name=_name(old['fields']), extraAliases=overlay.get('extraAliases', []),
                sourceOverride=overlay.get('sourceOverride')), {'confirm'})
    data = {'estates': proposed, 'units': incoming_data['units']}
    old_ambiguities = _ambiguities(current_data, overlays)
    for key, value in _ambiguities(data, next_overlays).items():
        if key in old_ambiguities and value['ids'] == old_ambiguities[key]['ids']:
            continue
        related = [{'id': item['id'], 'name': _name(item['fields']), 'district': _text(item['fields'].get('行政区')),
            'phase': _text(item['fields'].get('期名'))} for item in proposed if item['id'] in value['ids']]
        add(_conflict('ambiguity', key + '\x1f' + '\x1f'.join(sorted(value['ids'])),
            f'名称「{value["alias"]}」新增或改变了共享楼盘归属，匹配将保留多个候选', alias=value['alias'], related=related), {'confirm'})
    # Check exact source identity relations without fuzzy or normalized-name association.
    def orphan_groups(source_data):
        counts, identities = {}, {}
        for item in source_data['estates']:
            if item.get('active', True):
                identity = _identity(item['fields'])
                identities[identity] = identities.get(identity, 0) + 1
        for item in source_data['units']:
            identity = _identity(item['fields'])
            if identities.get(identity, 0) != 1:
                group = counts.setdefault(identity, {'fields': item['fields'], 'count': 0})
                group['count'] += 1
        return counts
    previous_orphans = orphan_groups(current_data)
    for identity, group in orphan_groups(data).items():
        if identity in previous_orphans and previous_orphans[identity]['count'] == group['count']:
            continue
        add(_conflict('unit_relation', identity, '栋座单元资料无法唯一对应楼盘，请确认保留为待核对资料或修正来源文件',
            incomingFields=group['fields'], rawCount=group['count']), {'confirm'})
    summary['conflicts'] = sum(not item['resolved'] for item in conflicts)
    summary['sourceConflicts'] = sum(item['type'] == 'source_override' for item in conflicts)
    summary['identityConflicts'] = sum(item['type'] in {'identity', 'duplicate_identity'} for item in conflicts)
    summary['unassociatedGroups'] = len(orphan_groups(data))
    return {'data': data, 'overlays': next_overlays, 'summary': summary, 'conflicts': conflicts, 'changes': changes}


def _preview_response(batch):
    return {'id': batch.id, 'baseVersion': batch.base_version, 'state': 'published' if batch.published_version else 'preview',
        'publishedVersion': batch.published_version, 'restoredFrom': batch.restored_from, **batch.preview}


def create_preview(user, estate_file=None, unit_file=None, use_current_estate=False, use_current_unit=False):
    ensure_initialized()
    if estate_file is None and not use_current_estate:
        raise DictionaryError('未上传楼盘文件时，请明确选择沿用当前楼盘来源')
    if unit_file is None and not use_current_unit:
        raise DictionaryError('未上传单元文件时，请明确选择沿用当前单元来源')
    if estate_file is None and unit_file is None:
        raise DictionaryError('请至少上传一份新版来源文件')
    batch_id = uuid.uuid4().hex
    with get_session_factory()() as session:
        version = session.get(DictionaryVersion, session.get(DictionaryHead, 1).version_id)
        source = _source_view(_key(), version.source_id)
        incoming_estates = _read_xlsx(Path(estate_file), 'estate') if estate_file else [
            {'fields': row['fields'], 'row': row['row']} for row in source['data']['estates'] if row.get('active', True)]
        incoming_units = _read_xlsx(Path(unit_file), 'unit') if unit_file else source['data']['units']
        for row in incoming_estates:
            row['_proposedId'] = uuid.uuid5(uuid.NAMESPACE_URL, f'dictionary:{batch_id}:{row["row"]}').hex
        incoming = {'estates': incoming_estates, 'units': incoming_units}
        files = {kind: _file_archive(Path(path), kind, batch_id) if path else source['files'][kind]
            for kind, path in [('estate', estate_file), ('unit', unit_file)]}
        plan = _plan_import(source['data'], version.overlays, incoming)
        batch = DictionaryImport(id=batch_id, base_version=version.id, data=_pack(incoming), files=files,
            preview={key: plan[key] for key in ['summary', 'conflicts', 'changes']}, actor_id=_actor(user)[0], created_at=time.time())
        session.add(batch)
        session.commit()
        return _preview_response(batch)


def create_restore_preview(version_id, user):
    ensure_initialized()
    with get_session_factory()() as session:
        target = session.get(DictionaryVersion, int(version_id))
        if target is None:
            raise DictionaryError('待恢复版本不存在', 404)
        current = session.get(DictionaryVersion, session.get(DictionaryHead, 1).version_id)
        target_source = _source_view(_key(), target.source_id)
        current_source = _source_view(_key(), current.source_id)
        incoming = {'estates': copy.deepcopy(target_source['data']['estates']), 'units': target_source['data']['units'], 'restore': True}
        for row in incoming['estates']:
            row['_proposedId'] = row['id']
        # Only source is restored: take current overlays, never the target's old user layer.
        plan = _plan_import(current_source['data'], current.overlays, incoming)
        batch = DictionaryImport(id=uuid.uuid4().hex, base_version=current.id, data=_pack(incoming), files=target_source['files'],
            preview={key: plan[key] for key in ['summary', 'conflicts', 'changes']}, actor_id=_actor(user)[0],
            restored_from=target.id, created_at=time.time())
        session.add(batch)
        session.commit()
        return _preview_response(batch)


def get_preview(batch_id):
    with get_session_factory()() as session:
        batch = session.get(DictionaryImport, batch_id)
        if batch is None:
            raise DictionaryError('导入批次不存在', 404)
        return _preview_response(batch)


def refresh_preview(batch_id):
    with get_session_factory().begin() as session:
        batch = session.get(DictionaryImport, batch_id)
        if batch is None:
            raise DictionaryError('导入批次不存在', 404)
        if batch.published_version:
            return _preview_response(batch)
        version = session.get(DictionaryVersion, session.get(DictionaryHead, 1).version_id)
        source = _source_view(_key(), version.source_id)
        plan = _plan_import(source['data'], version.overlays, _unpack_import(batch))
        batch.base_version = version.id
        batch.preview = {key: plan[key] for key in ['summary', 'conflicts', 'changes']}
        return _preview_response(batch)


def publish_preview(batch_id, base_version, resolutions, user):
    ensure_initialized()
    with get_session_factory()() as session:
        batch = session.get(DictionaryImport, batch_id)
        if batch is None:
            raise DictionaryError('导入批次不存在', 404)
        if batch.published_version:
            return _preview_response(batch)
        stale = batch.base_version != base_version or current_version() != base_version
    if stale:
        preview = refresh_preview(batch_id)
        if preview['state'] == 'published':
            return preview
        raise DictionaryError('预览后字典已发生变化，已重新生成预览，请重新核对冲突', 409, preview=preview)
    Session = get_session_factory()
    try:
        with Session.begin() as session:
            # Claim head before the idempotency recheck; concurrent publishing is serialized.
            _claim_head(session, base_version)
            batch = session.get(DictionaryImport, batch_id)
            if batch.published_version:
                return _preview_response(batch)
            head = session.get(DictionaryHead, 1)
            current = session.get(DictionaryVersion, base_version)
            source = _source_view(_key(), current.source_id)
            plan = _plan_import(source['data'], current.overlays, _unpack_import(batch), resolutions)
            if plan['summary']['conflicts']:
                preview = {**_preview_response(batch), **{key: plan[key] for key in ['summary', 'conflicts', 'changes']}}
                raise DictionaryError('所有冲突和身份核对完成后才能发布整批版本', 409, preview=preview)
            counts = _source_counts(plan['data'])
            source_id = uuid.uuid4().hex
            new_source = DictionarySource(id=source_id, data=_pack(plan['data']), files=batch.files, counts=counts, created_at=time.time())
            session.add(new_source)
            session.flush()
            masters = {row.id: row for row in session.scalars(select(DictionaryEstate))}
            changed_ids = {item['estateId'] for item in plan['changes']}
            actor_id, _ = _actor(user)
            for row in plan['data']['estates']:
                row_id = row['id']
                master = masters.get(row_id)
                if master is None:
                    master = DictionaryEstate(id=row_id, candidate_id=row['candidateId'], revision=1, active=row.get('active', True),
                        source_override=None, override_base=_text(row['fields'].get('别名')), updated_at=time.time(), updated_by=actor_id)
                    session.add(master)
                elif row_id in changed_ids:
                    master.revision += 1
                    master.updated_at, master.updated_by = time.time(), actor_id
                master.active = row.get('active', True)
                overlay = copy.deepcopy(plan['overlays'].get(row_id, {}))
                master.source_override = overlay.get('sourceOverride')
                master.override_base = _text(row['fields'].get('别名'))
                if overlay or row_id in changed_ids:
                    overlay['revision'] = master.revision
                    plan['overlays'][row_id] = overlay
            published = _new_version(session, source_id, plan['overlays'], 'restore' if batch.restored_from else 'import', user, batch.restored_from)
            head.version_id = published.id
            batch.published_version = published.id
            batch.preview = {key: plan[key] for key in ['summary', 'conflicts', 'changes']}
            for item in plan['changes']:
                before_overlay = current.overlays.get(item['estateId'], {})
                after_overlay = plan['overlays'].get(item['estateId'], {})
                _audit(session, item['estateId'], published.id, 'restore' if batch.restored_from else 'import', user,
                    {'sourceFields': item['before'], **before_overlay}, {'sourceFields': item['after'], **after_overlay})
            _audit(session, None, published.id, 'restore' if batch.restored_from else 'import', user,
                {'version': base_version}, {'version': published.id, 'batchId': batch.id,
                    'restoredFrom': batch.restored_from, 'summary': plan['summary'], 'resolutions': resolutions})
            # Deliberately never update/delete DictionaryAlias rows on this path.
            return _preview_response(batch)
    except DictionaryError as exc:
        if exc.status == 409:
            with Session() as session:
                latest = session.get(DictionaryImport, batch_id)
                if latest and latest.published_version:
                    return _preview_response(latest)
            if 'latestVersion' in exc.detail and not exc.detail.get('preview'):
                raise DictionaryError('发布校验期间字典发生变化，已重新生成预览，请重新核对冲突',
                    409, preview=refresh_preview(batch_id)) from None
        raise
    except OperationalError as exc:
        if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
            raise DictionaryError('字典正在变化，请重新预览后发布', 409) from None
        raise


def list_versions():
    ensure_initialized()
    with get_session_factory()() as session:
        head = session.get(DictionaryHead, 1)
        versions = session.scalars(select(DictionaryVersion).order_by(DictionaryVersion.id.desc()).limit(100))
        sources = {}
        items = []
        for version in versions:
            source = sources.setdefault(version.source_id, session.get(DictionarySource, version.source_id))
            files = {kind: {key: value for key, value in info.items() if key in {'name', 'sha256', 'size'}} for kind, info in source.files.items()}
            items.append({'id': version.id, 'sourceVersion': version.source_id, 'createdAt': _time(version.created_at),
                'action': version.action, 'actor': version.actor_name, 'restoredFrom': version.restored_from,
                'current': version.id == head.version_id, 'counts': source.counts, 'files': files})
        return {'items': items, 'dictionaryVersion': head.version_id}


def version_file(version_id, kind):
    if kind not in {'estate', 'unit'}:
        raise DictionaryError('文件类型无效', 404)
    ensure_initialized()
    with get_session_factory()() as session:
        version = session.get(DictionaryVersion, int(version_id))
        if version is None:
            raise DictionaryError('字典版本不存在', 404)
        source = session.get(DictionarySource, version.source_id)
        info = source.files.get(kind)
        if not info:
            raise DictionaryError('原始来源文件不存在', 404)
        storage = get_storage()
        if storage and info.get('objectKey'):
            return info['name'], storage.iter_object(info['objectKey'])
        path = Path(info['localPath'])
        if not path.is_file():
            raise DictionaryError('来源文件暂时不可用', 503)
        def chunks():
            with path.open('rb') as stream:
                while chunk := stream.read(1024 * 1024):
                    yield chunk
        return info['name'], chunks()


def undo_alias_change(estate_id, event_id, revision, user, acknowledged_conflicts=None):
    with get_session_factory()() as session:
        event = session.get(DictionaryAudit, event_id)
        if event is None or event.estate_id != estate_id or event.action != 'aliases':
            raise DictionaryError('可撤销的别名修改记录不存在', 404)
        before, after = copy.deepcopy(event.before), copy.deepcopy(event.after)
    latest = get_record(estate_id)
    if latest['revision'] != revision:
        raise DictionaryError('其他用户已经修改此楼盘，请核对最新别名', 409, latest=latest)
    # Invert this event's changes, preserving supplementary aliases added by later events.
    added = set(after.get('extraAliases', [])) - set(before.get('extraAliases', []))
    removed = set(before.get('extraAliases', [])) - set(after.get('extraAliases', []))
    extras = [value for value in latest['extraAliases'] if value not in added]
    extras += [value for value in before.get('extraAliases', []) if value in removed and value not in extras]
    override = latest['sourceOverride']
    if before.get('sourceOverride') != after.get('sourceOverride'):
        if override != after.get('sourceOverride'):
            raise DictionaryError('来源修正已被后续操作改变，请手工核对，不能用旧修改覆盖当前修正', 409, latest=latest)
        override = before.get('sourceOverride')
    return save_aliases(estate_id, revision, extras, override, user, acknowledged_conflicts)
