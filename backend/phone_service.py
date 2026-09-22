"""Durable phone jobs. All claims and budget changes share one database row lock."""
import hashlib
import inspect
import os
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from .db import get_session_factory
from .phone_models import PhoneAccount, PhoneProviderAccount, PhoneTask, PhoneRow, PhoneNumber, PhoneOccurrence, PhoneAttempt, PhoneArtifact
from .phone_provider import (Outcome, STATUS_LABELS, PROVIDERS, PROVIDER_NAMES, PROVIDER_INTERFACES,
                             configured, production_ready, provider_client)
from . import phone_tables as tables
from .storage import get_storage


def uid():
    return uuid4().hex


def initialize():
    with get_session_factory()() as session:
        try:
            with session.begin():
                module = session.get(PhoneAccount, 1)
                if module is None:
                    module = PhoneAccount(id=1)
                    session.add(module)
                    session.flush()
                if session.get(PhoneProviderAccount, 'ALIYUN') is None:
                    session.add(PhoneProviderAccount(
                        provider='ALIYUN', enabled=True, configured=module.configured,
                        provider_state=module.provider_state, unit_cents=module.unit_cents,
                        limit_cents=module.limit_cents, used_cents=module.used_cents,
                        task_limit_cents=module.task_limit_cents, qps=module.qps, next_call=module.next_call,
                    ))
                if session.get(PhoneProviderAccount, 'MIAODAYUN') is None:
                    session.add(PhoneProviderAccount(
                        provider='MIAODAYUN', enabled=False, configured=False, provider_state='未配置',
                        safe_reason='正式参数、白名单、计费与限流待确认', unit_cents=0,
                        limit_cents=0, task_limit_cents=0, qps=1,
                    ))
        except IntegrityError:
            session.rollback()


def lock(session):
    session.execute(update(PhoneAccount).where(PhoneAccount.id == 1).values(touch=PhoneAccount.touch + 1))
    return session.get(PhoneAccount, 1, populate_existing=True)


def lock_provider(session, provider):
    if provider not in PROVIDERS:
        raise ValueError('未知号码检测服务商')
    session.execute(update(PhoneProviderAccount).where(PhoneProviderAccount.provider == provider).values(touch=PhoneProviderAccount.touch + 1))
    account = session.get(PhoneProviderAccount, provider, populate_existing=True)
    if account is None:
        raise RuntimeError('号码检测服务商配置缺失，请先执行数据库迁移')
    return account


def credentials_ready(provider):
    try:
        return configured(provider)
    except TypeError:  # Compatibility for injected test predicates from the v0.2.0 contract.
        return configured()


def provider_available(account):
    externally_ready = account.provider == 'ALIYUN' or production_ready(account.provider)
    healthy = account.provider_state not in {'暂不可用', '配置异常'}
    return account.enabled and account.configured and credentials_ready(account.provider) and externally_ready and healthy


def owned(session, task_id, user, include_expired=False):
    task = session.get(PhoneTask, task_id)
    if not task or (task.user_id != user.id and user.role != 'admin'):
        raise HTTPException(404, '号码检测任务不存在')
    if not include_expired and (task.expired or task.expires_at <= time.time()):
        raise HTTPException(410, '任务已过保存期，源文件及检测明细不再可用')
    return task


def event(task, action, actor):
    task.updated_at = time.time()
    task.events = (task.events + [{'time': task.updated_at, 'action': action, 'actor': actor}])[-100:]


def put_artifact(session, task, data, name, kind, snapshot=None):
    artifact = PhoneArtifact(id=uid(), task_id=task.id, name=name[:255], kind=kind,
                             snapshot=snapshot or {}, created_at=time.time())
    storage = get_storage()
    if storage:
        key = f'phone-detection/{task.id}/{artifact.id}{Path(name).suffix}'
        with TemporaryDirectory(prefix='clean-phone-') as directory:
            path = Path(directory) / ('file' + Path(name).suffix)
            path.write_bytes(data)
            storage.upload_file(path, key)
        artifact.object_key = key
    else:
        artifact.payload = data
    session.add(artifact)
    session.flush()
    return artifact


def artifact_bytes(artifact):
    if artifact.payload is not None:
        return artifact.payload
    storage = get_storage()
    if not storage:
        raise HTTPException(503, '文件存储未配置')
    return b''.join(storage.iter_object(artifact.object_key))


