from pathlib import Path
import json,subprocess,urllib.request,time,hashlib
R=Path('/srv/xiaoniu/beijing/clean/releases/v0.2.22-20261013-role-bulk')
assert (R/'tasks.pickle').is_file() and (R/'migration-evidence.json').is_file()
assert '"fullReviewFlow": true' in (R/'cloud_smoke.py.log').read_text()
name='clean-role-bulk-prod-app-1'
assert not subprocess.check_output(['docker','ps','-aq','--filter','name=^/'+name+'$'],text=True).strip()
config={'services':{'app':{'image':'housing-cleaner:v0.2.22-role-bulk-oss','restart':'unless-stopped',
 'env_file':[{'path':str(R/'.env.production'),'format':'raw'}],
 'command':['python','/release/serve_migrated.py'],'ports':['127.0.0.1:18772:8765'],
 'volumes':['work_data:/tmp/housing-cleaner',str(R)+':/release'],'networks':['infra'],'mem_limit':2147483648,
 'healthcheck':{'test':['CMD','python','-c',"import urllib.request; urllib.request.urlopen('http://localhost:8765/healthz',timeout=3)"],'interval':'10s','timeout':'5s','retries':12}}},
 'volumes':{'work_data':{'external':True,'name':'clean-prod_work_data'}},'networks':{'infra':{'external':True,'name':'1panel-network'}}}
(R/'compose.release.json').write_text(json.dumps(config,indent=2))
subprocess.run(['docker','compose','-p','clean-role-bulk-prod','-f',str(R/'compose.release.json'),'up','-d','--no-build','--wait','--wait-timeout','90'],check=True)
with urllib.request.urlopen('http://127.0.0.1:18772/openapi.json',timeout=10) as f:schema=json.load(f)
assert schema['info']['version']=='0.2.22'
assert '/api/tasks/{task_id}/roles/replace-batch' in schema['paths']
assert any(p['name']=='roles' for p in schema['paths']['/api/tasks/{task_id}/roles']['get']['parameters'])
for p,h in json.loads((R/'manifest.json').read_text())['files'].items():
 actual=subprocess.check_output(['docker','exec',name,'sha256sum','/app/'+p],text=True).split()[0]
 assert actual==h,p
print(json.dumps({'candidateReady':True,'version':'0.2.22','port':18772,'filesVerified':True,'migratedTasksLoaded':(R/'tasks.loaded').exists()}))
