import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import delete, select

from backend.app import app
from backend.auth import ensure_admin
from backend.db import User, get_session_factory
from backend import phone_service as svc, phone_tables as tables
from backend.phone_models import PhoneAccount, PhoneProviderAccount, PhoneTask, PhoneNumber, PhoneAttempt, PhoneArtifact, PhoneOccurrence, PhoneRow, PhoneCountLedger
from backend.phone_provider import Outcome, parse_response, parse_miaodayun_response


@pytest.fixture
def user(monkeypatch):
    monkeypatch.setenv('PHONE_WORKER_ENABLED', 'false')
    monkeypatch.setattr(svc, 'configured', lambda provider='ALIYUN': True)
    ensure_admin()
    svc.initialize()
    with get_session_factory()() as s, s.begin():
        for model in (PhoneArtifact, PhoneAttempt, PhoneOccurrence, PhoneNumber, PhoneRow, PhoneTask, PhoneCountLedger):
            s.execute(delete(model))
        a = s.get(PhoneAccount, 1)
        a.used_cents, a.next_call, a.configured, a.unit_cents, a.limit_cents, a.task_limit_cents, a.qps = 0, 0, True, 5, 10000, 10000, 300
        a.retention_days = 30
        aliyun = s.get(PhoneProviderAccount, 'ALIYUN')
        aliyun.enabled, aliyun.configured, aliyun.used_cents, aliyun.next_call = True, True, 0, 0
        aliyun.unit_cents, aliyun.limit_cents, aliyun.task_limit_cents, aliyun.qps = 5, 10000, 10000, 300
        aliyun.provider_state, aliyun.safe_reason = '待验证', ''
        miao = s.get(PhoneProviderAccount, 'MIAODAYUN')
        miao.enabled, miao.configured, miao.used_cents, miao.next_call = False, False, 0, 0
        miao.unit_cents, miao.limit_cents, miao.task_limit_cents, miao.qps = 0, 0, 0, 1
        miao.provider_state, miao.safe_reason, miao.billing_mode = '未配置', '接口核验与次数额度待配置', 'COUNT'
        miao.count_initialized, miao.interface_verified, miao.calibrating = False, False, False
        miao.initial_count = miao.adjustment_count = miao.confirmed_count = miao.reserved_count = miao.uncertain_count = 0
        miao.task_limit_count, miao.config_version = 100, 1
        u = s.scalar(select(User).where(User.username == 'admin'))
    return u


def file_bytes(rows=None):
    wb = Workbook(); ws = wb.active; ws.title = '出售'
    for row in rows or [['房源编号', '业主联系方式', '备用电话', '未匹配原因', '号码状态'],
        ['A', '13800000001 / 13800000002', None, '栋座未匹配', '旧结果'],
        ['A', '+86 138-0000-0001', '19200000000', None, None],
        [None, None, None, None, None],
        ['B', '=1+1', '138****0003', None, None]]:
        ws.append(row)
    ws.row_dimensions[3].hidden = True
    ws['A2'].number_format = '@'; ws.column_dimensions['A'].width = 26
    wb.create_sheet('其他')['A1'] = '=1+2'
    output=io.BytesIO();wb.save(output);return output.getvalue()


def ready(user, rows=None, key=None):
    task_id=svc.create(file_bytes(rows),'房源.xlsx',key or svc.uid(),user)
    count = len(rows) if rows else 5
    svc.configure_task(task_id,user,'出售',1,2,count,[2] if rows else [3,2])
    return task_id


def enable_miaodayun(available=100, task_limit=100, qps=10):
    with get_session_factory()() as session, session.begin():
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        account.enabled = account.configured = account.interface_verified = account.count_initialized = True
        account.billing_mode, account.provider_state = 'COUNT', '已验证'
        account.initial_count, account.adjustment_count = available, 0
        account.confirmed_count = account.reserved_count = account.uncertain_count = 0
        account.task_limit_count, account.qps, account.next_call = task_limit, qps, 0
        return account.config_version


class Fake:
    def __init__(self, outcomes=None):
        self.calls=[]; self.outcomes=outcomes or {}
    def query(self, phone):
        self.calls.append(phone)
        return self.outcomes.get(phone, Outcome('NORMAL', 'OK', 'request-test', charge='billed'))


def drain(provider, count=10):
    now = time.time() + 10
    for _ in range(count):
        # 明确推进模拟时间，不能依赖测试机器恰好慢于账户 QPS 间隔。
        with get_session_factory()() as session:
            now = max(now, *(session.get(PhoneProviderAccount, name).next_call for name in ('ALIYUN','MIAODAYUN')))
        svc.tick(provider, now=now)
        now += 1


def test_local_normalization_and_preserve_workbook(user):
    task_id=ready(user)
    data=svc.detail(task_id,user)
    assert data['preview']['unique']==2
    assert data['preview']['duplicates']==1
    assert data['columns']==[2,3]
    assert data['preview']['local']=={'MISSING':3,'UNSUPPORTED':1,'INVALID':1,'INCOMPLETE':1}
    svc.action(task_id,user,'start',10)
    fake=Fake({'13800000002':Outcome('NOT_EXIST','OK',charge='billed')}); drain(fake)
    assert sorted(fake.calls)==['13800000001','13800000002']
    assert svc.detail(task_id,user)['state']=='completed'
    rows=svc.results(task_id,user,1,50,'')['items']
    assert [r['row'] for r in rows]==[2,3,4,5]
    assert rows[0]['label']=='业主联系方式#1：正常；业主联系方式#2：空号；备用电话#1：未填写'
    assert rows[1]['label']=='业主联系方式#1：正常；备用电话#1：不支持检测'
    assert '13800000001' not in str(rows)
    artifact=svc.export(task_id,user)
    name,payload=svc.download(task_id,artifact['id'],user)
    wb=load_workbook(io.BytesIO(payload));ws=wb['出售']
    assert ws['B2'].value=='13800000001 / 13800000002'
    assert ws['D2'].value=='栋座未匹配'
    assert ws['E1'].value=='号码状态（原文件）'
    assert ws['F1'].value=='号码状态'
    assert ws['B5'].value=='=1+1' and ws['B5'].data_type=='s'
    assert wb.sheetnames==['出售','号码异常','号码正常']
    assert wb['号码异常'].max_row==5
    assert wb['号码正常'].max_row==1
    assert not wb['号码异常'].row_dimensions[3].hidden
    assert ws.row_dimensions[3].hidden
    assert ws.column_dimensions['A'].width==26
    assert ws['F2'].alignment.wrap_text
    assert svc.results(task_id,user,1,50,'NORMAL')['total']==2
    assert svc.results(task_id,user,1,50,'NOT_EXIST')['total']==1
    with pytest.raises(HTTPException) as error:
        svc.export(task_id,user,'NOT_EXIST')
    assert error.value.status_code==400