def create(data, name, client_key, user, report_id=None):
    if not client_key or len(client_key) > 80:
        raise ValueError('请求标识无效')
    name = Path(name).name[:255]
    digest = hashlib.sha256(data).hexdigest()
    sheets = tables.inspect(data, name)
    with get_session_factory()() as session, session.begin():
        account = lock(session)
        existing = session.scalar(select(PhoneTask).where(PhoneTask.user_id == user.id, PhoneTask.client_key == client_key))
        if existing:
            if existing.preview.get('digest') != digest:
                raise HTTPException(409, '同一请求标识不能上传不同文件')
            return existing.id
        now = time.time()
        task = PhoneTask(id=uid(), user_id=user.id, client_key=client_key, original_name=name, provider='ALIYUN',
                         source_report_id=report_id, created_at=now, updated_at=now,
                         expires_at=now + account.retention_days * 86400,
                         preview={'sheets': sheets, 'digest': digest})
        session.add(task)
        session.flush()
        task.source_id = put_artifact(session, task, data, name, 'source').id
        event(task, '创建任务', user.id)
        return task.id


def configure_task(task_id, user, sheet, header, start, end, columns, provider='ALIYUN'):
    if provider not in PROVIDERS:
        raise ValueError('未知号码检测服务商')
    with get_session_factory()() as session:
        task = owned(session, task_id, user)
        source = artifact_bytes(session.get(PhoneArtifact, task.source_id))
        name = task.original_name
    headers, rows, phones, local, end = tables.precheck(source, name, sheet, header, start, end, columns)
    with get_session_factory()() as session, session.begin():
        lock(session)
        account = lock_provider(session, provider)
        task = owned(session, task_id, user)
        if task.state not in {'draft', 'ready'}:
            raise HTTPException(409, '已启动的任务不能修改预检范围')
        session.execute(delete(PhoneOccurrence).where(PhoneOccurrence.task_id == task_id))
        session.execute(delete(PhoneRow).where(PhoneRow.task_id == task_id))
        session.execute(delete(PhoneNumber).where(PhoneNumber.task_id == task_id))
        mapping = {phone: uid() for phone in phones}
        if mapping:
            session.execute(PhoneNumber.__table__.insert(), [{'id': id_, 'task_id': task_id, 'phone': phone} for phone, id_ in mapping.items()])
        row_values, occurrence_values = [], []
        for row_index, cells, occurrences in rows:
            row_id = uid()
            row_values.append({'id': row_id, 'task_id': task_id, 'row_index': row_index, 'cells': cells})
            for col, ordinal, phone, status in occurrences:
                occurrence_values.append({'task_id': task_id, 'row_id': row_id, 'number_id': mapping.get(phone) if not status else None,
                                          'column_index': col, 'ordinal': ordinal, 'local_status': status, 'phone_masked': tables.masked(phone)})
        for values, table in ((row_values, PhoneRow), (occurrence_values, PhoneOccurrence)):
            for offset in range(0, len(values), 1000):
                session.execute(table.__table__.insert(), values[offset:offset + 1000])
        task.sheet, task.header_row, task.start_row, task.end_row = sheet, header, start, end
        task.columns, task.headers, task.state, task.provider = sorted(columns), headers, 'ready', provider
        task.unit_cents = account.unit_cents
        task.preview = {**task.preview, 'rows': len(rows), 'unique': len(phones), 'occurrences': len(occurrence_values),
                        'duplicates': len(occurrence_values) - sum(local.values()) - len(phones), 'local': local}
        event(task, '完成预检', user.id)


def counts(session, task_id):
    return dict(session.execute(select(PhoneNumber.status, func.count()).where(PhoneNumber.task_id == task_id).group_by(PhoneNumber.status)).all())


