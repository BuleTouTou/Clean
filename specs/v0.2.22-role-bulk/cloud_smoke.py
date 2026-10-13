"""Anonymous full review-to-role-to-export in isolated PostgreSQL, private OSS."""
import sys; sys.path.insert(0, '/app')
import os,io,json,uuid,tempfile,hashlib
from pathlib import Path
assert os.environ['DB_SCHEMA']=='clean_roles_verify_20261013'
assert os.environ['PHONE_WORKER_ENABLED']=='false'
os.environ['WORK_DIR']=tempfile.mkdtemp(prefix='role-review-cloud-')
os.environ['LEGACY_CLEAN_UPSTREAM']=''
import openpyxl
from sqlalchemy import select,func
from fastapi.testclient import TestClient
from backend import core,role_service as service,unit_service
from backend.app import app,ready_user
from backend.db import init_db,get_engine,get_session_factory,User,TaskReport
from backend.storage import get_storage
init_db()
with get_session_factory().begin() as session:
 user=User(username='deployment-role-review-'+uuid.uuid4().hex[:8],name='匿名流程验收',password_hash='unused',role='user',must_change_password=False,is_active=False)
 session.add(user);session.flush()
app.dependency_overrides[ready_user]=lambda:user
client=TestClient(app)
def post(path,body=None):
 response=client.post(path,json=body or {});assert response.status_code==200,(path,response.status_code,response.text);return response.json()
def book(headers,rows,sheet='资料'):
 wb=openpyxl.Workbook();ws=wb.active;ws.title=sheet;ws.append(headers)
 for row in rows:ws.append(row)
 out=io.BytesIO();wb.save(out);return out.getvalue()