@pytest.mark.parametrize('value,expected',[
    ('１３８０００００００１', [('13800000001','')]),
    ('008613800000001', [('13800000001','')]),
    ('13800000001 13800000002', [('13800000001',''),('13800000002','')]),
    ('王先生13800000001', [('王先生138****0001','INVALID')]),
    ('1234567', [('123****4567','INVALID')]),
    ('138****0001',[('138****0001','INCOMPLETE')]),
    ('01012345678',[('010****5678','UNSUPPORTED')]),
    (13800000001.0,[('13800000001','')]),
])
def test_tokens(value, expected):
    wb=Workbook();c=wb.active.cell(1,1,value)
    assert tables.pieces(c)==expected


def test_idempotency_ownership_and_local_only(user, monkeypatch):
    payload = file_bytes()
    task_id=svc.create(payload,'房源.xlsx','same',user)
    svc.configure_task(task_id,user,'出售',1,2,5,[3,2])
    assert svc.create(payload,'房源.xlsx','same',user)==task_id
    other=SimpleNamespace(id=user.id+100,role='user')
    for fn,args in [(svc.detail,(task_id,other)),(svc.results,(task_id,other,1,50,'')),(svc.export,(task_id,other)),(svc.action,(task_id,other,'start',100))]:
        with pytest.raises(HTTPException) as exc: fn(*args)
        assert exc.value.status_code==404
    with pytest.raises(HTTPException): svc.create(file_bytes([['a','b'],['a','x']]),'房源.xlsx','same',user)
    task_id=ready(user,[['房源','业主电话'],['A','138****0001']])
    monkeypatch.setattr(svc,'configured',lambda provider='ALIYUN':False)
    svc.action(task_id,user,'start',0)
    assert svc.detail(task_id,user)['state']=='completed'
    assert svc.detail(task_id,user)['usedCents']==0


def test_failure_ambiguity_manual_retry_and_no_success_replay(user):
    task_id=ready(user,[['房源','业主电话'],['A','13800000001'],['B','13800000002']])
    svc.action(task_id,user,'start',10)
    fake=Fake({'13800000002':Outcome(reason='结果未确认')});drain(fake)
    view=svc.detail(task_id,user)
    assert view['state']=='partial' and view['usedCents']==10
    assert view['billing']['uncertain']==1
    svc.action(task_id,user,'retry',15)
    drain(Fake())
    view=svc.detail(task_id,user)
    assert view['counts']=={'NORMAL':2} and view['usedCents']==15 and view['billing']['retries']==1


def test_pause_cancel_inflight_and_atomic_claim(user):
    task_id=ready(user,[['房源','业主电话'],['A','13800000001'],['B','13800000002']]);svc.action(task_id,user,'start',10)
    entered=threading.Event(); release=threading.Event()
    class Blocking(Fake):
        def query(self, phone):
            entered.set(); release.wait(5)
            return super().query(phone)
    fake=Blocking()
    with ThreadPoolExecutor(2) as pool:
        work=pool.submit(svc.tick,fake)
        assert entered.wait(3)
        svc.action(task_id,user,'pause')
        assert svc.detail(task_id,user)['state']=='pausing'
        assert not svc.tick(fake,now=time.time()+10)
        release.set(); assert work.result()
    assert svc.detail(task_id,user)['state']=='paused'
    assert len(fake.calls)==1
    svc.action(task_id,user,'resume',10)
    svc.action(task_id,user,'cancel')
    assert svc.detail(task_id,user)['state']=='cancelled'
    assert not svc.tick(fake,now=time.time()+10)
    assert svc.detail(task_id,user)['counts']['PENDING']==1


def test_concurrent_workers_single_claim_and_account_budget(user):
    task_id=ready(user,[['房源','业主电话'],['A','13800000001']]);svc.action(task_id,user,'start',5)
    fake=Fake()
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _:svc.tick(fake,now=time.time()+10),range(4)))
    assert fake.calls==['13800000001']
    assert svc.detail(task_id,user)['usedCents']==5
    with get_session_factory()() as s, s.begin(): s.get(PhoneProviderAccount,'ALIYUN').limit_cents=5
    task2=ready(user,[['房源','业主电话'],['B','13800000002']])
    with pytest.raises(HTTPException):svc.action(task2,user,'start',5)
    assert len(fake.calls)==1


def test_stale_lease_never_auto_replays(user):
    task_id=ready(user,[['房源','业主电话'],['A','13800000001']]);svc.action(task_id,user,'start',5)
    with get_session_factory()() as s, s.begin():
        n=s.scalar(select(PhoneNumber).where(PhoneNumber.task_id==task_id));n.status='RUNNING';n.lease_until=time.time()-1;n.active_attempt=svc.uid()
        s.add(PhoneAttempt(id=n.active_attempt,task_id=task_id,number_id=n.id,reserved_cents=5,started_at=time.time()-130))
        s.get(PhoneTask,task_id).used_cents=5;s.get(PhoneProviderAccount,'ALIYUN').used_cents=5
    fake=Fake();svc.tick(fake)
    assert fake.calls==[]
    view=svc.detail(task_id,user)
    assert view['counts']=={'FAILED':1} and view['usedCents']==5 and view['state']=='failed'


def test_free_throttle_max_two_and_auth_pauses(user):
    task_id=ready(user,[['房源','业主电话'],['A','13800000001']]);svc.action(task_id,user,'start',5)
    fake=Fake({'13800000001':parse_response({'Code':'Throttling'})});drain(fake)
    assert len(fake.calls)==3
    assert svc.detail(task_id,user)['usedCents']==0
    svc.action(task_id,user,'retry',5)
    auth=Fake({'13800000001':parse_response({'Code':'Ram.PermissionDeny'})});drain(auth)
    assert len(auth.calls)==1 and svc.detail(task_id,user)['state']=='paused'


def test_provider_contract_is_conservative():
    for status in ('NORMAL','NOT_EXIST','SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF','BUSY','UNKNOWN'):
        result=parse_response({'Code':'OK','Data':{'Status':status},'RequestId':'test-id'})
        assert result.status==status
        assert result.charge==('free' if status=='UNKNOWN' else 'billed')
    for body in ({'Code':'OK'}, {'Code':'OK','Data':{'Status':'NEW'}}, {'Code':'InternalError','Message':'secret'}):
        result=parse_response(body)
        assert result.status=='FAILED' and result.charge=='uncertain'
        assert 'secret' not in str(result)
    assert parse_response({'Code':'RequestFrequencyLimit'}).throttle is False


