"""One-time server-local reconstruction. Abort unless all exported cells agree."""
import sys; sys.path.insert(0, '/app')
import io,json,pickle,hashlib,os
from pathlib import Path
from copy import deepcopy
import openpyxl
from sqlalchemy import select
from backend import core,unit_service,role_service,mapping_jobs
from backend.db import get_session_factory,TaskReport,User
from backend.role_models import RoleVersion
from backend.storage import get_storage
R=Path('/release');capture=json.loads((R/'task-capture.json').read_text());tasks={};evidence=[]
with get_session_factory()() as session:
 user=session.get(User,capture['owner']['id']);assert user.username==capture['owner']['username']
 for tid,item in capture['tasks'].items():
  workflow=item['mapping']['workflow'];info=core.template_info(workflow['kind'])
  task={'id':tid,'user_id':user.id,'username':user.username,'kind':workflow['kind'],'entrust_date':workflow['entrustDate'],
        'template_signature':info['signature'],'managed_dictionary':True,'started':core.utc_now_iso()}
  if workflow['unitRulesEnabled']:task['unit_rules_version']='1.0'
  if item['mapping']['state']=='idle':tasks[tid]=task;evidence.append({'task':tid,'emptyTaskPreserved':True});continue
  row=session.scalar(select(TaskReport).where(TaskReport.task_id==tid));assert row and row.user_id==user.id
  report=row.report_json;b=item['building'];w=b['workflow'];baseline=b['lastExport']
  assert row.output_object_key==baseline['ossObjectKey'] and row.input_rows==row.output_rows==1000
  source=b''.join(get_storage().iter_object(row.source_object_key))
  source_path=core.UPLOADS/tid/Path(w['originalName']).name;source_path.parent.mkdir(parents=True,exist_ok=True)
  if source_path.exists():assert source_path.read_bytes()==source
  else:source_path.write_bytes(source)
  headers,rows=core.read_table(source_path,w['sheet'],w['headerRow'])
  assert len(rows)==w['sheetResult']['rows']==1000
  task.update(path=source_path,source_path=source_path,original_name=w['originalName'],sheet=w['sheet'],header_row=w['headerRow'],
    headers=headers,rows=rows,sheets=w['sheets'],sheet_result=w['sheetResult'],mapping=w['mapping'],
    source_key=report['清洗规则']['来源结构'],started=report['任务开始时间'],
    source_artifact=baseline['artifacts']['原始上传文件'],dictionary_version=report['楼盘字典版本']['version'])
  dictionary=core.task_dictionary_snapshot(task);catalog=dictionary['unit_catalog']
  candidates=[core.prepare_estate(e) for e in dictionary['estates']]
  by_id={e['candidate_id']:e for e in candidates};by_name={}
  for e in candidates:by_name.setdefault(e['match_name'],[]).append(e)
  groups=w['estateReviews'];reviews=[]
  for group in groups:
   summary={e['id']:e for e in group['candidates']}
   for child in group['buildings']:
    raw=child['key'].split('｜原始栋座：',1)[0].split('｜期名提示：',1)[0]
    matched=[]
    for cid in child['candidateIds']:
     e=deepcopy(by_id[cid]);e=core.candidate_for_building(e,child['rawBuilding'],catalog)
     e['score']=summary[cid]['score']
     e['community_building_prefix']=core.community_building_prefix(raw,e,catalog['by_estate'],catalog)
     matched.append(e)
    reviews.append({'key':child['key'],'raw':raw,'rawBuilding':child['rawBuilding'],'rows':child['rows'],
      'candidates':matched,'selected':w['estateSelected'][child['key']],
      'selectionMethod':w['estateSelectionMethods'][child['key']]})
  manual_keys={x['key'] for x in reviews};auto={}
  for rule in report['清洗规则']['小区匹配']:
   if rule['原始键'] in manual_keys:continue
   options=by_name.get(rule['标准小区'],[]);assert len(options)==1,'Ambiguous saved automatic estate identity'
   e=options[0];raw=rule['原始键'].split('｜原始栋座：',1)[0].split('｜期名提示：',1)[0]
   auto[rule['原始键']]={'estate':e,'method':rule['匹配方式'],'confidence':rule['置信度'],
     'community_building_prefix':core.community_building_prefix(raw,e,catalog['by_estate'],catalog)}
  assert len(auto)==item['mapping']['result']['autoCount']
  task.update(estate_auto=auto,estate_reviews=reviews,estate_review_groups=groups,mapping_errors=[],
    building_reviews=b['reviews'],manual_review_complete=True)
  unit_service.analyze(task)
  task['unit_confirmations']=report['清洗规则']['单元规则']['confirmations']
  core.build_output(task,prepare_roles=True)
  oldbytes=b''.join(get_storage().iter_object(baseline['ossObjectKey']))
  original=openpyxl.load_workbook(io.BytesIO(oldbytes));rebuilt=openpyxl.load_workbook(io.BytesIO(task['role_prepared']['book']))
  left=list(original['房源'].values);right=list(rebuilt['房源'].values)
  assert len(left)==len(right)
  diffs=[(ri,ci) for ri,(a,bb) in enumerate(zip(left,right),1) for ci,(x,y) in enumerate(zip(a,bb),1) if x!=y]
  assert not diffs, f'Reconstruction differs at {len(diffs)} cells; first positions: {diffs[:10]}'
  task['role_prepared']={'book':oldbytes,'report':deepcopy(report)}
  task['last_export']=baseline;task['unit_exports']={False:baseline};task['role_sources']={False:deepcopy(task['role_source'])}
  role=item['roles'];assert all(not g['target'] for g in role['groups']),'Manual role choices require explicit migration'
  state={'analysisVersion':0}
  if role['groupId']:
   version=session.scalar(select(RoleVersion).where(RoleVersion.group_id==role['groupId'],RoleVersion.revision==role['revision']))
   assert version
   state={'groupId':role['groupId'],'groupName':role['groupName'],'revision':role['revision'],'data':deepcopy(version.data),
     'analysisVersion':role['analysisVersion']+1,'assignments':{},'confirmations':{}}
  task['role_state']=state;task['role_analysis']=role_service.analyze_input(task,state)
  task['upload_status']={'state':'complete','stage':'已恢复上传文件','result':{'sheets':w['sheets']}}
  task.pop('_dictionary_snapshot',None)
  tasks[tid]=task;evidence.append({'task':tid,'rows':len(rows),'comparedCells':sum(map(len,left)),
    'differentCells':0,'buildingConfirmations':len(b['reviews']),'baselineSha256':hashlib.sha256(oldbytes).hexdigest(),
    'rolePendingBefore':role['counts']['unassignedNames'],'rolePendingAfter':task['role_analysis']['counts']['unassignedNames'],
    'originalSourceRecovered':True,'originalOwnershipPreserved':True})
payload=pickle.dumps(tasks,protocol=5)
fd=os.open(R/'tasks.pickle',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'wb') as f:f.write(payload)
(R/'migration-evidence.json').write_text(json.dumps(evidence,indent=2))
print(json.dumps({'migration':evidence,'snapshotBytes':len(payload)}))
