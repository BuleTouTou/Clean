import io
import json
import uuid
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace
import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from backend import core, role_service as service
from backend.app import app
from backend.auth import ensure_admin
from backend.db import get_session_factory, get_engine, User
from backend.role_engine import analyze, identity
from backend.role_models import RoleUpload, RoleVersion
from backend.tests.test_review_navigation import prepare_review

HEADERS=['房源编号','小区','总价(万)','录入人','录入人工号','录入部门','录入部门代码','维护人','维护人工号','维护部门','维护部门代码']
def person(name='在册甲',sid='12345',dept='总公司门店A'):
    p={'name':name,'id':sid,'dept':dept,'row':2,'sheet':'员工'};p['key']=identity(p);return p

def source(rows=None):
    rows=rows or [{'_row':2,'房源编号':'房1','小区':'楼盘甲','录入人':'未在册','维护人':'未在册'}, {'_row':3,'房源编号':'房2','小区':'楼盘乙','录入人':'未在册','录入人工号':'旧工号','录入部门':'旧部门','录入部门代码':'旧代码'}]
    task={'id':uuid.uuid4().hex,'kind':'sale','sheet':'房源','rows':rows,'mapping':{h:h for h in HEADERS},'user_id':1,'username':'admin'}
    task['role_source']=deepcopy(task);task['role_source']['headers']=HEADERS;task['last_export']={'synthetic':True}
    return task

def state(staff=None,codes=None):
    return {'revision':1,'analysisVersion':1,'data':{'roster':staff or [person()],'departments':codes if codes is not None else {'总公司门店A':['000A']},'rosterFile':{'name':'花名册.xlsx'},'departmentsFile':{'name':'代码.xlsx'},'assignments':{},'aliases':{},'files':{}},'assignments':{}}

def workbook(headers,rows,sheet='员工'):
    wb=openpyxl.Workbook();ws=wb.active;ws.title=sheet;ws.append(headers)
    for row in rows:ws.append(row)
    payload=io.BytesIO();wb.save(payload);return payload.getvalue()

def user():
    ensure_admin()
    with get_session_factory()() as session:
        u=session.scalar(select(User).where(User.username=="admin"))
        return SimpleNamespace(id=u.id,name=u.name)

def import_files(u):
    group=service.create_group(u,'测试组'+uuid.uuid4().hex,'公司甲')
    f=workbook(['员工','工号','层级一','层级二','电话','身份证'],[['在册甲','12345','总部','总公司门店A','隐私电话','隐私证件'],['同名','00123','总部','门店B','隐私','隐私'],['同名','67890','总部','门店C','隐私','隐私'],['在册甲','12345','总部','总公司门店A','隐私','隐私']])
    upload=service.upload(u.id,'roster','花名册.xlsx',f);key=uuid.uuid4().hex
    group=service.commit_upload(group['id'],upload['id'],group['revision'],'员工',1,{'name':'员工','id':'工号','level1':'层级一','level2':'层级二'},key,u)
    codes=service.upload(u.id,'departments','代码.xlsx',workbook(['部门','部门代码'],[['总公司门店A','000A'],['门店B','B'],['门店C','C']]))
    group=service.commit_upload(group['id'],codes['id'],group['revision'],'员工',1,{'dept':'部门','code':'部门代码'},uuid.uuid4().hex,u)
    return group,upload,key

def test_automatic_completion_blank_and_numeric_ids():
    rows=[{'_row':2,'录入人':'在册甲'},{'_row':3,'录入人':'   ','录入人工号':'999','录入部门':'旧部门'}, {'_row':4,'录入人':'前零'}, {'_row':5,'录入人':'超长'}]
    result=analyze(source(rows),HEADERS,state([person(),person('前零','00123'),person('超长','1234567890123456')]))
    e=[r for r in result['records'] if r['role']=='录入']
    assert e[0]['final']=={'name':'在册甲','id':12345,'dept':'总公司门店A','code':'000A'}
    assert all(v is None for v in e[1]['final'].values())
    assert e[2]['final']['id']=='00123' and e[3]['final']['id']=='1234567890123456'
    assert result['counts']['blank']==5 and result['counts']['pending']==0