@pytest.mark.parametrize('remote,expected', [
    (0, 'NOT_EXIST'), (1, 'NORMAL'), (2, 'SILENT'), (3, 'RISK'), (4, 'SUSPECTED_EMPTY'), (5, 'UNKNOWN'),
])
def test_miaodayun_status_contract(remote, expected):
    result = parse_miaodayun_response({'code': 0, 'data': [{'phone': '13800000001', 'status': remote}]}, '13800000001')
    assert result.status == expected and result.charge == 'billed'


@pytest.mark.parametrize('body', [
    {'code': 0, 'data': []},
    {'code': 0, 'data': [{'phone': '13800000002', 'status': 1}]},
    {'code': 0, 'data': [{'phone': '13800000001', 'status': 6}]},
    {'code': 0, 'data': [{'phone': '13800000001', 'status': True}]},
    {'code': 1, 'data': [{'phone': '13800000001', 'status': 1}]},
])
def test_miaodayun_invalid_responses_fail_closed(body):
    result = parse_miaodayun_response(body, '13800000001')
    assert result.status == 'FAILED' and result.charge == 'uncertain'
    assert '13800000001' not in str(result)


def test_provider_selection_freezes_after_start_and_export_is_dynamic(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: provider == 'MIAODAYUN')
    version = enable_miaodayun(1000, 1000, 20)
    task_id = svc.create(file_bytes([['房源','业主电话'],['A','13800000001']]), '房源.xlsx', svc.uid(), user)
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    assert svc.detail(task_id, user)['providerName'] == '秒达云'
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 1000, version, svc.uid())
    with pytest.raises(HTTPException, match='不能修改预检范围'):
        svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'ALIYUN')
    drain(Fake({'13800000001': Outcome('SILENT', '0', charge='billed')}))
    artifact = svc.export(task_id, user)
    with get_session_factory()() as session:
        snapshot = session.get(PhoneArtifact, artifact['id']).snapshot
        assert snapshot['检测服务商'] == '秒达云'
        assert snapshot['检测接口'] == 'POST /api/open/blank/check'
        assert snapshot['计费模式'] == 'COUNT'
        assert snapshot['已确认消耗（次）'] == 1
        assert '阿里云' not in snapshot['额度口径']


def test_provider_throttles_and_budgets_are_independent(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: provider == 'MIAODAYUN')
    version = enable_miaodayun(1, 100, 10)
    with get_session_factory()() as session, session.begin():
        aliyun = session.get(PhoneProviderAccount, 'ALIYUN')
        aliyun.next_call = time.time() + 100
    aliyun_task = ready(user, [['房源','业主电话'],['A','13800000001']])
    svc.action(aliyun_task, user, 'start', 5, 'ALIYUN')
    miao_task = svc.create(file_bytes([['房源','业主电话'],['B','13800000002']]), '秒达.xlsx', svc.uid(), user)
    svc.configure_task(miao_task, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(miao_task, user, 'start', 0, 'MIAODAYUN', 100, version, svc.uid())
    miao = Fake()
    assert svc.tick({'ALIYUN': Fake(), 'MIAODAYUN': miao}, now=time.time() + 10)
    assert miao.calls == ['13800000002']
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert account.confirmed_count == 1 and svc.count_available(account) == 0
        assert session.get(PhoneProviderAccount, 'ALIYUN').used_cents == 0


def test_settings_api_is_provider_scoped_and_never_returns_secrets(user, monkeypatch):
    monkeypatch.setenv('MIAODAYUN_APP_ID', 'private-app-id')
    monkeypatch.setenv('MIAODAYUN_APP_KEY', 'private-app-key')
    monkeypatch.setenv('MIAODAYUN_BASE_URL', 'https://provider.invalid')
    monkeypatch.delenv('MIAODAYUN_PRODUCTION_READY', raising=False)
    with TestClient(app) as client:
        client.post('/api/auth/login', json={'username':'admin','password':'test-admin-password'})
        view = client.get('/api/phone-detection/settings')
        assert view.status_code == 200
        payload = view.json()
        assert [item['provider'] for item in payload['providers']] == ['ALIYUN','MIAODAYUN']
        miao = payload['providers'][1]
        assert not miao['available'] and miao['providerState'] == '待核验'
        assert miao['billingMode'] == 'COUNT' and miao['unitCents'] is None
        assert 'private-app' not in str(payload)
        saved = client.put('/api/phone-detection/settings', json={'retentionDays':45, 'providers':[
            {'provider':'ALIYUN','enabled':True,'billingMode':'AMOUNT','unitCents':5,'limitCents':10000,'taskLimitCents':10000,'qps':5},
            {'provider':'MIAODAYUN','enabled':True,'billingMode':'COUNT','taskLimitCount':100,'qps':1,'configVersion':miao['configVersion']},
        ]})
        assert saved.status_code == 200, saved.text
        assert saved.json()['retentionDays'] == 45
        assert not saved.json()['providers'][1]['available']


def test_miaodayun_initialization_is_append_only_and_idempotent(user):
    start_key, complete_key = svc.uid(), svc.uid()
    svc.start_calibration('MIAODAYUN', {'configVersion': 1, 'idempotencyKey': start_key, 'reason': '首次人工核对'}, user)
    values = {'configVersion': 2, 'idempotencyKey': complete_key, 'reason': '首次人工核对',
              'availableCount': 998, 'checkedAt': time.time(), 'evidence': '供应商后台脱敏余额截图编号 smoke-after'}
    svc.complete_calibration('MIAODAYUN', values, user)
    svc.complete_calibration('MIAODAYUN', values, user)
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert account.initial_count == 998 and account.adjustment_count == 0
        assert svc.count_available(account) == 998 and account.count_initialized
        entries = session.scalars(select(PhoneCountLedger).where(PhoneCountLedger.provider == 'MIAODAYUN')).all()
        assert [entry.event_type for entry in entries] == ['CALIBRATION_START', 'INITIALIZE']


def test_miaodayun_count_success_uncertain_retry_and_manual_settlement(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: provider == 'MIAODAYUN')
    version = enable_miaodayun(3, 3)
    task_id = svc.create(file_bytes([['房源','业主电话'],['A','13800000001']]), '次数.xlsx', svc.uid(), user)
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 3, version, svc.uid())
    drain(Fake({'13800000001': Outcome(reason='响应缺失，消费未知')}))
    first = svc.detail(task_id, user)
    assert first['countUsage'] == {'confirmed': 0, 'reserved': 0, 'uncertain': 1, 'occupied': 1}
    svc.action(task_id, user, 'retry', 0, 'MIAODAYUN', 3, version, svc.uid())
    drain(Fake())
    second = svc.detail(task_id, user)
    assert second['countUsage'] == {'confirmed': 1, 'reserved': 0, 'uncertain': 1, 'occupied': 2}
    with get_session_factory()() as session:
        uncertain = session.scalar(select(PhoneAttempt).where(PhoneAttempt.task_id == task_id, PhoneAttempt.state == 'uncertain'))
        attempt_id = uncertain.id
    key = svc.uid()
    values = {'configVersion': version, 'idempotencyKey': key, 'reason': '后台逐笔核对',
              'evidence': '脱敏请求标识匹配供应商消耗记录', 'consumed': True}
    svc.settle_uncertain(attempt_id, values, user)
    svc.settle_uncertain(attempt_id, values, user)
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert (svc.count_available(account), account.confirmed_count, account.reserved_count, account.uncertain_count) == (1, 2, 0, 0)