def task_view(session, task):
    stat = counts(session, task.id) if not task.expired else task.preview.get('finalCounts', {})
    billing = dict(session.execute(select(PhoneAttempt.state, func.count()).where(PhoneAttempt.task_id == task.id).group_by(PhoneAttempt.state)).all())
    attempts = sum(billing.values())
    attempted_numbers = session.scalar(select(func.count(func.distinct(PhoneAttempt.number_id))).where(PhoneAttempt.task_id == task.id)) or 0
    pending_rows = select(PhoneOccurrence.row_id).join(PhoneNumber, PhoneOccurrence.number_id == PhoneNumber.id).where(PhoneOccurrence.task_id == task.id, PhoneNumber.status.in_(['PENDING', 'RUNNING']))
    completed_rows = session.scalar(select(func.count()).select_from(PhoneRow).where(PhoneRow.task_id == task.id, PhoneRow.id.not_in(pending_rows))) or 0
    artifacts = session.scalars(select(PhoneArtifact).where(PhoneArtifact.task_id == task.id, PhoneArtifact.kind == 'result').order_by(PhoneArtifact.created_at.desc())).all() if not task.expired else []
    return {'completedRows': completed_rows, 'startedAt': task.started_at, 'completedAt': task.completed_at,
            'artifacts': [{'id': a.id, 'name': a.name, 'downloadUrl': f'/api/phone-detection/{task.id}/artifacts/{a.id}'} for a in artifacts], 'billing': {**billing, 'retries': attempts - attempted_numbers}, 'id': task.id, 'name': task.original_name, 'state': task.state, 'reason': task.reason,
            'provider': task.provider, 'providerName': PROVIDER_NAMES[task.provider],
            'sourceReportId': task.source_report_id, 'createdAt': task.created_at, 'expiresAt': task.expires_at,
            'expired': task.expired or task.expires_at <= time.time(), 'sheet': task.sheet,
            'headerRow': task.header_row, 'startRow': task.start_row, 'endRow': task.end_row,
            'columns': task.columns, 'headers': task.headers, 'preview': {k:v for k,v in task.preview.items() if k != 'digest'},
            'counts': stat, 'unitCents': task.unit_cents, 'budgetCents': task.budget_cents, 'usedCents': task.used_cents,
            'events': task.events, 'ownerId': task.user_id}


def detail(task_id, user):
    with get_session_factory()() as session:
        return task_view(session, owned(session, task_id, user, True))


def history(user, page, size, owner_id=None, provider=None):
    with get_session_factory()() as session:
        query = select(PhoneTask)
        if user.role != 'admin':
            query = query.where(PhoneTask.user_id == user.id)
        elif owner_id is not None:
            query = query.where(PhoneTask.user_id == owner_id)
        if provider:
            if provider not in PROVIDERS:
                raise ValueError('未知号码检测服务商')
            query = query.where(PhoneTask.provider == provider)
        total = session.scalar(select(func.count()).select_from(query.subquery()))
        tasks = session.scalars(query.order_by(PhoneTask.created_at.desc()).offset((page-1)*size).limit(size)).all()
        return {'items': [task_view(session, task) for task in tasks], 'total': total}


def settle(session, task):
    stat = counts(session, task.id)
    if stat.get('RUNNING'):
        return
    if task.state == 'pausing':
        task.state = 'paused'
    elif task.state == 'cancelling':
        task.state = 'cancelled'
    elif task.state in {'queued', 'running'} and not stat.get('PENDING'):
        task.state = ('partial' if any(stat.get(k) for k in ('NORMAL','NOT_EXIST','SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF','BUSY','SILENT','RISK','SUSPECTED_EMPTY','UNKNOWN')) else 'failed') if stat.get('FAILED') else 'completed'
    task.updated_at = time.time()
    if task.state in {'completed','partial','failed','cancelled'} and task.completed_at is None:
        task.completed_at = task.updated_at


