"""Briefly freeze API ingress, compare capture, switch only dataclean upstream."""
from pathlib import Path
import subprocess,json,os,time,urllib.request,hashlib,re,io,zipfile
R=Path('/srv/xiaoniu/beijing/clean/releases/v0.2.22-20261013-role-bulk');ROOT=R.parent.parent
OLD=ROOT/'releases/v0.2.21-20261012-role-review';GATE='xiaoniu-shared-https'
def inspect(n):return json.loads(subprocess.check_output(['docker','inspect',n]))[0]
assert (ROOT/'current').resolve()==OLD
new=inspect('clean-role-bulk-prod-app-1');assert new['State']['Running']
assert new['Image']=='sha256:9c1b66081b9f75c549c3ed49f0a75bedc5eed255059fb794ee62486ff065b504'
values=dict(x.split('=',1) for x in new['Config']['Env'] if '=' in x)
assert values['PHONE_WORKER_ENABLED']=='false' and not values.get('LEGACY_CLEAN_UPSTREAM')
credentials={'username':values.get('ADMIN_USERNAME','admin'),'password':values['ADMIN_INITIAL_PASSWORD']}
def req(base,path,body=None,cookie=None):
 return urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json',**({'Cookie':cookie} if cookie else {})}),timeout=30)
def verify(base):
 with req(base,'/openapi.json') as f:assert json.load(f)['info']['version']=='0.2.22'
 with req(base,'/api/auth/login',credentials) as f:cookie=f.headers['Set-Cookie'].split(';',1)[0]
 try:
  def get(p):
   with req(base,p,cookie=cookie) as f:return json.load(f)
  assert get('/api/status')['tasks']==2
  b=get('/api/tasks/0850d68c4b38/building-review');capture=json.loads((R/'task-capture.json').read_text())['tasks']['0850d68c4b38']['building']
  assert b['reviews']==capture['reviews'] and b['workflow']['estateSelected']==capture['workflow']['estateSelected']
  assert b['lastExport']==capture['lastExport'] and b['workflow']['sheetResult']['rows']==1000
  assert get('/api/tasks/c4dd5ed24f96/mapping')['state']=='idle'
  assert 'groups' in get('/api/tasks/0850d68c4b38/roles?roles=%E7%BB%B4%E6%8A%A4')
  with req(base,'/api/reports/17/download',cookie=cookie) as f:payload=f.read()
  assert hashlib.sha256(payload).hexdigest()=='c67801e5fa5aedeede81190e66c32232e06fa5050e6f596a1aecc4a8d0407ff3'
  with zipfile.ZipFile(io.BytesIO(payload)) as z:assert z.testzip() is None
  assert isinstance(get('/api/personnel/groups')['items'],list)
 finally:req(base,'/api/auth/logout',{},cookie).close()
verify('http://127.0.0.1:18772')
p=Path(next(m['Source'] for m in inspect(GATE)['Mounts'] if m['Destination']=='/etc/nginx/nginx.conf'))
before=p.read_text();directive='proxy_pass http://127.0.0.1:18771;';assert before.count(directive)==1
at=before.index(directive);start=before.rfind('server {',0,at)
assert re.search(r'server_name\s+dataclean\.cfang\.com\s*;',before[start:at])
marker=re.search(r'server_name\s+dataclean\.cfang\.com\s*;',before)
snippet='\n        location ^~ /api/ { add_header Retry-After 15 always; return 503; }\n'
assert snippet not in before
maintenance=before[:marker.end()]+snippet+before[marker.end():]
after=before.replace(directive,'proxy_pass http://127.0.0.1:18772;')
(R/'nginx-before.conf').write_text(before);(R/'nginx-after.conf').write_text(after)
def config(content):
 subprocess.run(['docker','exec','-i',GATE,'sh','-c','cat > /tmp/clean-v0222-nginx.conf'],input=content,text=True,check=True)
 subprocess.run(['docker','exec',GATE,'nginx','-t','-c','/tmp/clean-v0222-nginx.conf'],check=True,capture_output=True)
 inode=p.stat().st_ino
 with p.open('w') as f:f.write(content);f.flush();os.fsync(f.fileno())
 assert p.stat().st_ino==inode
 subprocess.run(['docker','exec',GATE,'nginx','-t'],check=True,capture_output=True)
 subprocess.run(['docker','exec',GATE,'nginx','-s','reload'],check=True,capture_output=True)
try:
 config(maintenance);time.sleep(5)
 checked=subprocess.run(['python3',str(R/'capture.py')],env={**os.environ,'CHECK_CAPTURE':'true'},capture_output=True,text=True)
 assert checked.returncode==0,'Existing task changed after reconstruction; leave old service active'
 config(after)
 for attempt in range(10):
  with req('https://dataclean.cfang.com','/openapi.json') as f:published=json.load(f)['info']['version']
  if published=='0.2.22':break
  time.sleep(1)
 else:raise AssertionError('Public upstream did not switch')
 verify('https://dataclean.cfang.com')
 temporary=ROOT/'current-v0222';assert not temporary.exists();temporary.symlink_to(R);os.replace(temporary,ROOT/'current')
except Exception:
 config(before);raise
result={'version':'0.2.22','image':new['Image'],'container':new['Name'],'started':new['State']['StartedAt'],
 'upstream':18772,'tasksMigrated':2,'reviewRowsPreserved':1000,'historicalWorkbookUnchanged':True,
 'publicAuthenticationAndRosterRead':True,'publicRoleFilter':True,'previousRelease':str(OLD)}
(R/'publication.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