def test_miaodayun_last_count_is_reserved_once_across_tasks(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: provider == 'MIAODAYUN')
    version = enable_miaodayun(1, 2)
    task_ids = []
    for phone in ('13800000001', '13800000002'):
        task_id = svc.create(file_bytes([['房源','业主电话'],['A',phone]]), '次数.xlsx', svc.uid(), user)
        svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
        svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 2, version, svc.uid())
        task_ids.append(task_id)
    fake = Fake()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: svc.tick(fake, now=time.time() + 10), range(2)))
    drain(fake)
    assert len(fake.calls) == 1
    assert sorted(svc.detail(task_id, user)['state'] for task_id in task_ids) == ['completed', 'paused']
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert (svc.count_available(account), account.confirmed_count, account.reserved_count) == (0, 1, 0)


def test_miaodayun_rejects_old_amount_configuration(user):
    with pytest.raises(HTTPException, match='按次数管理'):
        svc.save_settings({'retentionDays': 30, 'providers': [{
            'provider': 'MIAODAYUN', 'enabled': True, 'billingMode': 'COUNT', 'unitCents': 1,
            'limitCents': 1000, 'taskLimitCents': 100, 'taskLimitCount': None, 'qps': 1, 'configVersion': 1,
        }]}, user)


@pytest.mark.parametrize(('action_name', 'state'), [('start', 'ready'), ('resume', 'paused'), ('retry', 'failed')])
def test_miaodayun_historical_amount_tasks_cannot_dispatch(user, monkeypatch, action_name, state):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    enable_miaodayun()
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    with get_session_factory()() as session, session.begin():
        task = session.get(PhoneTask, task_id)
        task.provider, task.state = 'MIAODAYUN', state
        task.unit_cents, task.budget_cents = 1, 100
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        account.unit_cents, account.limit_cents, account.task_limit_cents = 1, 100, 100
    with pytest.raises(HTTPException, match='管理模式'):
        svc.action(task_id, user, action_name, 100, 'MIAODAYUN')
    with get_session_factory()() as session, session.begin():
        session.get(PhoneTask, task_id).state = 'queued'
    fake = Fake()
    assert svc.tick(fake, now=time.time() + 10) is False
    assert not fake.calls
    assert svc.detail(task_id, user)['state'] == 'paused'


def test_miaodayun_first_start_rechecks_current_config_version(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    version = enable_miaodayun()
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    with get_session_factory()() as session, session.begin():
        session.get(PhoneProviderAccount, 'MIAODAYUN').config_version += 1
    with pytest.raises(HTTPException, match='重新预检'):
        svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 100, version, svc.uid())
    assert svc.detail(task_id, user)['state'] == 'ready'
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 100, version + 1, svc.uid())
    assert svc.detail(task_id, user)['state'] == 'queued'


def test_miaodayun_action_receipt_survives_fast_failure_and_binds_payload(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    version = enable_miaodayun(10, 10)
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    start_key, retry_key = svc.uid(), svc.uid()
    fake = Fake({'13800000001': Outcome(reason='响应缺失，消费未知')})
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 10, version, start_key)
    drain(fake)
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 10, version, start_key)
    assert svc.detail(task_id, user)['state'] == 'failed'
    svc.action(task_id, user, 'retry', 0, 'MIAODAYUN', 10, version, retry_key)
    drain(fake)
    svc.action(task_id, user, 'retry', 0, 'MIAODAYUN', 10, version, retry_key)
    drain(fake)
    assert len(fake.calls) == 2
    assert svc.detail(task_id, user)['countUsage']['occupied'] == 2
    with pytest.raises(HTTPException, match='同一操作标识'):
        svc.action(task_id, user, 'retry', 0, 'MIAODAYUN', 9, version, retry_key)


def test_miaodayun_late_response_settles_original_attempt_not_new_retry(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    version = enable_miaodayun(3, 3)
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 3, version, svc.uid())
    started = time.time() + 10

    class LateResponse:
        def query(self, phone, attempt_id):
            assert svc.tick(Fake(), now=started + 121) is False
            svc.action(task_id, user, 'retry', 0, 'MIAODAYUN', 3, version, svc.uid())
            assert svc.tick(Fake(), now=started + 122)
            return Outcome('RISK', 'OK', charge='billed')

    assert svc.tick(LateResponse(), now=started)
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert (svc.count_available(account), account.confirmed_count, account.reserved_count, account.uncertain_count) == (1, 2, 0, 0)
        assert session.scalar(select(PhoneNumber.status).where(PhoneNumber.task_id == task_id)) == 'NORMAL'
        attempts = session.scalars(select(PhoneAttempt).where(PhoneAttempt.task_id == task_id)).all()
        assert len(attempts) == 2 and all(item.state == 'billed' for item in attempts)
    assert svc.detail(task_id, user)['state'] == 'completed'


def test_miaodayun_late_conflict_after_manual_settlement_requires_review(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    version = enable_miaodayun(3, 3)
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 3, version, svc.uid())
    started = time.time() + 10

    class LateResponse:
        def query(self, phone, attempt_id):
            assert svc.tick(Fake(), now=started + 121) is False
            svc.settle_uncertain(attempt_id, {'configVersion': version, 'idempotencyKey': svc.uid(),
                'reason': '逐笔人工核对', 'evidence': '脱敏账单记录未发现消费', 'consumed': False}, user)
            return Outcome('NORMAL', 'OK', charge='billed')

    assert svc.tick(LateResponse(), now=started)
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert (svc.count_available(account), account.confirmed_count, account.reserved_count, account.uncertain_count) == (3, 0, 0, 0)
        assert account.provider_state == '暂不可用'
        assert session.scalar(select(PhoneCountLedger).where(PhoneCountLedger.event_type == 'LATE_EVIDENCE_REVIEW'))
        assert session.scalar(select(PhoneAttempt.state).where(PhoneAttempt.task_id == task_id)) == 'free'