def action(task_id, user, action_name, budget=0, expected_provider=None):
    with get_session_factory()() as session, session.begin():
        lock(session)
        task = owned(session, task_id, user)
        account = lock_provider(session, task.provider)
        if action_name in {'start', 'resume', 'retry'}:
            allowed = {'start': {'ready'}, 'resume': {'paused'}, 'retry': {'partial', 'failed'}}[action_name]
            if task.state not in allowed:
                if task.state in {'queued', 'running'}:
                    return
                raise HTTPException(409, '当前任务状态不能执行此操作')
            stat = counts(session, task_id)
            count = stat.get('PENDING', 0) + (stat.get('FAILED', 0) if action_name == 'retry' else 0)
            if count:
                if expected_provider is not None and expected_provider != task.provider:
                    raise HTTPException(409, '服务商信息已变化，请刷新后重新确认')
                if not provider_available(account):
                    raise HTTPException(409, f'{PROVIDER_NAMES[task.provider]}尚不可用，请管理员检查凭据、费用、白名单及验证状态')
                if action_name == 'start' and task.unit_cents != account.unit_cents:
                    raise HTTPException(409, '服务商单价已变化，请重新预检并确认费用')
                if budget < task.used_cents + count * task.unit_cents or budget > account.task_limit_cents:
                    raise ValueError('任务费用上限不足或超过管理员单任务上限')
                if account.used_cents + count * task.unit_cents > account.limit_cents:
                    raise HTTPException(409, '本模块账号剩余额度不足')
                task.budget_cents = budget
            if action_name == 'retry':
                session.execute(update(PhoneNumber).where(PhoneNumber.task_id == task_id, PhoneNumber.status == 'FAILED').values(status='PENDING', active_attempt='', available_at=0, throttle_retries=0))
            task.state, task.reason = 'queued', ''
            task.started_at = task.started_at or time.time()
            task.completed_at = None
        elif action_name == 'pause':
            if task.state in {'pausing', 'paused'}:
                return
            if task.state not in {'queued', 'running'}:
                raise HTTPException(409, '当前任务不能暂停')
            task.state = 'pausing'
        elif action_name == 'cancel':
            if task.state in {'cancelling', 'cancelled'}:
                return
            if task.state not in {'draft', 'ready', 'queued', 'running', 'paused', 'pausing'}:
                raise HTTPException(409, '当前任务不能取消')
            task.state = 'cancelling'
        else:
            raise ValueError('未知任务操作')
        session.flush()
        settle(session, task)
        event(task, action_name, user.id)


def provider_view(account):
    credentials = credentials_ready(account.provider)
    ready = production_ready(account.provider)
    if not credentials:
        state, reason = '未配置', '服务商凭据或正式 HTTPS 地址未配置'
    elif account.provider == 'MIAODAYUN' and not ready:
        state, reason = '待验证', '正式参数、IP 白名单、计费和限流完成核对后方可开放'
    elif not account.enabled:
        state, reason = '已停用', account.safe_reason or '管理员已停用'
    elif not account.configured:
        state, reason = '未配置', '费用、额度或限流尚未配置'
    else:
        state = '可用' if account.provider_state in {'已验证','可用'} or ready else account.provider_state
        reason = '' if state == '可用' else account.safe_reason
    return {'provider': account.provider, 'providerName': PROVIDER_NAMES[account.provider],
            'interfaceName': PROVIDER_INTERFACES[account.provider], 'enabled': account.enabled,
            'configured': account.configured, 'credentialsReady': credentials, 'available': provider_available(account),
            'providerState': state, 'safeReason': reason, 'unitCents': account.unit_cents,
            'limitCents': account.limit_cents, 'usedCents': account.used_cents,
            'taskLimitCents': account.task_limit_cents, 'qps': account.qps,
            'lastVerifiedAt': account.last_verified_at,
            'transmission': 'SHA256 摘要' if account.provider == 'ALIYUN' else '去重后的明文号码'}


def settings(user=None):
    with get_session_factory()() as session:
        module = session.get(PhoneAccount, 1)
        accounts = [session.get(PhoneProviderAccount, provider) for provider in PROVIDERS]
        return {'retentionDays': module.retention_days, 'providers': [provider_view(account) for account in accounts]}


def save_settings(values, user):
    with get_session_factory()() as session, session.begin():
        module = lock(session)
        module.retention_days = values['retentionDays']
        seen = set()
        for item in values['providers']:
            provider = item['provider']
            if provider in seen or provider not in PROVIDERS:
                raise ValueError('服务商配置重复或无效')
            seen.add(provider)
            account = lock_provider(session, provider)
            if item['limitCents'] < account.used_cents:
                raise ValueError(f'{PROVIDER_NAMES[provider]}累计额度不能低于已占用金额')
            for field, value in item.items():
                if field != 'provider':
                    setattr(account, {'enabled':'enabled', 'unitCents':'unit_cents', 'limitCents':'limit_cents',
                                     'taskLimitCents':'task_limit_cents', 'qps':'qps'}[field], value)
            account.configured = item['unitCents'] > 0 and item['taskLimitCents'] > 0 and item['qps'] > 0
            if account.enabled and account.provider_state in {'暂不可用', '配置异常'}:
                account.provider_state, account.safe_reason = '待验证', ''
            safe_values = {key: value for key, value in item.items() if key != 'provider'}
            account.events = (account.events + [{'time': time.time(), 'actor': user.id, 'action': '更新服务商费用额度', 'values': safe_values}])[-100:]


