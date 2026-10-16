"""Publish a static UI correction without restarting in-memory cleaning tasks."""
from pathlib import Path
import subprocess,json,hashlib,os,urllib.request,re,importlib.util
R=Path('/srv/xiaoniu/beijing/clean/releases/v0.2.23-20261016-review-memory')
NAME='clean-review-memory-prod-app-1';IMAGE='housing-cleaner:v0.2.23-review-memory-unitui-oss'
def out(*a):return subprocess.check_output(a,text=True).strip()
def inspect(n):return json.loads(out('docker','inspect',n))[0]
assert (R/'publication.json').is_file()
started=inspect(NAME)['State']['StartedAt'];running_image=inspect(NAME)['Image']
patch=R/'ui-patch';assert patch.is_dir()
manifest=json.loads((patch/'manifest.json').read_text())
for p,h in manifest['files'].items():assert hashlib.sha256((patch/p).read_bytes()).hexdigest()==h
(patch/'Dockerfile').write_text('FROM housing-cleaner:v0.2.23-review-memory-oss\nCOPY frontend/dist/ /app/frontend/dist/\n')
subprocess.run(['docker','build','-t',IMAGE,str(patch)],check=True)
# Assets are content-addressed; add them before atomically changing the entry document.
subprocess.run(['docker','cp',NAME+':/app/frontend/dist/index.html',str(R/'index-before-unit-entry.html')],check=True)
subprocess.run(['docker','cp',str(patch/'frontend/dist/assets')+'/.',NAME+':/app/frontend/dist/assets/'],check=True)
for p,h in manifest['files'].items():
 if p.endswith('/index.html'):continue
 assert out('docker','exec',NAME,'sha256sum','/app/'+p).split()[0]==h,p
subprocess.run(['docker','cp',str(patch/'frontend/dist/index.html'),NAME+':/app/frontend/dist/index.html.next'],check=True)
compose_path=R/'compose.release.json';before=compose_path.read_text()
try:
 subprocess.run(['docker','exec',NAME,'python','-c',"import os;os.replace('/app/frontend/dist/index.html.next','/app/frontend/dist/index.html')"],check=True)
 config=json.loads(before);config['services']['app']['image']=IMAGE;compose_path.write_text(json.dumps(config,indent=2))
 with urllib.request.urlopen('https://dataclean.cfang.com/',timeout=30) as f:html=f.read()
 assert hashlib.sha256(html).hexdigest()==manifest['files']['frontend/dist/index.html']
 entry=re.search(rb'<script[^>]*src="([^"]+)"',html).group(1).decode()
 with urllib.request.urlopen('https://dataclean.cfang.com'+entry,timeout=30) as f:assert hashlib.sha256(f.read()).hexdigest()==manifest['files']['frontend/dist'+entry]
 matches=[p for p in manifest['files'] if p.endswith('.js') and '人工复核单元并保存确认记忆' in (patch/p).read_text()]
 assert matches
 for p in matches:
  with urllib.request.urlopen('https://dataclean.cfang.com/'+p.removeprefix('frontend/dist/'),timeout=30) as f:assert hashlib.sha256(f.read()).hexdigest()==manifest['files'][p]
 assert inspect(NAME)['State']['StartedAt']==started and inspect(NAME)['Image']==running_image
 spec=importlib.util.spec_from_file_location('release_verify',R/'deploy.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
 business=module.verify('https://dataclean.cfang.com')
except Exception:
 compose_path.write_text(before)
 subprocess.run(['docker','cp',str(R/'index-before-unit-entry.html'),NAME+':/app/frontend/dist/index.html'],check=True)
 raise
result={'version':'0.2.23','sourceCommit':manifest['commit'],'staticUnitReviewEntryPublished':True,'publicAssetHashesVerified':True,'taskProcessNotRestarted':True,'containerImage':running_image,'configuredImageForRecreate':inspect(IMAGE)['Id'],'business':business}
(R/'frontend-patch-verification.json').write_text(json.dumps(result,indent=2))
published=json.loads((R/'publication.json').read_text());published['frontendPatch']=result;(R/'publication.json').write_text(json.dumps(published,indent=2))
current=json.loads((R/'manifest.json').read_text());current['files']={**{p:h for p,h in current['files'].items() if not p.startswith('frontend/')},**manifest['files']};current['frontendCommit']=manifest['commit'];(R/'manifest.json').write_text(json.dumps(current,indent=2))
print(json.dumps(result))