def test_one_name_replacement_all_projects_roles_and_nonrecursive():
    task=source();s=state();s['assignments']['["未在册",""]']={**person(),'active':True}
    s['data']['assignments']['在册甲']={**person('别的人','987'),'active':True}
    a=analyze(task,HEADERS,s);named=[r for r in a['records'] if r['original']['name']]
    assert len(named)==3 and all(r['final']['id']==12345 for r in named)
    assert all(r['final']['dept']=='总公司门店A' for r in named)
    assert a['counts']['replaced']==3 and a['counts']['affectedHouses']==2
    assert a['groups'][0]['houseCount']==2 and a['groups'][0]['positions']==3
    assert analyze(task,HEADERS,s)==a
    s['data']['roster'].append(person('最终人','789'));s['data']['aliases']['在册甲']={**person('最终人','789'),'active':True}
    assert all(r['final']['name']=='最终人' for r in analyze(task,HEADERS,s)['records'] if r['original']['name'])

def test_duplicate_names_source_identity_scopes_and_source_conflict():
    s=state([person('同名','111','门店一'),person('同名','222','门店二')],{'门店一':['A'],'门店二':['B']})
    task=source([{'_row':2,'录入人':'同名'},{'_row':3,'录入人':'同名','录入人工号':'111'},{'_row':4,'录入人':'同名','录入人工号':'222'}])
    a=analyze(task,HEADERS,s);assert len(a['groups'])==3 and all(g['identityConflict'] for g in a['groups']);assert a['counts']['pending']==1
    s['assignments']['["同名","111"]']={**person('同名','222','门店二'),'active':True}
    r=[r for r in analyze(task,HEADERS,s)['records'] if r['role']=='录入']
    assert r[0]['final']['id'] is None and r[1]['final']['id']==222 and r[2]['final']['id']==222
    task=source([{'_row':2,'录入人':'在册甲','录入人工号':'12345','录入部门':'错误部门','录入部门代码':'错'}]);r=analyze(task,HEADERS,state())['records'][0]
    assert r['status']=='自动补全' and r['final']['dept']=='总公司门店A'
    assert r['final']['code']=='000A' and not r['issues']

def test_missing_codes_roster_and_numeric_zero():
    task=source([{'_row':2,'录入人':'在册甲'}]);r=analyze(task,HEADERS,state(codes={}))['records'][0]
    assert r['final']['id']==12345 and r['final']['dept']=='总公司门店A' and r['final']['code'] is None
    assert r['issues']==['部门代码缺失或不唯一'];assert analyze(task,HEADERS)['counts']['pending']==1
    task=source([{'_row':2,'录入人':'完整','录入人工号':'0','录入部门':'门店','录入部门代码':'0'}])
    assert analyze(task,HEADERS)['counts']['pending']==0 and analyze(task,HEADERS)['records'][0]['final']['id']=='0'

def test_import_versions_privacy_deduplication_restart_and_receipts():
    u=user();group,upload,key=import_files(u)
    assert group['counts']['people']==3 and group['counts']['duplicateNames']==1 and group['data']['roster'][0]['dept']=='总公司门店A'
    assert '隐私电话' not in str(group) and '隐私证件' not in str(group)
    with get_session_factory()() as session:
        assert session.get(RoleUpload,upload['id']).data is None
        assert len(list(session.scalars(select(RoleVersion).where(RoleVersion.group_id==group['id']))))==3
    old=service.commit_upload(group['id'],upload['id'],1,'员工',1,{'name':'员工','id':'工号','level1':'层级一','level2':'层级二'},key,u);assert old['revision']==2
    get_engine().dispose();assert service.get_group(group['id'],u.id)['revision']==3
    with pytest.raises(service.RoleError,match='不存在'):service.get_group(group['id'],-1)
    with pytest.raises(service.RoleError,match='请求标识'):service.commit_upload(group['id'],upload['id'],2,'员工',1,{},key,u)

