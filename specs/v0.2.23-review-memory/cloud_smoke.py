"""Two independent files through real API handlers, isolated PostgreSQL schema."""
import sys
sys.path.insert(0,'/app')
import os,io,json,uuid,tempfile
from pathlib import Path
assert os.environ['DB_SCHEMA']=='clean_memory_verify_20261016'
assert os.environ['PHONE_WORKER_ENABLED']=='false'
os.environ['WORK_DIR']=tempfile.mkdtemp(prefix='clean-memory-smoke-')
os.environ['STORAGE_BACKEND']='disabled'
os.environ['MINIO_ENABLED']='false'
os.environ['LEGACY_CLEAN_UPSTREAM']=''
import openpyxl
from sqlalchemy import select
from fastapi.testclient import TestClient
from backend import core,review_memory as memory,unit_service
from backend.app import app,ready_user
from backend.db import init_db,get_session_factory,User,get_engine
init_db()
with get_session_factory().begin() as s:
 user=User(username='memory-release-'+uuid.uuid4().hex[:8],name='发布验收',password_hash='unused',role='user',must_change_password=False,is_active=False)
 s.add(user);s.flush()
app.dependency_overrides[ready_user]=lambda:user
c=TestClient(app)
def post(path,body):
 r=c.post(path,json=body);assert r.status_code==200,(path,r.status_code,r.text);return r.json()
def get(path):
 r=c.get(path);assert r.status_code==200,(path,r.status_code,r.text);return r.json()
e=core.prepare_estate({'楼盘':'发布验收花园','期名':'一期','行政区':'朝阳','商圈':'样例','stable_id':'release-memory-estate'})
bs={'1号楼':{'1单元'}}
cat={'by_identity':{e['stable_id']:bs},'by_estate':{e['楼盘']:bs},'by_estate_phase':{(core.estate_norm(e['楼盘'],True),core.estate_norm(e['期名'],True)):bs}}
snap={'version':1,'sourceVersion':1,'aliasRevision':0,'estates':[e],'unit_catalog':cat}
g=post('/api/review-memory/groups',{'name':'同一来源拆分文件验收'})
headers=['房源编号','小区','栋幢','单元','总价(万)']
def create_file(price):
 wb=openpyxl.Workbook();ws=wb.active;ws.title='房源';ws.append(headers);ws.append(['TEST-1','发布验收花园','A3楼','7单元',price]);bio=io.BytesIO();wb.save(bio)
 created=post('/api/task',{'kind':'sale','memoryEnabled':True,'sourceGroupId':g['id']});tid=created['taskId'];core.TASKS[tid]['_dictionary_snapshot']=snap
 r=c.post('/api/upload',content=bio.getvalue(),headers={'X-Task-Id':tid,'X-Filename':'split-'+str(price)+'.xlsx'});assert r.status_code==200,r.text
 post('/api/select-sheet',{'taskId':tid,'sheet':'房源','headerRow':1})
 result=post('/api/mapping',{'taskId':tid,'mapping':{h:h for h in headers}})
 return tid,result
first,result=create_file(500)
assert result['reviews']
selected={b['key']:e['candidate_id'] for g2 in result['reviews'] for b in g2['buildings']}
post('/api/review',{'taskId':first,'selected':selected})
reviews=post('/api/building-review',{'taskId':first,'selected':selected})['reviews'];assert len(reviews)==1
post('/api/building-confirm',{'taskId':first,'selected':{reviews[0]['key']:'A3号楼'},'buildingSelectionKinds':{reviews[0]['key']:'custom'}})
unit_service.analyze(core.TASKS[first]);page=get(f'/api/tasks/{first}/unit-review?state=all');assert page['total']==1
k=page['items'][0]['key']
r=c.put(f'/api/tasks/{first}/unit-review',json={'revision':page['revision'],'changes':{k:{'mode':'manual','value':'7单元','evidence':'已核对原始楼栋资料'}}});assert r.status_code==200,r.text
assert 'last_export' not in core.TASKS[first]
get_engine().dispose()
second,result=create_file(999)
assert not result['reviews'] and result['autoCount']==1,result
reviews=post('/api/building-review',{'taskId':second,'selected':{}})['reviews'];assert reviews[0]['confirmed'] and reviews[0]['selectionKind']=='custom'
post('/api/building-confirm',{'taskId':second,'selected':{reviews[0]['key']:'A3号楼'},'buildingSelectionKinds':{reviews[0]['key']:'custom'}})
unit_service.analyze(core.TASKS[second]);page=get(f'/api/tasks/{second}/unit-review');assert page['total']==0 and page['summary']['manual']==1,page
provenance=get('/api/review-memory/tasks/'+second);assert len(provenance['used'])==3,provenance
assert core.TASKS[second]['rows'][0]['总价(万)']==999
# A fresh interpreter reads durable PostgreSQL confirmations, with no transient task state.
import subprocess
probe="from backend import review_memory as m; import json; from backend.db import get_session_factory; s=get_session_factory()(); g=s.get(m.MemoryGroup,'"+g['id']+"'); assert len(g.data['rules'])==3; print('durable-confirmations-ok')"
assert subprocess.check_output([sys.executable,'-c',probe],text=True).strip()=='durable-confirmations-ok'
# Other source group never inherits these mappings.
other=post('/api/review-memory/groups',{'name':'隔离来源组'})
assert not get('/api/review-memory/groups/'+other['id'])['items']
result={'version':'0.2.23','twoFilesThroughUploadMappingReviewAndUnits':True,'estateBuildingUnitReused':3,'savedBeforeExport':True,'newFilePricePreserved':True,'databaseReconnectAndFreshInterpreter':True,'sourceIsolation':True,'noPhoneCalls':True,'isolatedSchema':os.environ['DB_SCHEMA']}
print(json.dumps(result,ensure_ascii=False))
