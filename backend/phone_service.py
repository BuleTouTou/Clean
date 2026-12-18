"""Durable phone jobs. All claims and budget changes share one database row lock."""
import hashlib
import inspect
import json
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
from .phone_models import (PhoneAccount, PhoneProviderAccount, PhoneTask, PhoneRow, PhoneNumber,
                           PhoneOccurrence, PhoneAttempt, PhoneArtifact, PhoneCountLedger)
from .phone_provider import (Outcome, STATUS_LABELS, PROVIDERS, PROVIDER_NAMES, PROVIDER_INTERFACES,
                             configured, production_ready, provider_client, transport_failure)
from . import phone_tables as tables
from .storage import get_storage


UNCERTAIN_ATTEMPT_LIMIT = 3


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
                        billing_mode='AMOUNT', interface_verified=module.provider_state in {'已验证', '可用'},
                    ))
                if session.get(PhoneProviderAccount, 'MIAODAYUN') is None:
                    session.add(PhoneProviderAccount(
                        provider='MIAODAYUN', enabled=False, configured=False, provider_state='未配置',
                        safe_reason='接口核验与次数额度待配置', unit_cents=0,
                        limit_cents=0, task_limit_cents=0, qps=1, billing_mode='COUNT',
                        task_limit_count=100,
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


def count_available(account):
    return account.initial_count + account.adjustment_count - account.confirmed_count - account.reserved_count - account.uncertain_count


def count_invariant(account):
    available = count_available(account)
    if any(value < 0 for value in (available, account.confirmed_count, account.reserved_count, account.uncertain_count)):
        raise RuntimeError('次数账本不变量异常，已停止发送新请求')
    return available


def provider_blockers(account):
    blockers = []
    if not credentials_ready(account.provider):
        blockers.append('服务商凭据或正式 HTTPS 地址未配置')
    if account.provider == 'MIAODAYUN':
        if not account.interface_verified:
            blockers.append('尚未完成当前环境的接口核验')
        if not account.count_initialized:
            blockers.append('次数额度待配置')
        if account.task_limit_count <= 0:
            blockers.append('单任务次数上限未配置')
        if account.qps <= 0:
            blockers.append('每秒最多查询数未配置')
        if not production_ready(account.provider):
            blockers.append('生产启用门禁未开放')
        if account.calibrating:
            blockers.append('校准中，暂不发送新请求')
        if account.count_initialized and count_available(account) <= 0:
            blockers.append(f'次数不足（已确认 {account.confirmed_count}，在途 {account.reserved_count}，待确认 {account.uncertain_count}）')
    if not account.enabled:
        blockers.append('管理员已停用')
    if not account.configured:
        blockers.append('服务商设置不完整')
    if account.provider_state in {'暂不可用', '配置异常'}:
        blockers.append(account.safe_reason or '服务商暂不可用')
    return list(dict.fromkeys(blockers))


def provider_available(account):
    return not provider_blockers(account)


def add_count_ledger(session, account, event_type, idempotency_key, *, task_id='', attempt_id='',
                     delta_available=0, delta_confirmed=0, delta_reserved=0, delta_uncertain=0,
                     actor_id=None, reason='', evidence=''):
    existing = session.scalar(select(PhoneCountLedger).where(PhoneCountLedger.idempotency_key == idempotency_key))
    if existing:
        return existing, False
    available = count_invariant(account)
    entry = PhoneCountLedger(
        id=uid(), provider=account.provider, task_id=task_id, attempt_id=attempt_id,
        event_type=event_type, delta_available=delta_available, delta_confirmed=delta_confirmed,
        delta_reserved=delta_reserved, delta_uncertain=delta_uncertain,
        available_after=available, confirmed_after=account.confirmed_count,
        reserved_after=account.reserved_count, uncertain_after=account.uncertain_count,
        idempotency_key=idempotency_key, actor_id=actor_id, reason=reason[:1000], evidence=evidence[:1000],
        created_at=time.time(),
    )
    session.add(entry)
    return entry, True


def task_count_usage(session, task_id):
    values = dict(session.execute(select(PhoneAttempt.state, func.count()).where(
        PhoneAttempt.task_id == task_id, PhoneAttempt.billing_mode == 'COUNT').group_by(PhoneAttempt.state)).all())
    return {'confirmed': values.get('billed', 0), 'reserved': values.get('running', 0),
            'uncertain': values.get('uncertain', 0),
            'occupied': values.get('billed', 0) + values.get('running', 0) + values.get('uncertain', 0)}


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
        task.billing_mode = account.billing_mode
        task.unit_cents = account.unit_cents if account.billing_mode == 'AMOUNT' else 0
        task.task_limit_count = account.task_limit_count if account.billing_mode == 'COUNT' else 0
        task.config_version_snapshot = account.config_version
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
    count_usage = (task.preview.get('finalCountUsage', {}) if task.expired else task_count_usage(session, task.id)) if task.billing_mode == 'COUNT' else {}
    count_usage = {**{'confirmed': 0, 'reserved': 0, 'uncertain': 0, 'occupied': 0}, **count_usage}
    account = session.get(PhoneProviderAccount, task.provider)
    current_task_limit = account.task_limit_count if account and account.billing_mode == 'COUNT' else task.task_limit_count
    effective_task_limit = min(task.task_limit_count, current_task_limit) if task.task_limit_count and current_task_limit else task.task_limit_count
    return {'completedRows': completed_rows, 'startedAt': task.started_at, 'completedAt': task.completed_at,
            'artifacts': [{'id': a.id, 'name': a.name, 'downloadUrl': f'/api/phone-detection/{task.id}/artifacts/{a.id}'} for a in artifacts], 'billing': {**billing, 'retries': attempts - attempted_numbers}, 'id': task.id, 'name': task.original_name, 'state': task.state, 'reason': task.reason,
            'provider': task.provider, 'providerName': PROVIDER_NAMES[task.provider],
            'sourceReportId': task.source_report_id, 'createdAt': task.created_at, 'expiresAt': task.expires_at,
            'expired': task.expired or task.expires_at <= time.time(), 'sheet': task.sheet,
            'headerRow': task.header_row, 'startRow': task.start_row, 'endRow': task.end_row,
            'columns': task.columns, 'headers': task.headers, 'preview': {k:v for k,v in task.preview.items() if k != 'digest'},
            'counts': stat, 'billingMode': task.billing_mode, 'unitCents': task.unit_cents,
            'budgetCents': task.budget_cents, 'usedCents': task.used_cents,
            'taskLimitCount': task.task_limit_count, 'effectiveTaskLimitCount': effective_task_limit,
            'configVersionSnapshot': task.config_version_snapshot, 'countUsage': count_usage,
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


def pause_for_failure(task, reason):
    task.state, task.reason = 'pausing', reason
    event(task, '自动暂停：' + reason, 0)


def pause_if_attempts_unconfirmed(session, task):
    if task.state not in {'queued', 'running'}:
        return
    started = next((item['time'] for item in reversed(task.events)
                    if item['action'] in {'start', 'resume', 'retry'}), task.started_at or 0)
    # The last request can have the same clock value as the user's resume.
    recent = session.scalars(select(PhoneAttempt.state).where(
        PhoneAttempt.task_id == task.id, PhoneAttempt.provider == task.provider,
        PhoneAttempt.started_at > started, PhoneAttempt.state != 'running',
    ).order_by(PhoneAttempt.finished_at.desc(), PhoneAttempt.id.desc()).limit(UNCERTAIN_ATTEMPT_LIMIT)).all()
    if len(recent) == UNCERTAIN_ATTEMPT_LIMIT and all(state == 'uncertain' for state in recent):
        pause_for_failure(task, f'连续 {UNCERTAIN_ATTEMPT_LIMIT} 次请求结果未确认，已自动暂停，请检查失败详情后再继续')


def action(task_id, user, action_name, budget=0, expected_provider=None, task_limit_count=None,
           config_version=None, idempotency_key=''):
    with get_session_factory()() as session, session.begin():
        lock(session)
        task = owned(session, task_id, user)
        account = lock_provider(session, task.provider)
        if action_name in {'start', 'resume', 'retry'}:
            if task.billing_mode != account.billing_mode:
                raise HTTPException(409, '历史任务的管理模式与当前服务商不同，请核清旧请求后重新创建任务')
            operation_key = operation_fingerprint = ''
            if task.billing_mode == 'COUNT':
                if budget or task_limit_count is None or config_version is None or not idempotency_key:
                    raise HTTPException(409, '秒达云按次数管理，请刷新页面后按次数重新确认')
                # Persist the receipt independently of the transient task state: a replay
                # after a quick failure must not schedule a second paid attempt.
                operation_key = 'task-action:' + hashlib.sha256(idempotency_key.encode()).hexdigest()
                operation_fingerprint = hashlib.sha256(json.dumps(
                    [task_id, user.id, action_name, expected_provider, budget, task_limit_count, config_version],
                    separators=(',', ':')).encode()).hexdigest()
                receipt = session.scalar(select(PhoneCountLedger).where(
                    PhoneCountLedger.idempotency_key == operation_key))
                if receipt:
                    if receipt.task_id != task_id or receipt.evidence != operation_fingerprint:
                        raise HTTPException(409, '同一操作标识不能用于不同的任务或请求参数')
                    return
            allowed = {'start': {'ready'}, 'resume': {'paused'}, 'retry': {'partial', 'failed'}}[action_name]
            stat = counts(session, task_id)
            # The final number can auto-pause a task with only failures left.
            retry_paused = action_name == 'retry' and task.state == 'paused' and stat.get('FAILED') and not stat.get('PENDING')
            if task.state not in allowed and not retry_paused:
                if task.state in {'queued', 'running'}:
                    if operation_key:
                        add_count_ledger(session, account, 'TASK_' + action_name.upper(), operation_key,
                                         task_id=task.id, actor_id=user.id,
                                         reason='任务已经在执行，未重复调度', evidence=operation_fingerprint)
                    return
                raise HTTPException(409, '当前任务状态不能执行此操作')
            count = stat.get('PENDING', 0) + (stat.get('FAILED', 0) if action_name == 'retry' else 0)
            if count:
                if expected_provider is not None and expected_provider != task.provider:
                    raise HTTPException(409, '服务商信息已变化，请刷新后重新确认')
                if not provider_available(account):
                    raise HTTPException(409, f'{PROVIDER_NAMES[task.provider]}尚不可用：' + '；'.join(provider_blockers(account)))
                if task.billing_mode == 'COUNT':
                    if action_name == 'start' and (config_version != task.config_version_snapshot or
                                                   config_version != account.config_version):
                        raise HTTPException(409, '服务商配置已变化，请重新预检并确认次数')
                    if task_limit_count != task.task_limit_count:
                        raise HTTPException(409, '任务次数上限已变化，请刷新后重新确认')
                    usage = task_count_usage(session, task.id)
                    effective_limit = min(task.task_limit_count, account.task_limit_count)
                    if usage['occupied'] + count > effective_limit:
                        raise HTTPException(409, f'单任务次数上限不足，还差 {usage["occupied"] + count - effective_limit} 次')
                    available = count_invariant(account)
                    if available < count:
                        raise HTTPException(409, f'本地可用次数不足，还差 {count - available} 次')
                else:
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
            if operation_key:
                add_count_ledger(session, account, 'TASK_' + action_name.upper(), operation_key,
                                 task_id=task.id, actor_id=user.id,
                                 reason='已接受任务操作', evidence=operation_fingerprint)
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


def provider_view(account, include_audit=False):
    credentials = credentials_ready(account.provider)
    blockers = provider_blockers(account)
    if account.calibrating:
        state = '校准中'
    elif not credentials:
        state = '未配置'
    elif account.provider == 'MIAODAYUN' and not account.interface_verified:
        state = '待核验'
    elif account.provider == 'MIAODAYUN' and not account.count_initialized:
        state = '额度待配置'
    elif not production_ready(account.provider):
        state = '待开放'
    elif not account.enabled:
        state = '已停用'
    elif blockers:
        state = '暂不可用'
    else:
        state = '可用'
    reason = '；'.join(blockers)
    available_count = count_available(account) if account.billing_mode == 'COUNT' else 0
    return {'provider': account.provider, 'providerName': PROVIDER_NAMES[account.provider],
            'interfaceName': PROVIDER_INTERFACES[account.provider], 'enabled': account.enabled,
            'configured': account.configured, 'credentialsReady': credentials, 'available': provider_available(account),
            'providerState': state, 'safeReason': reason, 'blockers': blockers,
            'billingMode': account.billing_mode,
            'unitCents': account.unit_cents if account.billing_mode == 'AMOUNT' else None,
            'limitCents': account.limit_cents if account.billing_mode == 'AMOUNT' else None,
            'usedCents': account.used_cents if account.billing_mode == 'AMOUNT' else None,
            'taskLimitCents': account.task_limit_cents if account.billing_mode == 'AMOUNT' else None,
            'availableCount': available_count, 'confirmedCount': account.confirmed_count,
            'reservedCount': account.reserved_count, 'uncertainCount': account.uncertain_count,
            'taskLimitCount': account.task_limit_count if account.billing_mode == 'COUNT' else None,
            'countInitialized': account.count_initialized, 'calibrating': account.calibrating,
            'configVersion': account.config_version, 'qps': account.qps,
            'interfaceVerified': account.interface_verified, 'lastVerifiedAt': account.last_verified_at,
            'verifiedBy': account.verified_by if include_audit else None,
            'verificationNote': account.verification_note if include_audit else '',
            'lastCalibratedAt': account.last_calibrated_at,
            'lastCalibratedBalance': account.last_calibrated_balance,
            'lastCalibratedBy': account.last_calibrated_by if include_audit else None,
            'calibrationNote': account.calibration_note if include_audit else '',
            'transmission': 'SHA256 摘要' if account.provider == 'ALIYUN' else '去重后的明文号码'}


def settings(user=None):
    with get_session_factory()() as session:
        module = session.get(PhoneAccount, 1)
        accounts = [session.get(PhoneProviderAccount, provider) for provider in PROVIDERS]
        is_admin = bool(user and user.role == 'admin')
        return {'retentionDays': module.retention_days, 'providers': [provider_view(account, is_admin) for account in accounts]}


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
            if account.billing_mode == 'COUNT' and any(item.get(field) is not None for field in ('unitCents', 'limitCents', 'taskLimitCents')):
                raise HTTPException(409, '秒达云按次数管理，不能提交金额型配置，请刷新页面')
            if account.billing_mode == 'COUNT' and item.get('configVersion') != account.config_version:
                raise HTTPException(409, f'{PROVIDER_NAMES[provider]}配置已变化，请刷新后重试')
            if item.get('billingMode') not in {None, account.billing_mode}:
                raise HTTPException(409, f'{PROVIDER_NAMES[provider]}管理模式不能由客户端修改')
            if account.billing_mode == 'COUNT':
                limit = item.get('taskLimitCount')
                if type(limit) is not int or not 1 <= limit <= 100000000:
                    raise ValueError('单任务次数上限必须为 1–100000000 的整数')
                account.enabled, account.task_limit_count, account.qps = item['enabled'], limit, item['qps']
                account.configured = account.task_limit_count > 0 and account.qps > 0
            else:
                if item.get('taskLimitCount') is not None:
                    raise HTTPException(409, '阿里云继续按金额管理，不能提交次数型配置')
                if any(item.get(field) is None for field in ('unitCents', 'limitCents', 'taskLimitCents')):
                    raise ValueError('阿里云单价、累计额度和单任务费用上限不能为空')
                if item['limitCents'] < account.used_cents:
                    raise ValueError(f'{PROVIDER_NAMES[provider]}累计额度不能低于已占用金额')
                account.enabled, account.unit_cents = item['enabled'], item['unitCents']
                account.limit_cents, account.task_limit_cents, account.qps = item['limitCents'], item['taskLimitCents'], item['qps']
                account.configured = account.unit_cents > 0 and account.task_limit_cents > 0 and account.qps > 0
            account.config_version += 1
            if account.billing_mode == 'AMOUNT' and account.enabled and account.provider_state in {'暂不可用', '配置异常'}:
                account.provider_state, account.safe_reason = '待验证', ''
            safe_values = {key: value for key, value in item.items() if key not in {'provider', 'unitCents', 'limitCents', 'taskLimitCents'}}
            account.events = (account.events + [{'time': time.time(), 'actor': user.id, 'action': '更新服务商设置', 'values': safe_values}])[-100:]


def _count_account(session, provider, version=None):
    account = lock_provider(session, provider)
    if account.billing_mode != 'COUNT':
        raise HTTPException(409, f'{PROVIDER_NAMES[provider]}不使用次数额度')
    if version is not None and version != account.config_version:
        raise HTTPException(409, '配置已变化，请刷新后重试')
    return account


def _count_operation_account(session, provider, values):
    """Serialize provider admin operations, then recognize an idempotent replay before version checks."""
    account = _count_account(session, provider)
    existing = session.scalar(select(PhoneCountLedger).where(
        PhoneCountLedger.idempotency_key == values['idempotencyKey']))
    if existing:
        return account, True
    if values['configVersion'] != account.config_version:
        raise HTTPException(409, '配置已变化，请刷新后重试')
    return account, False


def record_verification(provider, values, user):
    with get_session_factory()() as session, session.begin():
        account, replay = _count_operation_account(session, provider, values)
        if replay:
            return
        if values['verified'] and not credentials_ready(provider):
            raise HTTPException(409, '服务商凭据或正式 HTTPS 地址未配置，不能记录接口核验通过')
        checked_at = values['checkedAt']
        if checked_at > time.time() + 300:
            raise ValueError('接口核验时间不能晚于当前时间')
        account.interface_verified = values['verified']
        account.last_verified_at = checked_at if values['verified'] else None
        account.verified_by = user.id
        account.verification_note = values['evidence']
        account.verification_config_version = account.config_version
        account.provider_state = '已验证' if values['verified'] else '待核验'
        if values['verified']:
            account.safe_reason = ''
        account.config_version += 1
        add_count_ledger(session, account, 'VERIFY' if values['verified'] else 'REVOKE_VERIFY',
                         values['idempotencyKey'], actor_id=user.id,
                         reason=values['reason'], evidence=values['evidence'])
        account.events = (account.events + [{'time': time.time(), 'actor': user.id,
                          'action': '记录接口核验' if values['verified'] else '撤销接口核验'}])[-100:]


def start_calibration(provider, values, user):
    with get_session_factory()() as session, session.begin():
        account, replay = _count_operation_account(session, provider, values)
        if replay:
            return
        if account.calibrating:
            raise HTTPException(409, '该服务商已经处于校准中')
        account.calibrating = True
        account.config_version += 1
        add_count_ledger(session, account, 'CALIBRATION_START', values['idempotencyKey'], actor_id=user.id,
                         reason=values['reason'])
        account.events = (account.events + [{'time': time.time(), 'actor': user.id, 'action': '开始次数校准'}])[-100:]


def cancel_calibration(provider, values, user):
    with get_session_factory()() as session, session.begin():
        account, replay = _count_operation_account(session, provider, values)
        if replay:
            return
        if not account.calibrating:
            raise HTTPException(409, '该服务商当前不在校准中')
        account.calibrating = False
        account.config_version += 1
        add_count_ledger(session, account, 'CALIBRATION_CANCEL', values['idempotencyKey'], actor_id=user.id,
                         reason=values['reason'])
        account.events = (account.events + [{'time': time.time(), 'actor': user.id, 'action': '取消次数校准'}])[-100:]


def complete_calibration(provider, values, user):
    with get_session_factory()() as session, session.begin():
        account, replay = _count_operation_account(session, provider, values)
        if replay:
            return
        if not account.calibrating:
            raise HTTPException(409, '请先进入校准模式')
        if account.reserved_count:
            raise HTTPException(409, f'仍有 {account.reserved_count} 次在途预留，不能完成校准')
        if account.uncertain_count:
            raise HTTPException(409, f'仍有 {account.uncertain_count} 次待确认占用，请先逐笔处理')
        checked_at = values['checkedAt']
        if checked_at > time.time() + 300:
            raise ValueError('余额核对时间不能晚于当前时间')
        balance = values['availableCount']
        before = count_available(account)
        if not account.count_initialized:
            account.initial_count = balance
            account.count_initialized = True
            event_type = 'INITIALIZE'
        else:
            account.adjustment_count += balance - before
            event_type = 'CALIBRATE'
        account.last_calibrated_at = checked_at
        account.last_calibrated_balance = balance
        account.last_calibrated_by = user.id
        account.calibration_note = values['evidence']
        account.calibrating = False
        account.config_version += 1
        add_count_ledger(session, account, event_type, values['idempotencyKey'], actor_id=user.id,
                         delta_available=balance - before, reason=values['reason'], evidence=values['evidence'])
        account.events = (account.events + [{'time': time.time(), 'actor': user.id, 'action': '初始化次数额度' if event_type == 'INITIALIZE' else '校准次数额度',
                          'before': before, 'after': balance}])[-100:]


def settle_uncertain(attempt_id, values, user):
    with get_session_factory()() as session, session.begin():
        # Match the worker lock order so a manual settlement cannot read a stale
        # attempt while a late response is being committed.
        lock(session)
        existing = session.scalar(select(PhoneCountLedger).where(PhoneCountLedger.idempotency_key == values['idempotencyKey']))
        if existing:
            return
        attempt = session.get(PhoneAttempt, attempt_id)
        source = session.scalar(select(PhoneCountLedger).where(
            PhoneCountLedger.attempt_id == attempt_id,
            PhoneCountLedger.event_type.in_(['MARK_UNCERTAIN', 'LEASE_TO_UNCERTAIN'])).order_by(
                PhoneCountLedger.created_at.desc()))
        if (attempt and attempt.billing_mode != 'COUNT') or (not attempt and not source):
            raise HTTPException(404, '待确认次数记录不存在')
        provider = attempt.provider if attempt else source.provider
        task_id = attempt.task_id if attempt else source.task_id
        account, replay = _count_operation_account(session, provider, values)
        if replay:
            return
        already_settled = session.scalar(select(PhoneCountLedger).where(
            PhoneCountLedger.attempt_id == attempt_id,
            PhoneCountLedger.event_type.in_(['CONFIRM_CONSUMED', 'CONFIRM_NOT_CONSUMED', 'RELEASE'])))
        if (attempt and attempt.state != 'uncertain') or (not attempt and already_settled):
            raise HTTPException(409, '该请求已结算，不能重复处理')
        if account.uncertain_count <= 0:
            raise RuntimeError('次数账本不变量异常，已停止人工结算')
        account.uncertain_count -= 1
        if attempt:
            attempt.evidence = values['evidence']
        if values['consumed']:
            account.confirmed_count += 1
            if attempt:
                attempt.state = 'billed'
            event_type, delta_available, delta_confirmed = 'CONFIRM_CONSUMED', 0, 1
        else:
            if attempt:
                attempt.state = 'free'
            event_type, delta_available, delta_confirmed = 'CONFIRM_NOT_CONSUMED', 1, 0
        task = session.get(PhoneTask, task_id)
        if task and task.expired:
            usage = {**{'confirmed': 0, 'reserved': 0, 'uncertain': 0, 'occupied': 0},
                     **task.preview.get('finalCountUsage', {})}
            usage['uncertain'] = max(0, usage['uncertain'] - 1)
            if values['consumed']:
                usage['confirmed'] += 1
            else:
                usage['occupied'] = max(0, usage['occupied'] - 1)
            task.preview = {**task.preview, 'finalCountUsage': usage}
        add_count_ledger(session, account, event_type, values['idempotencyKey'], task_id=task_id,
                         attempt_id=attempt_id, delta_available=delta_available,
                         delta_confirmed=delta_confirmed, delta_uncertain=-1, actor_id=user.id,
                         reason=values['reason'], evidence=values['evidence'])


def count_ledger(user, provider='MIAODAYUN', page=1, size=50):
    if user.role != 'admin':
        raise HTTPException(403, '仅管理员可以查看次数账本')
    with get_session_factory()() as session:
        query = select(PhoneCountLedger).where(PhoneCountLedger.provider == provider)
        total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
        entries = session.scalars(query.order_by(PhoneCountLedger.created_at.desc()).offset((page - 1) * size).limit(size)).all()
        return {'items': [{'id': item.id, 'provider': item.provider, 'taskId': item.task_id,
                           'attemptId': item.attempt_id, 'eventType': item.event_type,
                           'deltaAvailable': item.delta_available, 'deltaConfirmed': item.delta_confirmed,
                           'deltaReserved': item.delta_reserved, 'deltaUncertain': item.delta_uncertain,
                           'availableAfter': item.available_after, 'confirmedAfter': item.confirmed_after,
                           'reservedAfter': item.reserved_after, 'uncertainAfter': item.uncertain_after,
                           'actorId': item.actor_id, 'reason': item.reason, 'evidence': item.evidence,
                           'createdAt': item.created_at} for item in entries], 'total': total}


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
        count_usage = task_count_usage(session, task.id)
        billing_note = ('已确认及可能计费请求，最终以阿里云账单为准' if task.billing_mode == 'AMOUNT'
                        else '免费额度和套餐额度均按次数消耗；待确认占用需与秒达云后台核对')
        snapshot = {'任务ID': task.id, '检测服务商': PROVIDER_NAMES[task.provider],
                    '检测接口': PROVIDER_INTERFACES[task.provider], '快照时间': time.strftime('%Y-%m-%d %H:%M:%S %z'),
                    '任务状态': task.state, '状态口径': '只有全部已填写号码均为正常的房源归入号码正常；其他状态进入号码异常待复核',
                    '正常房源行数': len(normal_rows), '异常及待复核房源行数': len(rows) - len(normal_rows),
                    '计费模式': task.billing_mode, '额度口径': billing_note,
                    '说明': '忽略未填写的电话；至少有一个已填写号码，且已填写号码全部正常的行归入号码正常，其余归入号码异常。电话全部未填写、未知、失败、未完成仅表示待复核，并非空号。分类仅含所选行；原表其余行未检测。只导出选中工作表；公式使用缓存值，无缓存时保留公式文本。状态仅代表检测时点。'}
        if task.billing_mode == 'COUNT':
            snapshot.update({'已确认消耗（次）': count_usage['confirmed'], '在途预留（次）': count_usage['reserved'],
                             '待确认占用（次）': count_usage['uncertain']})
        else:
            snapshot['占用金额（分）'] = task.used_cents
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


def _count_late_conflict(session, account, task, attempt_id):
    add_count_ledger(session, account, 'LATE_EVIDENCE_REVIEW', f'attempt:{attempt_id}:late-review',
                     task_id=task.id, attempt_id=attempt_id,
                     reason='迟到响应与人工结算矛盾，须人工复核；账本未自动变更')
    account.provider_state, account.safe_reason = '暂不可用', '迟到响应与人工结算矛盾，请管理员人工复核'
    if task.state in {'queued', 'running'}:
        task.state, task.reason = 'pausing', account.safe_reason
        settle(session, task)


def _settle_expired_count_response(session, account, task, attempt_id, outcome):
    """The privacy cleanup removes attempts, but not their non-sensitive ledger IDs."""
    terminal = session.scalar(select(PhoneCountLedger).where(
        PhoneCountLedger.attempt_id == attempt_id,
        PhoneCountLedger.event_type.in_(['CONFIRM_CONSUMED', 'CONFIRM_NOT_CONSUMED', 'RELEASE'])))
    if terminal:
        consumed = terminal.event_type == 'CONFIRM_CONSUMED'
        if (terminal.actor_id is not None and outcome.charge in {'billed', 'free'} and
                consumed != (outcome.charge == 'billed')):
            _count_late_conflict(session, account, task, attempt_id)
        return
    uncertain = session.scalar(select(PhoneCountLedger).where(
        PhoneCountLedger.attempt_id == attempt_id,
        PhoneCountLedger.event_type.in_(['MARK_UNCERTAIN', 'LEASE_TO_UNCERTAIN'])))
    if not uncertain or outcome.charge == 'uncertain':
        return
    if account.uncertain_count <= 0:
        raise RuntimeError('次数账本不变量异常，已停止到期后迟到响应结算')
    account.uncertain_count -= 1
    consumed = outcome.charge == 'billed'
    if consumed:
        account.confirmed_count += 1
    add_count_ledger(session, account, 'CONFIRM_CONSUMED' if consumed else 'RELEASE',
                     f'attempt:{attempt_id}:settle:{outcome.charge}', task_id=task.id, attempt_id=attempt_id,
                     delta_available=0 if consumed else 1, delta_confirmed=1 if consumed else 0,
                     delta_uncertain=-1, reason='个人信息清理后收到原请求响应，结算原待确认占用')
    usage = dict(task.preview.get('finalCountUsage', {}))
    usage['uncertain'] = max(0, usage.get('uncertain', 0) - 1)
    if consumed:
        usage['confirmed'] = usage.get('confirmed', 0) + 1
    else:
        usage['occupied'] = max(0, usage.get('occupied', 0) - 1)
    task.preview = {**task.preview, 'finalCountUsage': usage}


def tick(provider=None, now=None):
    now = time.time() if now is None else now
    with get_session_factory()() as session, session.begin():
        lock(session)
        stale = session.scalars(select(PhoneNumber).where(PhoneNumber.status == 'RUNNING', PhoneNumber.lease_until < now)).all()
        recovered_tasks = set()
        for number in stale:
            number.status, number.reason = 'FAILED', '请求中断，结果未确认，可能已计费；请手动决定是否重试'
            attempt = session.get(PhoneAttempt, number.active_attempt)
            if attempt:
                attempt.state, attempt.finished_at = 'uncertain', now
                if attempt.billing_mode == 'COUNT':
                    stale_account = lock_provider(session, attempt.provider)
                    if stale_account.reserved_count <= 0:
                        raise RuntimeError('次数账本不变量异常，已停止恢复过期请求')
                    stale_account.reserved_count -= 1
                    stale_account.uncertain_count += 1
                    add_count_ledger(session, stale_account, 'LEASE_TO_UNCERTAIN', f'attempt:{attempt.id}:uncertain',
                                     task_id=attempt.task_id, attempt_id=attempt.id,
                                     delta_reserved=-1, delta_uncertain=1,
                                     reason='执行实例重启或租约过期，无法证明请求未发出')
            recovered_tasks.add(number.task_id)
        session.flush()
        for recovered_id in recovered_tasks:
            recovered_task = session.get(PhoneTask, recovered_id)
            pause_if_attempts_unconfirmed(session, recovered_task)
            settle(session, recovered_task)
        if recovered_tasks:
            session.flush()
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
            if candidate.billing_mode != candidate_account.billing_mode:
                candidate.state, candidate.reason = 'pausing', '历史任务管理模式已变化，请核清旧请求后重新创建任务'
                settle(session, candidate)
                continue
            if not provider_available(candidate_account):
                candidate.state, candidate.reason = 'pausing', f'{PROVIDER_NAMES[candidate.provider]}暂不可用，请管理员检查配置'
                settle(session, candidate)
                continue
            if candidate_account.next_call > now:
                continue
            if candidate.billing_mode == 'COUNT':
                usage = task_count_usage(session, candidate.id)
                effective_limit = min(candidate.task_limit_count, candidate_account.task_limit_count)
                if count_invariant(candidate_account) < 1 or usage['occupied'] + 1 > effective_limit:
                    candidate.state, candidate.reason = 'pausing', '次数不足或达到单任务次数上限，请核对后手动继续'
                    settle(session, candidate)
                    continue
            elif (candidate_account.used_cents + candidate.unit_cents > candidate_account.limit_cents or
                  candidate.used_cents + candidate.unit_cents > candidate.budget_cents):
                    candidate.state, candidate.reason = 'pausing', '费用额度不足或尚未配置，请管理员检查后恢复'
                    settle(session, candidate)
                    continue
            task, number, account = candidate, candidate_number, candidate_account
            break
        if not task:
            return False
        account.next_call = now + 1 / account.qps
        if task.billing_mode == 'COUNT':
            account.reserved_count += 1
        else:
            account.used_cents += task.unit_cents
            task.used_cents += task.unit_cents
        task.state, task.updated_at = 'running', now
        attempt = PhoneAttempt(id=uid(), task_id=task.id, number_id=number.id, provider=task.provider,
                               reserved_cents=task.unit_cents if task.billing_mode == 'AMOUNT' else 0,
                               billing_mode=task.billing_mode,
                               reserved_count=1 if task.billing_mode == 'COUNT' else 0, started_at=now)
        session.add(attempt)
        if task.billing_mode == 'COUNT':
            session.flush()
            add_count_ledger(session, account, 'RESERVE', f'attempt:{attempt.id}:reserve', task_id=task.id,
                             attempt_id=attempt.id, delta_available=-1, delta_reserved=1,
                             reason='发送单个去重号码前原子预留')
        number.status, number.active_attempt, number.lease_until = 'RUNNING', attempt.id, now + 120
        phone, attempt_id, number_id, task_id, provider_name = number.phone, attempt.id, number.id, task.id, task.provider
    try:
        client = provider.get(provider_name) if isinstance(provider, dict) else provider
        client = client or provider_client(provider_name)
        parameters = inspect.signature(client.query).parameters
        outcome = client.query(phone, attempt_id) if len(parameters) >= 2 else client.query(phone)
    except Exception as exc:
        outcome = transport_failure(exc, provider_name) or Outcome(reason='请求异常，结果未确认，可能已计费')
    with get_session_factory()() as session, session.begin():
        lock(session)
        account = lock_provider(session, provider_name)
        task, number, attempt = session.get(PhoneTask, task_id), session.get(PhoneNumber, number_id), session.get(PhoneAttempt, attempt_id)
        if outcome.status not in STATUS_LABELS or outcome.charge not in {'billed', 'free', 'uncertain'}:
            outcome = Outcome(reason='返回状态无法识别，可能已计费')
        if task and task.expired and task.billing_mode == 'COUNT':
            _settle_expired_count_response(session, account, task, attempt_id, outcome)
            return True
        if not task or not number or not attempt or task.expired:
            return True
        if attempt.state not in {'running', 'uncertain'}:
            if (attempt.billing_mode == 'COUNT' and outcome.charge in {'billed', 'free'} and
                    attempt.state != outcome.charge and attempt.evidence):
                _count_late_conflict(session, account, task, attempt.id)
            return True
        is_current_attempt = number.active_attempt == attempt_id
        if not is_current_attempt and attempt.billing_mode != 'COUNT':
            return True
        previous_attempt_state = attempt.state
        attempt.state, attempt.code, attempt.request_id, attempt.finished_at = outcome.charge, outcome.code, outcome.request_id, time.time()
        if attempt.billing_mode == 'COUNT':
            source = 'reserved' if previous_attempt_state == 'running' else 'uncertain'
            if source == 'reserved':
                if account.reserved_count <= 0:
                    raise RuntimeError('次数账本不变量异常，已停止结算')
                account.reserved_count -= 1
            else:
                if account.uncertain_count <= 0:
                    raise RuntimeError('次数账本不变量异常，已停止迟到响应结算')
                account.uncertain_count -= 1
            delta_reserved, delta_uncertain = (-1, 0) if source == 'reserved' else (0, -1)
            if outcome.charge == 'billed':
                account.confirmed_count += 1
                event_type, delta_available, delta_confirmed = 'CONFIRM_CONSUMED', 0, 1
            elif outcome.charge == 'free':
                event_type, delta_available, delta_confirmed = 'RELEASE', 1, 0
            else:
                account.uncertain_count += 1
                delta_uncertain += 1
                event_type, delta_available, delta_confirmed = 'MARK_UNCERTAIN', 0, 0
            add_count_ledger(session, account, event_type, f'attempt:{attempt.id}:settle:{outcome.charge}',
                             task_id=attempt.task_id, attempt_id=attempt.id,
                             delta_available=delta_available, delta_confirmed=delta_confirmed,
                             delta_reserved=delta_reserved, delta_uncertain=delta_uncertain,
                             reason=outcome.reason)
        elif outcome.charge == 'free':
            task.used_cents -= attempt.reserved_cents
            account.used_cents -= attempt.reserved_cents
        # A late COUNT response still settles its original reservation, but must
        # never overwrite the result or state of the user's newer retry.
        if not is_current_attempt:
            return True
        number.status, number.reason, number.carrier = outcome.status, outcome.reason, outcome.carrier
        number.detected_at = time.time()
        if task.state in {'failed', 'partial'}:
            task.state = 'running'
        if outcome.throttle and task.provider == 'ALIYUN' and number.throttle_retries < 2 and task.state in {'queued', 'running'}:
            number.throttle_retries += 1
            number.status, number.available_at = 'PENDING', time.time() + 2 ** number.throttle_retries
        if outcome.pause or outcome.pause_task:
            if task.state in {'queued', 'running'}:
                pause_for_failure(task, outcome.reason)
                if outcome.pause and account.provider_state not in {'暂不可用', '配置异常'}:
                    account.provider_state, account.safe_reason = '暂不可用', outcome.reason
        elif (outcome.status != 'FAILED' and
              not (account.billing_mode == 'COUNT' and account.provider_state in {'暂不可用', '配置异常'})):
            account.provider_state, account.safe_reason, account.last_verified_at = '已验证', '', time.time()
        session.flush()
        if outcome.charge == 'uncertain':
            pause_if_attempts_unconfirmed(session, task)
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
            # Cleanup can run before the next worker recovery pass. Never delete
            # an unresolved reservation: retain it as reconcilable Q in the ledger.
            stale_attempts = session.scalars(select(PhoneAttempt).where(
                PhoneAttempt.task_id == task.id, PhoneAttempt.billing_mode == 'COUNT',
                PhoneAttempt.state == 'running')).all()
            for attempt in stale_attempts:
                account = lock_provider(session, attempt.provider)
                if account.reserved_count <= 0:
                    raise RuntimeError('次数账本不变量异常，已停止过期清理')
                account.reserved_count -= 1
                account.uncertain_count += 1
                attempt.state, attempt.finished_at = 'uncertain', time.time()
                number = session.get(PhoneNumber, attempt.number_id)
                if number and number.active_attempt == attempt.id:
                    number.status, number.reason = 'FAILED', '任务到期时请求结果未确认，待人工核对消耗'
                add_count_ledger(session, account, 'LEASE_TO_UNCERTAIN', f'attempt:{attempt.id}:uncertain',
                                 task_id=task.id, attempt_id=attempt.id, delta_reserved=-1, delta_uncertain=1,
                                 reason='保存期结束时请求租约已过期，保留待确认占用后清理个人信息')
            session.flush()
            artifacts = session.scalars(select(PhoneArtifact).where(PhoneArtifact.task_id == task.id)).all()
            storage = get_storage()
            for artifact in artifacts:
                if artifact.object_key:
                    if not storage:
                        raise RuntimeError('号码检测文件存储不可用，暂缓过期清理')
                    storage.delete_object(artifact.object_key)
            task.preview = {'rows': task.preview.get('rows', 0), 'unique': task.preview.get('unique', 0),
                            'finalCounts': counts(session, task.id),
                            'finalCountUsage': task_count_usage(session, task.id) if task.billing_mode == 'COUNT' else {}}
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