def test_parser_custom_headers_formula_merge_and_department_conflicts():
    f=workbook(['人','号','部门','代码'],[['甲','001','精确门店','A'],['乙','002','精确门店','B']],'实际表')
    persons,codes=service.parse(f,'实际表',1,{'name':'人','id':'号','dept':'部门','code':'代码'},'roster');assert persons[0]['id']=='001' and codes['精确门店']==['A','B']
    with pytest.raises(service.RoleError,match='公式'):service.parse(workbook(['员工','工号','部门'],[['甲','=1+1','门店']]),'员工',1,{'name':'员工','id':'工号','dept':'部门'},'roster')
    wb=openpyxl.load_workbook(io.BytesIO(f));wb['实际表'].merge_cells('A2:A3');payload=io.BytesIO();wb.save(payload)
    with pytest.raises(service.RoleError,match='合并'):service.parse(payload.getvalue(),'实际表',1,{'name':'人','id':'号','dept':'部门'},'roster')

def test_task_once_reuse_scope_versions_invalid_target_and_task_local():
    u=user();g,_,_=import_files(u);task=source();task['user_id']=u.id
    r=service.analyze_task(task,u,g['id'],g['revision']);key='["未在册",""]';target=g['data']['roster'][0]['key'];request=uuid.uuid4().hex
    r=service.replace_task(task,u,key,target,r['analysisVersion'],g['revision'],True,request);assert r['counts']['pending']==0 and r['affectedPositions']==3
    assert service.replace_task(task,u,key,target,1,g['revision'],True,request)==r
    other=source();assert service.analyze_task(other,u,g['id'])['counts']['pending']==0
    isolated=service.create_group(u,'其他公司','其他公司');assert service.analyze_task(source(),u,isolated['id'])['counts']['pending']==2
    upload=service.upload(u.id,'roster','更新.xlsx',workbook(['员工','工号','部门'],[['在册甲','98765','总公司门店A']]))
    latest=service.commit_upload(g['id'],upload['id'],r['revision'],'员工',1,{'name':'员工','id':'工号','dept':'部门'},uuid.uuid4().hex,u)
    assert task['role_state']['revision']<latest['revision'] and other['role_state']['revision']<latest['revision']
    assert service.analyze_task(source(),u,g['id'])['counts']['pending']==3
    old=deepcopy(task['role_analysis']['counts'])
    with pytest.raises(service.RoleError,match='已更新'):service.replace_task(task,u,key,target,task['role_state']['analysisVersion'],task['role_state']['revision'],True,uuid.uuid4().hex)
    assert task['role_analysis']['counts']==old
    local=source();r=service.analyze_task(local,u,g['id']);before=service.get_group(g['id'],u.id)['revision']
    service.replace_task(local,u,key,latest['data']['roster'][0]['key'],r['analysisVersion'],r['revision'],False,uuid.uuid4().hex)
    assert service.get_group(g['id'],u.id)['revision']==before