def row_results(session, task, page=None, size=50, status=''):
    query = select(PhoneRow).where(PhoneRow.task_id == task.id)
    if status:
        matching = select(PhoneOccurrence.row_id).outerjoin(PhoneNumber, PhoneOccurrence.number_id == PhoneNumber.id).where(
            PhoneOccurrence.task_id == task.id, func.coalesce(PhoneNumber.status, PhoneOccurrence.local_status) == status)
        query = query.where(PhoneRow.id.in_(matching))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    query = query.order_by(PhoneRow.row_index)
    if page:
        query = query.offset((page-1)*size).limit(size)
    rows = session.scalars(query).all()
    results = {row.id: {'row': row.row_index, 'cells': row.cells, 'numbers': []} for row in rows}
    if rows:
        query = select(PhoneOccurrence, PhoneNumber).outerjoin(PhoneNumber, PhoneOccurrence.number_id == PhoneNumber.id)
        query = query.where(PhoneOccurrence.row_id.in_(results)) if page else query.where(PhoneOccurrence.task_id == task.id)
        query = query.order_by(PhoneOccurrence.column_index, PhoneOccurrence.ordinal)
        for occurrence, number in session.execute(query):
            attempt = session.get(PhoneAttempt, number.active_attempt) if number and number.active_attempt else None
            results[occurrence.row_id]['numbers'].append({'column': occurrence.column_index, 'ordinal': occurrence.ordinal,
                'phone': occurrence.phone_masked, 'status': number.status if number else occurrence.local_status,
                'reason': number.reason if number else '', 'detectedAt': number.detected_at if number else None,
                'provider': attempt.provider if attempt else task.provider,
                'providerName': PROVIDER_NAMES[attempt.provider if attempt else task.provider],
                'providerCode': attempt.code if attempt else ''})
    for row in results.values():
        row['label'] = tables.label_occurrences(task.headers, [(n['column'], n['ordinal'], n['status']) for n in row['numbers']])
    return {'items': list(results.values()), 'total': total}


def results(task_id, user, page, size, status):
    with get_session_factory()() as session:
        task = owned(session, task_id, user)
        return row_results(session, task, page, size, status)


def export(task_id, user, status=''):
    with get_session_factory()() as session, session.begin():
        lock(session)
        task = owned(session, task_id, user)
        if task.state == 'draft':
            raise HTTPException(409, '请先完成预检')
        source = artifact_bytes(session.get(PhoneArtifact, task.source_id))
        # Lock produces a consistent snapshot, including the in-flight statuses and cost reservation.
        rows = row_results(session, task)['items']
        if status:
            raise HTTPException(400, '导出统一包含房源数据、号码异常、号码正常三个工作表；状态筛选仅用于页面预览')
        normal_rows = set()
        for row in rows:
            filled_numbers = [number for number in row['numbers'] if number['status'] != 'MISSING']
            if filled_numbers and all(number['status'] == 'NORMAL' for number in filled_numbers):
                normal_rows.add(row['row'])
        billing_note = ('已确认及可能计费请求，最终以阿里云账单为准' if task.provider == 'ALIYUN'
                        else '已确认及可能计费请求，最终以秒达云合同与账单核对为准')
        snapshot = {'任务ID': task.id, '检测服务商': PROVIDER_NAMES[task.provider],
                    '检测接口': PROVIDER_INTERFACES[task.provider], '快照时间': time.strftime('%Y-%m-%d %H:%M:%S %z'),
                    '任务状态': task.state, '状态口径': '只有全部已填写号码均为正常的房源归入号码正常；其他状态进入号码异常待复核',
                    '正常房源行数': len(normal_rows), '异常及待复核房源行数': len(rows) - len(normal_rows), '金额口径': billing_note,
                    '占用金额（分）': task.used_cents, '说明': '忽略未填写的电话；至少有一个已填写号码，且已填写号码全部正常的行归入号码正常，其余归入号码异常。电话全部未填写、未知、失败、未完成仅表示待复核，并非空号。分类仅含所选行；原表其余行未检测。只导出选中工作表；公式使用缓存值，无缓存时保留公式文本。状态仅代表检测时点。'}
        data = tables.write_result(source, task.original_name, task.sheet, task.header_row, {row['row']: row['label'] for row in rows}, snapshot, normal_rows)
        artifact = put_artifact(session, task, data, f'{Path(task.original_name).stem[:80]}_号码检测{"_未完成" if any(n["status"] in {"PENDING","RUNNING"} for row in rows for n in row["numbers"]) else ""}_{time.strftime("%Y%m%d_%H%M%S")}_{task.id[:8]}.xlsx', 'result', snapshot)
        event(task, '导出三工作表快照', user.id)
        return {'id': artifact.id, 'name': artifact.name, 'downloadUrl': f'/api/phone-detection/{task.id}/artifacts/{artifact.id}'}