def test_miaodayun_settings_cannot_clear_provider_failure_gate(user):
    version = enable_miaodayun(10, 10)
    with get_session_factory()() as session, session.begin():
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        account.provider_state, account.safe_reason = '暂不可用', '供应商鉴权或余额异常'
    svc.save_settings({'retentionDays': 30, 'providers': [{
        'provider': 'MIAODAYUN', 'enabled': True, 'billingMode': 'COUNT', 'unitCents': None,
        'limitCents': None, 'taskLimitCents': None, 'taskLimitCount': 10, 'qps': 1,
        'configVersion': version,
    }]}, user)
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert account.provider_state == '暂不可用'
        assert '供应商鉴权或余额异常' in svc.provider_blockers(account)


def test_expired_count_task_keeps_reconcilable_uncertain_ledger(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: provider == 'MIAODAYUN')
    version = enable_miaodayun(2, 2)
    task_id = svc.create(file_bytes([['房源','业主电话'],['A','13800000001']]), '次数.xlsx', svc.uid(), user)
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 2, version, svc.uid())
    drain(Fake({'13800000001': Outcome(reason='响应缺失，消费未知')}))
    with get_session_factory()() as session, session.begin():
        attempt_id = session.scalar(select(PhoneAttempt.id).where(PhoneAttempt.task_id == task_id))
        session.get(PhoneTask, task_id).expires_at = time.time() - 1
    svc.expire()
    with get_session_factory()() as session:
        assert session.get(PhoneAttempt, attempt_id) is None
        assert session.scalar(select(PhoneCountLedger).where(PhoneCountLedger.attempt_id == attempt_id))
    svc.settle_uncertain(attempt_id, {'configVersion': version, 'idempotencyKey': svc.uid(),
        'reason': '到期后核对', 'evidence': '供应商后台未发现对应消费', 'consumed': False}, user)
    view = svc.detail(task_id, user)
    assert view['expired'] and view['countUsage'] == {'confirmed': 0, 'reserved': 0, 'uncertain': 0, 'occupied': 0}
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert svc.count_available(account) == 2 and account.uncertain_count == 0


def test_expiry_preserves_live_count_lease_then_moves_stale_reservation_to_uncertain(user, monkeypatch):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    version = enable_miaodayun(2, 2)
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    attempt_id = svc.uid()
    with get_session_factory()() as session, session.begin():
        task = session.get(PhoneTask, task_id)
        task.state, task.expires_at = 'running', time.time() - 1
        number = session.scalar(select(PhoneNumber).where(PhoneNumber.task_id == task_id))
        number.status, number.active_attempt, number.lease_until = 'RUNNING', attempt_id, time.time() + 60
        session.add(PhoneAttempt(id=attempt_id, task_id=task_id, number_id=number.id,
                                 provider='MIAODAYUN', billing_mode='COUNT', reserved_count=1,
                                 reserved_cents=0, started_at=time.time() - 60))
        session.get(PhoneProviderAccount, 'MIAODAYUN').reserved_count = 1
    svc.expire()
    with get_session_factory()() as session, session.begin():
        assert not session.get(PhoneTask, task_id).expired
        assert session.get(PhoneAttempt, attempt_id).state == 'running'
        session.scalar(select(PhoneNumber).where(PhoneNumber.task_id == task_id)).lease_until = time.time() - 1
    svc.expire()
    svc.expire()
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        assert (svc.count_available(account), account.reserved_count, account.uncertain_count) == (1, 0, 1)
        assert session.get(PhoneAttempt, attempt_id) is None
        entries = session.scalars(select(PhoneCountLedger).where(
            PhoneCountLedger.attempt_id == attempt_id, PhoneCountLedger.event_type == 'LEASE_TO_UNCERTAIN')).all()
        assert len(entries) == 1
        assert session.get(PhoneTask, task_id).preview['finalCountUsage']['uncertain'] == 1
    svc.settle_uncertain(attempt_id, {'configVersion': version, 'idempotencyKey': svc.uid(),
        'reason': '到期后核对', 'evidence': '脱敏账单确认未消耗', 'consumed': False}, user)
    assert svc.detail(task_id, user)['countUsage']['occupied'] == 0


@pytest.mark.parametrize('manual_consumed', [None, False, True])
def test_late_count_response_after_privacy_cleanup_is_settled_once(user, monkeypatch, manual_consumed):
    monkeypatch.setattr(svc, 'production_ready', lambda provider: True)
    version = enable_miaodayun(3, 3)
    task_id = ready(user, [['房源', '业主电话'], ['A', '13800000001']])
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2], 'MIAODAYUN')
    svc.action(task_id, user, 'start', 0, 'MIAODAYUN', 3, version, svc.uid())
    attempt_ids = []

    class LateResponse:
        def query(self, phone, attempt_id):
            attempt_ids.append(attempt_id)
            with get_session_factory()() as session, session.begin():
                session.get(PhoneTask, task_id).expires_at = time.time() - 1
                session.scalar(select(PhoneNumber).where(PhoneNumber.task_id == task_id)).lease_until = time.time() - 1
            svc.expire()
            if manual_consumed is not None:
                svc.settle_uncertain(attempt_id, {'configVersion': version, 'idempotencyKey': svc.uid(),
                    'reason': '到期后人工核对', 'evidence': '脱敏逐笔账单记录', 'consumed': manual_consumed}, user)
            return Outcome('NORMAL', 'OK', charge='billed')

    assert svc.tick(LateResponse(), now=time.time() + 10)
    with get_session_factory()() as session, session.begin():
        svc.lock(session)
        account = svc.lock_provider(session, 'MIAODAYUN')
        task = session.get(PhoneTask, task_id)
        # Duplicate evidence cannot double-charge the retained ledger either.
        svc._settle_expired_count_response(session, account, task, attempt_ids[0], Outcome('NORMAL', 'OK', charge='billed'))
        assert task.expired and session.get(PhoneAttempt, attempt_ids[0]) is None
        confirmed = 0 if manual_consumed is False else 1
        assert (svc.count_available(account), account.confirmed_count, account.reserved_count, account.uncertain_count) == (3 - confirmed, confirmed, 0, 0)
        assert task.preview['finalCountUsage']['confirmed'] == confirmed
        reviews = session.scalars(select(PhoneCountLedger).where(PhoneCountLedger.event_type == 'LATE_EVIDENCE_REVIEW')).all()
        assert len(reviews) == (1 if manual_consumed is False else 0)