@pytest.mark.parametrize('kind',['sale','rent'])
def test_actual_excel_export_checkfile_other_exceptions_and_numeric_formats(monkeypatch,tmp_path,kind):
    u=user();g,_,_=import_files(u)
    with TestClient(app) as client:
        tid,_,_,selected,methods,_=prepare_review(client,monkeypatch);client.post("/api/review",json={"taskId":tid,"selected":selected,"selectionMethods":methods});task=core.TASKS[tid];task['kind']=kind
        info=core.template_info('sale');wb=openpyxl.Workbook();ws=wb.active;ws.title='房源'
        extra=['录入人','录入人工号','录入部门','录入部门代码','维护人','维护人工号','维护部门','维护部门代码']
        headers=list(dict.fromkeys(info['headers']+extra+(['月租金'] if kind=='rent' else [])));ws.append(headers);ws.append([None]*len(headers));path=tmp_path/'模板.xlsx';wb.save(path)
        monkeypatch.setattr(core,'template_info',lambda _:{'path':path,'headers':headers,'signature':task['template_signature']})
        task['mapping'].update({h:h for h in extra});task['mapping']['房源编号']='房源编号'
        for i,row in enumerate(task['rows']):row.update({'房源编号':str(i+1),'录入人':'未在册','维护人':'同名','维护人工号':'00123'})
        assert client.post(f'/api/tasks/{tid}/roles/analyze',json={'groupId':g['id']}).status_code==409
        baseline=client.post('/api/export',json={'taskId':tid}).json()
        original_bytes=client.get(baseline['downloadUrl']).content
        baseline_book=openpyxl.load_workbook(io.BytesIO(original_bytes))['房源']
        assert baseline_book.cell(2,headers.index('录入人')+1).value=='未在册'
        assert not baseline.get('roleDownloadUrl')
        service.analyze_task(task,u,g['id']);assert client.get(f'/api/tasks/{tid}/roles').status_code==200
        body={'groupKey':'["未在册",""]','targetKey':g['data']['roster'][0]['key'],'analysisVersion':1,'revision':g['revision'],'persist':True,'requestKey':uuid.uuid4().hex}
        assert client.post(f'/api/tasks/{tid}/roles/replace',json=body).status_code==200
        assert client.post(f'/api/tasks/{tid}/roles/replace',json=body).status_code==200
        export_body={'analysisVersion':task['role_state']['analysisVersion'],'cleanOnly':False,'requestKey':uuid.uuid4().hex}
        response=client.post(f'/api/tasks/{tid}/roles/export',json=export_body)
        assert response.status_code==200,response.text
        r=response.json();assert r.get('roleDownloadUrl') and r['report']['最终输出记录数']==4
        assert client.post(f'/api/tasks/{tid}/roles/export',json=export_body).json()==r
        assert client.get(baseline['downloadUrl']).content==original_bytes
        assert task['last_export']==baseline
        assert r['downloadUrl']!=baseline['downloadUrl']
        out=openpyxl.load_workbook(io.BytesIO(client.get(r['downloadUrl']).content))['房源'];h=[c.value for c in out[1]]
        for row in out.iter_rows(min_row=2):
            assert row[h.index('录入人')].value=='在册甲'
            c=row[h.index('录入人工号')];assert c.value==12345 and c.data_type=='n' and c.number_format=='0'
            c=row[h.index('维护人工号')];assert c.value=='00123' and c.number_format=='@'
        assert any('栋座' in (row[h.index('未匹配原因')].value or '') for row in out.iter_rows(min_row=2))
        if kind=='rent':assert all('完全缺失月租金' in row[h.index('未匹配原因')].value for row in out.iter_rows(min_row=2))
        response=client.get(r['roleDownloadUrl']);assert response.status_code==200;check=openpyxl.load_workbook(io.BytesIO(response.content)).active;ch=[c.value for c in check[1]]
        assert check.max_row>4 and not {'电话','身份证'} & set(ch)
        assert all(row[ch.index('是否导出')].value=='是' for row in check.iter_rows(min_row=2))
        # Every non-role business field and its style remains identical to the
        # completed result; only roles and the appended reasons can change.
        role_columns={headers.index(v)+1 for v in extra}
        for ri in range(2,out.max_row+1):
            for ci in range(1,out.max_column+1):
                if ci not in role_columns and h[ci-1]!='未匹配原因':
                    assert out.cell(ri,ci).value==baseline_book.cell(ri,ci).value
                    assert out.cell(ri,ci).number_format==baseline_book.cell(ri,ci).number_format
        filtered=client.post(f'/api/tasks/{tid}/roles/export',json={**export_body,'cleanOnly':True,'requestKey':uuid.uuid4().hex}).json()
        count=filtered['report']['最终输出记录数']
        if kind=='rent':assert count==0
        check=openpyxl.load_workbook(io.BytesIO(client.get(filtered['roleDownloadUrl']).content)).active
        assert sum(row[ch.index('是否导出')].value=='是' for row in check.iter_rows(min_row=2))==count*len({r['role'] for r in task['role_analysis']['records']})
        assert client.get(baseline['downloadUrl']).content==original_bytes
        assert client.post(f'/api/tasks/{tid}/roles/replace',json=body).status_code==200
        task['user_id']=-1;assert client.get(f'/api/tasks/{tid}/roles').status_code==404