def download(task_id, artifact_id, user):
    with get_session_factory()() as session:
        owned(session, task_id, user)
        artifact = session.get(PhoneArtifact, artifact_id)
        if not artifact or artifact.task_id != task_id or artifact.kind != 'result':
            raise HTTPException(404, '结果文件不存在')
        return artifact.name, artifact_bytes(artifact)


def clone(task_id, user, client_key):
    with get_session_factory()() as session:
        task = owned(session, task_id, user)
        data = artifact_bytes(session.get(PhoneArtifact, task.source_id))
        name, report, provider = task.original_name, task.source_report_id, task.provider
    task_id = create(data, name, client_key, user, report)
    with get_session_factory()() as session, session.begin():
        session.get(PhoneTask, task_id).provider = provider
    return task_id


def tick(provider=None, now=None):
    now = time.time() if now is None else now
    with get_session_factory()() as session, session.begin():
        lock(session)
        stale = session.scalars(select(PhoneNumber).where(PhoneNumber.status == 'RUNNING', PhoneNumber.lease_until < now)).all()
        for number in stale:
            number.status, number.reason = 'FAILED', '请求中断，结果未确认，可能已计费；请手动决定是否重试'
            attempt = session.get(PhoneAttempt, number.active_attempt)
            if attempt:
                attempt.state, attempt.finished_at = 'uncertain', now
            session.flush()
            settle(session, session.get(PhoneTask, number.task_id))
        candidates = session.scalars(select(PhoneTask).where(
            PhoneTask.state.in_(['queued', 'running']), PhoneTask.expires_at > now,
            PhoneTask.expired.is_(False)).order_by(PhoneTask.updated_at)).all()
        task = number = account = None
        for candidate in candidates:
            candidate_number = session.scalar(select(PhoneNumber).where(
                PhoneNumber.task_id == candidate.id, PhoneNumber.status == 'PENDING',
                PhoneNumber.available_at <= now).order_by(PhoneNumber.id).limit(1))
            if not candidate_number:
                settle(session, candidate)
                continue
            candidate_account = lock_provider(session, candidate.provider)
            if not provider_available(candidate_account):
                candidate.state, candidate.reason = 'pausing', f'{PROVIDER_NAMES[candidate.provider]}暂不可用，请管理员检查配置'
                settle(session, candidate)
                continue
            if candidate_account.next_call > now:
                continue
            if (candidate_account.used_cents + candidate.unit_cents > candidate_account.limit_cents or
                    candidate.used_cents + candidate.unit_cents > candidate.budget_cents):
                candidate.state, candidate.reason = 'pausing', '费用额度不足或尚未配置，请管理员检查后恢复'
                settle(session, candidate)
                continue
            task, number, account = candidate, candidate_number, candidate_account
            break
        if not task:
            return False
        account.next_call = now + 1 / account.qps
        account.used_cents += task.unit_cents
        task.used_cents += task.unit_cents
        task.state, task.updated_at = 'running', now
        attempt = PhoneAttempt(id=uid(), task_id=task.id, number_id=number.id, provider=task.provider,
                               reserved_cents=task.unit_cents, started_at=now)
        session.add(attempt)
        number.status, number.active_attempt, number.lease_until = 'RUNNING', attempt.id, now + 120
        phone, attempt_id, number_id, task_id, provider_name = number.phone, attempt.id, number.id, task.id, task.provider
    try:
        client = provider.get(provider_name) if isinstance(provider, dict) else provider
        client = client or provider_client(provider_name)
        parameters = inspect.signature(client.query).parameters
        outcome = client.query(phone, attempt_id) if len(parameters) >= 2 else client.query(phone)
    except Exception:
        outcome = Outcome(reason='请求异常，结果未确认，可能已计费')
    with get_session_factory()() as session, session.begin():
        lock(session)
        account = lock_provider(session, provider_name)
        task, number, attempt = session.get(PhoneTask, task_id), session.get(PhoneNumber, number_id), session.get(PhoneAttempt, attempt_id)
        if not task or not number or task.expired:
            return True
        if number.active_attempt != attempt_id or attempt.state not in {'running', 'uncertain'}:
            return True
        if outcome.status not in STATUS_LABELS:
            outcome = Outcome(reason='返回状态无法识别，可能已计费')
        attempt.state, attempt.code, attempt.request_id, attempt.finished_at = outcome.charge, outcome.code, outcome.request_id, time.time()
        if outcome.charge == 'free':
            task.used_cents -= attempt.reserved_cents
            account.used_cents -= attempt.reserved_cents
        number.status, number.reason, number.carrier = outcome.status, outcome.reason, outcome.carrier
        number.detected_at = time.time()
        if task.state in {'failed', 'partial'}:
            task.state = 'running'
        if outcome.throttle and number.throttle_retries < 2 and task.state in {'queued', 'running'}:
            number.throttle_retries += 1
            number.status, number.available_at = 'PENDING', time.time() + 2 ** number.throttle_retries
        if outcome.pause:
            task.state, task.reason = 'pausing', outcome.reason
            account.provider_state, account.safe_reason = '暂不可用', outcome.reason
        elif outcome.status in STATUS_LABELS and outcome.status != 'FAILED':
            account.provider_state, account.safe_reason, account.last_verified_at = '已验证', '', time.time()
        session.flush()
        settle(session, task)
    return True