g=post('/api/personnel/current')
roster=book(['姓名','工号','部门','代码'],[['在册甲','12345','匿名一店','D001'],['在册乙','00123','匿名二店','D002']])
u=client.post('/api/personnel/uploads/roster',files={'file':('anonymous-roster.xlsx',roster)});assert u.status_code==200,u.text
body={'uploadId':u.json()['id'],'revision':g['revision'],'sheet':'资料','headerRow':1,'mapping':{'name':'姓名','id':'工号','dept':'部门','code':'代码'},'requestKey':uuid.uuid4().hex}
g=post('/api/personnel/groups/'+g['id']+'/imports',body)
get_engine().dispose();assert post('/api/personnel/current')['revision']==g['revision']
assert client.get('/api/personnel/groups/'+g['id']+'/staff').json()['total']==2
source=book(['房源编号','小区','栋幢','单元','总价(万)','录入人','维护人'],[['ANON1','匿名项目甲','1幢','1单元',500,'未在册','另位未在册'],['ANON2','匿名项目乙','2幢','1单元',600,'未在册','在册乙']],'房源')
created=post('/api/task',{'kind':'sale'});tid=created['taskId'];assert created['unitRulesEnabled']
r=client.post('/api/upload',content=source,headers={'X-Task-Id':tid,'X-Filename':'anonymous-houses.xlsx'});assert r.status_code==200,r.text
post('/api/select-sheet',{'taskId':tid,'sheet':'房源','headerRow':1})
mapped=post('/api/mapping',{'taskId':tid,'mapping':{h:h for h in ['房源编号','小区','栋幢','单元','总价(万)','录入人','维护人']}})
selected={b['key']:'' for g2 in mapped['reviews'] for b in g2['buildings']}
assert client.post(f'/api/tasks/{tid}/roles/prepare').status_code==409
post('/api/review',{'taskId':tid,'selected':selected})
reviews=post('/api/building-review',{'taskId':tid,'selected':selected})['reviews']
post('/api/building-confirm',{'taskId':tid,'selected':{r['key']:'' for r in reviews},'buildingSelectionKinds':{r['key']:'unmatched' for r in reviews},'persistRules':False})
task=core.TASKS[tid];assert task['manual_review_complete']
assert client.post(f'/api/tasks/{tid}/roles/prepare').status_code==409
unit_service.analyze(task)
source_path=Path(task['path']);source_hash=hashlib.sha256(source_path.read_bytes()).hexdigest()
with get_session_factory()() as session:before=session.scalar(select(func.count()).select_from(TaskReport))
r=post(f'/api/tasks/{tid}/roles/prepare');assert r['counts']['unassignedNames']==2 and r['counts']['completed']==1,r['counts']
assert 'last_export' not in task and 'role_export' not in task and not (core.OUTPUTS/tid).exists()
with get_session_factory()() as session:assert session.scalar(select(func.count()).select_from(TaskReport))==before
assert hashlib.sha256(source_path.read_bytes()).hexdigest()==source_hash
prepared=task['role_prepared']['book']; original=openpyxl.load_workbook(io.BytesIO(prepared)).active
assert client.post(f'/api/tasks/{tid}/roles/export',json={'analysisVersion':r['analysisVersion'],'requestKey':uuid.uuid4().hex,'cleanOnly':False}).status_code==409
filtered=client.get(f'/api/tasks/{tid}/roles',params={'roles':'维护'}).json();assert filtered['total']==1 and filtered['groups'][0]['name']=='另位未在册'
body={'groupKeys':['["未在册",""]','["另位未在册",""]'],'targetKey':g['data']['roster'][0]['key'],'analysisVersion':r['analysisVersion'],'revision':r['revision'],'persist':True,'requestKey':uuid.uuid4().hex}
r=post(f'/api/tasks/{tid}/roles/replace-batch',body)
assert r['affectedPositions']==3 and r['counts']['unassignedNames']==0 and r['counts']['pending']==0,r
output=post(f'/api/tasks/{tid}/roles/export',{'analysisVersion':r['analysisVersion'],'requestKey':uuid.uuid4().hex,'cleanOnly':False})
for k in ['downloadUrl','roleDownloadUrl']:
 response=client.get(output[k]);assert response.status_code==200,(k,response.status_code)
 wb=openpyxl.load_workbook(io.BytesIO(response.content));assert wb.active.max_row>1
 if k=='downloadUrl':
  ws=wb.active;headers=[c.value for c in ws[1]]
  col=lambda h:headers.index(h)+1
  for i in [2,3]:
   assert ws.cell(i,col('录入人')).value=='在册甲'
   assert ws.cell(i,col('录入人工号')).value==12345 and ws.cell(i,col('录入人工号')).data_type=='n'
   assert ws.cell(i,col('录入部门')).value=='匿名一店' and ws.cell(i,col('录入部门代码')).value=='D001'
  assert ws.cell(2,col('维护人')).value=='在册甲'
  assert ws.cell(3,col('维护人工号')).value=='00123' and ws.cell(3,col('维护人工号')).number_format=='@'
  rolecols={h for h in headers if h and any(h.startswith(prefix) for prefix in ['录入','维护'])}
  for ri in [2,3]:
   for ci,h in enumerate(headers,1):
    if h not in rolecols and h!='未匹配原因':assert ws.cell(ri,ci).value==original.cell(ri,ci).value,(h,ri)
 wb.close()
assert output['ossObjectKey'] and get_storage() is not None
assert task['role_prepared']['book']==prepared and hashlib.sha256(source_path.read_bytes()).hexdigest()==source_hash
restored=client.get(f'/api/tasks/{tid}/building-review').json();assert restored['roleReady'] and restored['roleExport']['downloadUrl']==output['downloadUrl']
with get_session_factory()() as session:assert session.scalar(select(func.count()).select_from(TaskReport))==before+1
# Saved relationship persists in cloud versions and applies to another task.
get_engine().dispose();latest=post('/api/personnel/current');assert latest['revision']>g['revision']
other={'id':uuid.uuid4().hex,'kind':'sale','sheet':'房源','user_id':user.id,'username':user.username,'role_source':{'rows':[{'_row':2,'录入人':'未在册'}],'headers':['录入人','录入人工号','录入部门','录入部门代码'],'mapping':{'录入人':'录入人'},'sheet':'房源'}}
other['role_prepared']={'book':prepared}
assert service.analyze_task(other,user,latest['id'])['counts']['unassignedNames']==0
print(json.dumps({'fullReviewFlow':True,'prepareBeforeReviewRejected':True,'noPrematureExport':True,'automaticNameMatch':True,'bulkTwoPeopleThreePositionsTwoProjects':True,'roleFilterBeforeGlobalReplacement':True,'numericAndLeadingZeroIds':True,'cloudRosterAndRulePersisted':True,'privateOssMainAndAuditDownloaded':True,'nonRoleFieldsPreserved':True,'sourceUnchanged':True,'finalRestoreVerified':True}))