def test_http_requires_explicit_provider_and_blocks_unverified_miaodayun(user, monkeypatch):
    monkeypatch.setattr(svc, 'configured', lambda provider='ALIYUN': True)
    monkeypatch.setattr(svc, 'production_ready', lambda provider: False)
    with get_session_factory()() as session, session.begin():
        account = session.get(PhoneProviderAccount, 'MIAODAYUN')
        account.enabled, account.configured = True, True
        account.unit_cents, account.limit_cents, account.task_limit_cents, account.qps = 7, 1000, 1000, 10
    with TestClient(app) as client:
        client.post('/api/auth/login', json={'username':'admin','password':'test-admin-password'})
        uploaded = client.post('/api/phone-detection', files={'file':('房源.xlsx',file_bytes())}, data={'clientKey':svc.uid()})
        task_id = uploaded.json()['id']
        base = {'sheet':'出售','headerRow':1,'startRow':2,'endRow':5,'columns':[2,3]}
        assert client.post(f'/api/phone-detection/{task_id}/precheck', json=base).status_code == 422
        checked = client.post(f'/api/phone-detection/{task_id}/precheck', json={**base, 'provider':'MIAODAYUN'})
        assert checked.status_code == 200 and checked.json()['provider'] == 'MIAODAYUN'
        assert client.post(f'/api/phone-detection/{task_id}/action', json={'action':'start','budgetCents':14}).status_code == 422
        blocked = client.post(f'/api/phone-detection/{task_id}/action', json={
            'action':'start','budgetCents':0,'provider':'MIAODAYUN',
            'taskLimitCount':100,'configVersion':checked.json()['configVersionSnapshot'],'idempotencyKey':svc.uid()})
        assert blocked.status_code == 409 and '尚不可用' in blocked.json()['error']


def test_miaodayun_request_is_single_https_call_without_hidden_retry(monkeypatch):
    import json
    from backend.phone_provider import MiaodayunProvider
    for key, value in {'MIAODAYUN_APP_ID':'app-test','MIAODAYUN_APP_KEY':'key-test',
                       'MIAODAYUN_BASE_URL':'https://provider.invalid','MIAODAYUN_TIMEOUT_SECONDS':'9'}.items():
        monkeypatch.setenv(key, value)
    observed = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self, _limit): return b'{"code":0,"data":[{"phone":"13800000001","status":1}]}'
    class Opener:
        def open(self, request, timeout):
            observed.append((request, timeout))
            return Response()
    monkeypatch.setattr('urllib.request.build_opener', lambda *_: Opener())
    result = MiaodayunProvider().query('13800000001', 'attempt-safe-id')
    assert result.status == 'NORMAL' and len(observed) == 1
    request, timeout = observed[0]
    assert request.full_url == 'https://provider.invalid/api/open/blank/check' and timeout == 9
    assert request.headers['X-request-id'] == 'attempt-safe-id'
    assert json.loads(request.data) == {'appId':'app-test','signature':'key-test','phoneList':['13800000001']}


def test_expiry_removes_personal_data_and_files(user):
    task_id=ready(user)
    artifact=svc.export(task_id,user)
    with get_session_factory()() as s,s.begin():s.get(PhoneTask,task_id).expires_at=time.time()-1
    svc.expire()
    view=svc.detail(task_id,user)
    assert view['expired'] and view['name']=='已过期任务' and not view['preview'].get('sheets')
    with pytest.raises(HTTPException) as exc:svc.download(task_id,artifact['id'],user)
    assert exc.value.status_code==410
    with get_session_factory()() as s:
        assert not s.scalar(select(PhoneArtifact).where(PhoneArtifact.task_id==task_id))
        assert not s.scalar(select(PhoneNumber).where(PhoneNumber.task_id==task_id))


def test_http_flow_and_validation(user):
    with TestClient(app) as client:
        assert client.get('/api/phone-detection').status_code==401
        assert client.post('/api/auth/login',json={'username':'admin','password':'test-admin-password'}).status_code==200
        uploaded=client.post('/api/phone-detection',files={'file':('房源.xlsx',file_bytes())},data={'clientKey':svc.uid()})
        assert uploaded.status_code==200,uploaded.text
        task_id=uploaded.json()['id']
        checked=client.post(f'/api/phone-detection/{task_id}/precheck',json={'provider':'ALIYUN','sheet':'出售','headerRow':1,'startRow':2,'endRow':5,'columns':[2,3]})
        assert checked.status_code==200,checked.text
        assert client.post(f'/api/phone-detection/{task_id}/action',json={'action':'start','budgetCents':-1}).status_code==422
        assert client.post(f'/api/phone-detection/{task_id}/action',json={'action':'start','budgetCents':10,'provider':'ALIYUN'}).status_code==200
        drain(Fake())
        export=client.post(f'/api/phone-detection/{task_id}/export',json={})
        assert export.status_code==200
        assert client.get(export.json()['downloadUrl']).status_code==200
        assert client.get(f'/api/phone-detection/{task_id}/rows?status=garbage').status_code==400


@pytest.mark.parametrize('value', ['+86 138-0000-0001', '１３８０００００００１', '+1 415 555 0123', '138 0000 0001'])
def test_formatted_numbers_are_masked(value):
    output=tables.masked(value)
    assert '****' in output
    assert '0000' not in output


def test_report_source_uses_private_output_not_missing_local_file(user, monkeypatch):
    from backend import phone_api
    from backend.db import TaskReport
    from datetime import datetime, timezone
    payload=file_bytes([['房源','业主联系方式','未匹配原因'],['实际导出的一行','13800000001','保留']])
    class Storage:
        def iter_object(self,key):
            assert key=='original-report-private-output'
            yield payload
    monkeypatch.setattr(phone_api,'get_storage',lambda:Storage())
    with get_session_factory()() as s,s.begin():
        report=TaskReport(user_id=user.id,task_id=svc.uid(),kind='sale',original_name='原始100行.xlsx',
                         started_at=datetime.now(timezone.utc),completed_at=datetime.now(timezone.utc),input_rows=100,output_rows=1,
                         output_file='/deleted/temp.xlsx',output_object_key='original-report-private-output',report_json={})
        s.add(report);s.flush();report_id=report.id
    with TestClient(app) as client:
        client.post('/api/auth/login',json={'username':'admin','password':'test-admin-password'})
        response=client.post('/api/phone-detection/from-report',json={'reportId':report_id,'clientKey':svc.uid()})
        assert response.status_code==200,response.text
        view=response.json();assert view['sourceReportId']==report_id
        checked=client.post(f'/api/phone-detection/{view["id"]}/precheck',json={'provider':'ALIYUN','sheet':'出售','headerRow':1,'startRow':2,'endRow':2,'columns':[2]})
        assert checked.status_code==200
        assert checked.json()['preview']['rows']==1
        assert checked.json()['preview']['unique']==1
    with get_session_factory()() as s,s.begin():s.delete(s.get(TaskReport,report_id))