def expire():
    with get_session_factory()() as session, session.begin():
        lock(session)
        tasks = session.scalars(select(PhoneTask).where(PhoneTask.expired.is_(False), PhoneTask.expires_at < time.time()).limit(20)).all()
        for task in tasks:
            if session.scalar(select(func.count()).select_from(PhoneNumber).where(PhoneNumber.task_id == task.id, PhoneNumber.status == 'RUNNING', PhoneNumber.lease_until > time.time())):
                task.state = 'cancelling'
                continue
            artifacts = session.scalars(select(PhoneArtifact).where(PhoneArtifact.task_id == task.id)).all()
            storage = get_storage()
            for artifact in artifacts:
                if artifact.object_key:
                    if not storage:
                        raise RuntimeError('号码检测文件存储不可用，暂缓过期清理')
                    storage.delete_object(artifact.object_key)
            task.preview = {'rows': task.preview.get('rows', 0), 'unique': task.preview.get('unique', 0), 'finalCounts': counts(session, task.id)}
            for model in (PhoneArtifact, PhoneAttempt, PhoneOccurrence, PhoneNumber, PhoneRow):
                session.execute(delete(model).where(model.task_id == task.id))
            task.original_name, task.headers, task.columns, task.source_id = '已过期任务', [], [], ''
            task.expired, task.state, task.reason = True, 'expired', '保存期已结束，个人信息及文件已清理'
            event(task, '到期清理', 0)


def start_worker():
    initialize()
    stop = threading.Event()
    if os.getenv('APP_ENV') == 'test' or os.getenv('PHONE_WORKER_ENABLED', 'true').lower() in {'false','0','off'}:
        return stop
    def run():
        cleanup_at = 0
        while not stop.is_set():
            try:
                tick()
                if time.time() > cleanup_at:
                    expire()
                    cleanup_at = time.time() + 3600
            except Exception:
                # Deliberately avoid logging credentials, phone values or SQL parameters.
                import logging
                logging.getLogger(__name__).error('号码检测后台处理暂时失败；将在下一轮恢复，请检查数据库与文件存储')
            stop.wait(0.2)
    threading.Thread(target=run, name='phone-detection', daemon=True).start()
    return stop


def source_preview(task_id, user, sheet, header):
    with get_session_factory()() as session:
        task = owned(session, task_id, user)
        wb = tables.workbook(artifact_bytes(session.get(PhoneArtifact, task.source_id)), task.original_name)
        if sheet not in wb.sheetnames:
            raise ValueError('工作表不存在')
        ws = wb[sheet]
        if header > tables.last_row(ws):
            raise ValueError('标题行超出文件范围')
        return {'name': sheet, 'rows': tables.last_row(ws), 'columns': ws.max_column, 'hidden': ws.sheet_state != 'visible',
                'preview': [[tables.masked(c.value) for c in row] for row in ws.iter_rows(min_row=header, max_row=min(header+5, tables.last_row(ws)))]}