def test_role_api_auth_upload_and_invalid_files(monkeypatch):
    with TestClient(app) as client:
        assert client.get('/api/personnel/groups').status_code==401
        from backend.tests.test_upload_reliability import login_task
        login_task(client);g=client.post('/api/personnel/groups',json={'name':'API组','source':'公司API'}).json()
        f=workbook(['姓名','工号','部门'],[['甲','123','部门']]);upload=client.post('/api/personnel/uploads/roster',files={'file':('人员.xlsx',f)}).json()
        body={'uploadId':upload['id'],'revision':1,'sheet':'员工','headerRow':1,'mapping':{'name':'姓名','id':'工号','dept':'部门'},'requestKey':uuid.uuid4().hex}
        assert client.post(f"/api/personnel/groups/{g['id']}/imports",json=body).status_code==200
        assert client.post(f"/api/personnel/groups/{g['id']}/imports",json=body).status_code==200
        assert client.get(f"/api/personnel/groups/{g['id']}/staff?q=甲").json()['total']==1
        assert client.post('/api/personnel/uploads/roster',files={'file':('fake.xls',f)}).status_code==400
        assert client.post('/api/personnel/uploads/roster',files={'file':('fake.xlsx',b'bad')}).status_code==400

def test_current_roster_persists_until_successful_replacement():
    u=user();g,_,_=import_files(u)
    assert service.current_group(u)['id']==g['id']
    get_engine().dispose()
    assert service.current_group(u)['data']['roster']==g['data']['roster']
    invalid=service.upload(u.id,'roster','错误.xlsx',workbook(['姓名','工号','部门'],[['新员工','=1+1','门店']]))
    with pytest.raises(service.RoleError,match='公式'):
        service.commit_upload(g['id'],invalid['id'],g['revision'],'员工',1,{'name':'姓名','id':'工号','dept':'部门'},uuid.uuid4().hex,u)
    assert service.current_group(u)['revision']==g['revision']
    updated=service.upload(u.id,'roster','新花名册.xlsx',workbook(['姓名','工号','部门','代码'],[['新员工','24680','新门店','N']]))
    saved=service.commit_upload(g['id'],updated['id'],g['revision'],'员工',1,{'name':'姓名','id':'工号','dept':'部门','code':'代码'},uuid.uuid4().hex,u)
    get_engine().dispose();current=service.current_group(u)
    assert current['id']==g['id'] and current['revision']==saved['revision']
    assert [p['name'] for p in current['data']['roster']]==['新员工']
    assert service.find_staff(g['id'],u.id,'在册甲')['total']==0
    assert service.find_staff(g['id'],u.id,'在册甲',g['revision'])['total']==1