def test_http_other_user_cannot_access_files_settings_or_report(user):
    from backend.auth import create_session
    with get_session_factory()() as s,s.begin():
        normal=User(username='phone-user-'+svc.uid()[:12],password_hash='unused',name='隔离测试',role='user',must_change_password=False,is_active=True)
        s.add(normal);s.flush();normal_id=normal.id
    task_id=ready(user);artifact=svc.export(task_id,user)
    with TestClient(app) as client:
        client.cookies.set('cleaner_session',create_session(normal_id))
        for url in [f'/api/phone-detection/{task_id}',f'/api/phone-detection/{task_id}/rows',artifact['downloadUrl']]:
            assert client.get(url).status_code==404
        assert client.post(f'/api/phone-detection/{task_id}/clone',json={'clientKey':svc.uid()}).status_code==404
        assert client.post(f'/api/phone-detection/{task_id}/action',json={'action':'retry','budgetCents':50}).status_code==404
        assert client.put('/api/phone-detection/settings',json={'unitCents':5,'limitCents':100,'taskLimitCents':100,'qps':5,'retentionDays':30}).status_code==403
        assert not client.get('/api/phone-detection').json()['items']


def test_sdk_uses_hash_and_disables_implicit_retries(monkeypatch):
    import hashlib
    from backend.phone_provider import AliyunProvider
    import alibabacloud_dytnsapi20200217.client as sdk
    for key in ('ALIBABA_CLOUD_ACCESS_KEY_ID','ALIBABA_CLOUD_ACCESS_KEY_SECRET','ALIYUN_PHONE_AUTH_CODE'):
        monkeypatch.setenv(key,'test-only')
    observed=[]
    class Client:
        def __init__(self,config):
            assert config.endpoint=='dytnsapi.aliyuncs.com'
            assert config.retry_options.max_attempts==1
        def phone_number_status_for_public_with_options(self,request,runtime):
            assert request.input_number==hashlib.sha256(b'13800000001').hexdigest()
            assert request.mask=='SHA256'
            assert runtime.autoretry is False and runtime.max_attempts==1
            observed.append(request)
            return SimpleNamespace(body=SimpleNamespace(to_map=lambda:{'Code':'OK','Data':{'Status':'NORMAL'},'RequestId':'test-sdk'}))
    monkeypatch.setattr(sdk,'Client',Client)
    result=AliyunProvider().query('13800000001')
    assert result.status=='NORMAL' and len(observed)==1


def test_spa_refresh_does_not_swallow_api_or_asset_404(user, tmp_path):
    from backend.app import ApplicationStaticFiles
    from fastapi import FastAPI
    (tmp_path/'index.html').write_text('<html>phone-route-shell</html>')
    site=FastAPI();site.mount('/',ApplicationStaticFiles(directory=tmp_path,html=True))
    with TestClient(site) as client:
        assert client.get('/phone-detection?id=example').status_code==200
        assert client.get('/api/missing').status_code==404
        assert client.get('/assets/missing.js').status_code==404


def test_snapshot_does_not_change_after_retry(user):
    task_id=ready(user,[['房源','业主电话'],['A','13800000001']]);svc.action(task_id,user,'start',5)
    drain(Fake({'13800000001':Outcome(reason='结果未确认')}))
    original=svc.export(task_id,user);_,before=svc.download(task_id,original['id'],user)
    svc.action(task_id,user,'retry',10);drain(Fake())
    _,after=svc.download(task_id,original['id'],user)
    assert before==after
    assert load_workbook(io.BytesIO(before)).active['C2'].value=='检测失败'
    assert svc.detail(task_id,user)['counts']=={'NORMAL':1}


def test_private_artifact_cleanup_only_deletes_module_copies(user, monkeypatch):
    objects={'original-report':b'untouched'}
    class Store:
        def upload_file(self,path,key):objects[key]=path.read_bytes()
        def iter_object(self,key):yield objects[key]
        def delete_object(self,key):objects.pop(key,None)
    monkeypatch.setattr(svc,'get_storage',lambda:Store())
    task_id=ready(user)
    artifact=svc.export(task_id,user)
    assert svc.download(task_id,artifact['id'],user)[1]
    with get_session_factory()() as s,s.begin():s.get(PhoneTask,task_id).expires_at=time.time()-1
    svc.expire()
    assert objects=={'original-report':b'untouched'}


def test_global_budget_is_reserved_atomically_across_tasks(user):
    ids=[ready(user,[['房源','业主电话'],['A',phone]]) for phone in ('13800000001','13800000002')]
    with get_session_factory()() as s,s.begin():s.get(PhoneProviderAccount,'ALIYUN').limit_cents=5
    for task_id in ids:svc.action(task_id,user,'start',5)
    fake=Fake()
    with ThreadPoolExecutor(2) as pool:list(pool.map(lambda _:svc.tick(fake,now=time.time()+10),range(2)))
    drain(fake)
    assert len(fake.calls)==1
    assert sorted(svc.detail(id_,user)['state'] for id_ in ids)==['completed','paused']
    with get_session_factory()() as s:assert s.get(PhoneProviderAccount,'ALIYUN').used_cents==5


def test_rate_limit_is_shared_and_selected_columns_only(user):
    task_id=ready(user,[['房源','业主电话','经纪人电话'],['A','13800000001','13900000000'],['B','13800000002','13900000000']])
    svc.action(task_id,user,'start',10)
    with get_session_factory()() as s,s.begin():s.get(PhoneProviderAccount,'ALIYUN').qps=5
    fake=Fake();now=time.time()+10
    assert svc.tick(fake,now=now)
    assert not svc.tick(fake,now=now+.1)
    assert svc.tick(fake,now=now+.21)
    assert sorted(fake.calls)==['13800000001','13800000002']