def test_role_output_reads_private_storage_and_keeps_baseline_immutable(monkeypatch):
    from backend import storage as storage_module
    from backend.db import get_report
    u=user();g,_,_=import_files(u);task=source();task['user_id']=u.id
    task['role_source']['headers']=HEADERS+['未匹配原因']
    task['role_source']['mapping']['未匹配原因']='未匹配原因'
    rows=task['role_source']['rows'];rows[1]['未匹配原因']='录入人：姓名未在花名册找到；楼盘无法确认'
    payload=workbook(task['role_source']['headers'],[[r.get(h) for h in task['role_source']['headers']] for r in rows],'房源')
    objects={'private/original.xlsx':payload}
    class Storage:
        def iter_object(self,key):yield objects[key]
        def upload_file(self,path,key):
            objects[key]=path.read_bytes();return {'objectKey':key,'url':'private://'+key}
    monkeypatch.setattr(storage_module,'get_storage',lambda:Storage())
    task['last_export']={'ossObjectKey':'private/original.xlsx','downloadUrl':'/api/reports/fixture/download','report':{'原始记录数':2,'最终输出记录数':2,'任务开始时间':service.now()}}
    r=service.analyze_task(task,u,g['id'])
    service.replace_task(task,u,'["未在册",""]',g['data']['roster'][0]['key'],r['analysisVersion'],r['revision'],True,uuid.uuid4().hex)
    export=service.export_roles(task,task['role_state']['analysisVersion'],False,uuid.uuid4().hex)
    assert objects['private/original.xlsx']==payload and len(objects)==3
    assert export['file'] is None and not (core.OUTPUTS/task['id']/'roles'/export['ossObjectKey'].split('/')[-2]).exists()
    assert '/users/admin/' in export['ossObjectKey'] and '/roles/' in export['ossObjectKey']
    output=openpyxl.load_workbook(io.BytesIO(objects[export['ossObjectKey']]))['房源']
    assert output.cell(2,HEADERS.index('录入人工号')+1).value==12345
    assert output.cell(3,len(HEADERS)+1).value=='楼盘无法确认'
    report=get_report(int(export['downloadUrl'].split('/')[3]),u.id)
    assert report['report']['角色核对文件']['objectKey'] in objects

@pytest.mark.parametrize('units',[False,True])
def test_roles_follow_manual_review_before_first_export(monkeypatch,tmp_path,units):
    from backend.db import TaskReport
    from sqlalchemy import func
    u=user()
    unknown='未在册-'+uuid.uuid4().hex[:8]
    g=service.current_group(u)
    uploaded=service.upload(u.id,'roster','姓名匹配.xlsx',workbook(['姓名','工号','部门','代码'],[['在册甲','12345','门店甲','D001'],['在册乙','00123','门店乙','D002']]))
    g=service.commit_upload(g['id'],uploaded['id'],g['revision'],'员工',1,{'name':'姓名','id':'工号','dept':'部门','code':'代码'},uuid.uuid4().hex,u)
    with TestClient(app) as client:
        tid,_,_,selected,methods,_=prepare_review(client,monkeypatch)
        client.post('/api/review',json={'taskId':tid,'selected':selected,'selectionMethods':methods})
        task=core.TASKS[tid]
        # Keep this test independent from version defaults and dictionary coverage.
        task.pop('unit_rules_version',None)
        extra=['录入人','录入人工号','录入部门','录入部门代码','维护人','维护人工号','维护部门','维护部门代码']
        info=core.template_info('sale');headers=list(dict.fromkeys(info['headers']+extra))
        wb=openpyxl.Workbook();wb.active.title='房源';wb.active.append(headers);wb.active.append([None]*len(headers));template=tmp_path/'模板.xlsx';wb.save(template)
        monkeypatch.setattr(core,'template_info',lambda _:{'path':template,'headers':headers,'signature':task['template_signature']})
        task['mapping'].update({h:h for h in extra});task['mapping']['房源编号']='房源编号'
        for i,row in enumerate(task['rows']):row.update({'房源编号':str(i+1),'录入人':unknown,'维护人':'在册乙'})
        assert client.post(f'/api/tasks/{tid}/roles/prepare').status_code==409
        client.post('/api/building-review',json={'taskId':tid,'selected':selected,'selectionMethods':methods})
        reviews=task['building_reviews']
        confirmed=client.post('/api/building-confirm',json={'taskId':tid,'selected':{r['key']:'' for r in reviews},'buildingSelectionKinds':{r['key']:'unmatched' for r in reviews},'persistRules':False})
        assert confirmed.status_code==200,confirmed.text
        if units:
            from backend import unit_service,unit_rules
            task['unit_rules_version']=unit_rules.VERSION
            assert client.post(f'/api/tasks/{tid}/roles/prepare').status_code==409
            unit_service.analyze(task)
        source_file=Path(task['path']);source_bytes=source_file.read_bytes()
        with get_session_factory()() as session:before=session.scalar(select(func.count()).select_from(TaskReport))
        r=client.post(f'/api/tasks/{tid}/roles/prepare');assert r.status_code==200,r.text;r=r.json()
        assert r['counts']['completed']==len(task['rows']) and r['counts']['unassignedNames']==1
        assert 'last_export' not in task and source_file.read_bytes()==source_bytes
        with get_session_factory()() as session:assert session.scalar(select(func.count()).select_from(TaskReport))==before
        assert not (core.OUTPUTS/tid).exists()
        body={'analysisVersion':r['analysisVersion'],'cleanOnly':False,'requestKey':uuid.uuid4().hex}
        assert client.post(f'/api/tasks/{tid}/roles/export',json=body).status_code==409
        prepared_book=task['role_prepared']['book'];original=openpyxl.load_workbook(io.BytesIO(prepared_book))['房源']
        chosen=next(p for p in g['data']['roster'] if p['name']=='在册甲')
        response=client.post(f'/api/tasks/{tid}/roles/replace',json={'groupKey':json.dumps([unknown,''],ensure_ascii=False,separators=(',',':')),'targetKey':chosen['key'],'analysisVersion':r['analysisVersion'],'revision':r['revision'],'persist':True,'requestKey':uuid.uuid4().hex})
        assert response.status_code==200,response.text;replaced=response.json()
        assert replaced['affectedPositions']==len(task['rows']) and replaced['counts']['unassignedNames']==0
        response=client.post(f'/api/tasks/{tid}/roles/export',json={**body,'analysisVersion':replaced['analysisVersion']})
        assert response.status_code==200,response.text;exported=response.json()
        out=openpyxl.load_workbook(io.BytesIO(client.get(exported['downloadUrl']).content))['房源']
        for row in out.iter_rows(min_row=2):
            assert row[headers.index('录入人')].value=='在册甲'
            assert row[headers.index('录入人工号')].value==12345
            assert row[headers.index('录入部门')].value=='门店甲'
            assert row[headers.index('录入部门代码')].value=='D001'
            assert row[headers.index('维护人工号')].value=='00123'
        for ri in range(2,out.max_row+1):
            for ci,h in enumerate([c.value for c in out[1]],1):
                if h not in extra and h!='未匹配原因':assert out.cell(ri,ci).value==original.cell(ri,ci).value
        assert task['role_prepared']['book']==prepared_book and source_file.read_bytes()==source_bytes
        restored=client.get(f'/api/tasks/{tid}/building-review').json()
        assert restored['roleExport']['downloadUrl']==exported['downloadUrl'] and restored['roleReady']
        assert client.get(exported['roleDownloadUrl']).status_code==200


def test_review_changes_invalidate_personnel_snapshot():
    from backend import unit_service,mapping_jobs
    task={'manual_review_complete':True,'role_prepared':{'book':b'old'},'role_source':{},'role_analysis':{},'role_state':{},'role_export':{},'role_receipts':{}}
    unit_service.invalidate(task)
    assert 'role_prepared' not in task and 'role_state' not in task
    assert task['manual_review_complete']
    task.update(role_prepared={'book':b'old'},manual_review_complete=True)
    mapping_jobs.invalidate(task)
    assert 'role_prepared' not in task and 'manual_review_complete' not in task