def test_limits_and_csv_are_checked_before_any_call(user):
    with pytest.raises(ValueError):svc.create(b'X'*(tables.MAX_BYTES+1),'too-big.csv',svc.uid(),user)
    csv_data='房源,业主电话\n测试,=1+1\n空白,\n'.encode('utf-8-sig')
    task_id=svc.create(csv_data,'模拟.csv',svc.uid(),user)
    svc.configure_task(task_id,user,'Sheet',1,2,3,[2])
    assert svc.detail(task_id,user)['preview']['unique']==0
    artifact=svc.export(task_id,user);_,data=svc.download(task_id,artifact['id'],user)
    wb=load_workbook(io.BytesIO(data));assert wb.active['B2'].value=='=1+1' and wb.active['B2'].data_type=='s'


def test_csv_rejects_excel_cell_truncation(user):
    with pytest.raises(ValueError, match='Excel 文本上限'):
        svc.create(('标题\n'+('x'*32768)).encode(), 'long.csv', svc.uid(), user)


def test_three_sheet_export_partitions_complete_rows_and_keeps_order(user):
    rows = [['房源编号','业主联系方式','未匹配原因'],
            ['重复编号','13800000001','栋座未匹配'],
            ['重复编号','13800000001 / 13800000002','原始原因'],
            ['停机','13800000003',''], ['未知','13800000004',''],
            ['空白',None,''], ['脱敏','138****0001',''],
            ['多号正常','13800000001 / 13800000005','']]
    task_id=ready(user,rows)
    # A progress snapshot must never place an unqueried phone into the normal sheet.
    artifact=svc.export(task_id,user);_,data=svc.download(task_id,artifact['id'],user)
    wb=load_workbook(io.BytesIO(data))
    assert wb['号码正常'].max_row==1 and wb['号码异常'].max_row==8
    svc.action(task_id,user,'start',25)
    drain(Fake({'13800000002':Outcome('NOT_EXIST','OK',charge='billed'),
                '13800000003':Outcome('SHUTDOWN','OK',charge='billed'),
                '13800000004':Outcome('UNKNOWN','OK',charge='free')}))
    artifact=svc.export(task_id,user);_,data=svc.download(task_id,artifact['id'],user)
    wb=load_workbook(io.BytesIO(data))
    assert wb.sheetnames==['出售','号码异常','号码正常']
    main=wb.active
    assert main.max_row==8
    assert [r[0] for r in wb['号码正常'].iter_rows(min_row=2,values_only=True)]==['重复编号','多号正常']
    assert [r[0] for r in wb['号码异常'].iter_rows(min_row=2,values_only=True)]==['重复编号','停机','未知','空白','脱敏']
    for sheet in wb:
        assert sheet.max_column==4 and sheet.cell(1,4).value=='号码状态'
        assert sheet.cell(1,4).comment and '待复核' in sheet.cell(1,4).comment.text
    assert list(wb['号码正常'].values)[1:]==[list(main.values)[i] for i in (1,7)]
    assert list(wb['号码异常'].values)[1:]==[list(main.values)[i] for i in (2,3,4,5,6)]
    assert wb['号码异常']['C2'].value=='原始原因'
    assert wb['号码异常']['D3'].value=='停机'
    assert wb['号码异常']['D4'].value=='未知'


@pytest.mark.parametrize('first,second,expected_normal', [
    ('NORMAL', 'MISSING', True),
    ('MISSING', 'NORMAL', True),
    ('NORMAL', 'NORMAL', True),
    ('MISSING', 'MISSING', False),
    *[('NORMAL', status, False) for status in (
        'NOT_EXIST', 'SHUTDOWN', 'POWER_OFF', 'SUSPECTED_POWER_OFF', 'BUSY',
        'SILENT', 'RISK', 'SUSPECTED_EMPTY', 'UNKNOWN', 'FAILED', 'PENDING', 'RUNNING', 'INVALID', 'INCOMPLETE', 'UNSUPPORTED',
    )],
])
def test_export_ignores_only_missing_phones(user, first, second, expected_normal):
    phones = ['13800000001', '13800000002']
    values = [None if status == 'MISSING' else phone for phone, status in zip(phones, (first, second))]
    source = file_bytes([['房源编号', '业主电话1', '业主电话2'], ['A', *values]])
    task_id = svc.create(source, '房源.xlsx', svc.uid(), user)
    svc.configure_task(task_id, user, '出售', 1, 2, 2, [2, 3])
    with get_session_factory()() as session, session.begin():
        for number in session.scalars(select(PhoneNumber).where(PhoneNumber.task_id == task_id)):
            number.status = dict(zip(phones, (first, second)))[number.phone]
    artifact = svc.export(task_id, user)
    _, data = svc.download(task_id, artifact['id'], user)
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ['出售', '号码异常', '号码正常']
    assert wb['号码正常'].max_row == (2 if expected_normal else 1)
    assert wb['号码异常'].max_row == (1 if expected_normal else 2)
    target = wb['号码正常' if expected_normal else '号码异常']
    assert list(target.values)[1] == list(wb['出售'].values)[1]
    assert [wb['出售'].cell(2, col).value for col in (2, 3)] == values
    if 'MISSING' in (first, second):
        assert '未填写' in target['D2'].value
    with get_session_factory()() as session:
        saved = session.get(PhoneArtifact, artifact['id'])
        assert saved.snapshot['正常房源行数'] == int(expected_normal)
        assert saved.snapshot['异常及待复核房源行数'] == int(not expected_normal)
        assert '忽略未填写的电话' in saved.snapshot['说明']
        assert not session.scalars(select(PhoneAttempt).where(PhoneAttempt.task_id == task_id)).all()


def test_three_sheet_reserved_names_custom_header_range_and_formula_snapshot():
    wb=Workbook();ws=wb.active;ws.title='号码异常';ws.append(['说明'])
    ws.append(['房源','业主电话','金额'])
    ws.append(['A','13800000001','=其他!A1'])
    ws.append(['B','13800000002',10])
    other=wb.create_sheet('其他');other['A1']=9
    original=io.BytesIO();wb.save(original)
    data=tables.write_result(original.getvalue(),'test.xlsx','号码异常',2,{3:'正常'}, {'说明':'测试'}, {3})
    result=load_workbook(io.BytesIO(data))
    assert result.sheetnames==['房源数据','号码异常','号码正常']
    assert result.active.max_row==4 and result.active['D4'].value is None
    assert result['号码异常'].max_row==1
    assert result['号码正常'].max_row==2
    assert result['号码正常']['A1'].value=='房源'
    assert result['号码正常']['C2'].value=='=其他!A1'
    assert result['号码正常']['C2'].data_type=='s'
    assert load_workbook(io.BytesIO(original.getvalue())).sheetnames==['号码异常','其他']
