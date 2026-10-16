"""Verify runtime hashes/business after removing only this release's disposable files."""
from pathlib import Path
import json,subprocess,shutil,re,importlib.util
R=Path('/srv/xiaoniu/beijing/clean/releases/v0.2.23-20261016-review-memory')
NAME='clean-review-memory-prod-app-1'
def out(*a):return subprocess.check_output(a,text=True).strip()
def inspect(n):return json.loads(out('docker','inspect',n))[0]
assert (R.parent.parent/'current').resolve()==R
patch=json.loads((R/'frontend-patch-verification.json').read_text());assert patch['staticUnitReviewEntryPublished'] and patch['taskProcessNotRestarted']
manifest=json.loads((R/'manifest.json').read_text())
source="from pathlib import Path;import json,hashlib;m=json.loads(Path('/release/manifest.json').read_text());assert all(hashlib.sha256((Path('/app')/p).read_bytes()).hexdigest()==h for p,h in m['files'].items());print(len(m['files']))"
assert int(out('docker','exec',NAME,'python','-c',source))==len(manifest['files'])
config=json.loads((R/'compose.release.json').read_text());assert inspect(config['services']['app']['image'])['Id']==patch['configuredImageForRecreate']
refs={d['Image'] for d in json.loads(out('docker','inspect',*out('docker','ps','-aq').split()))}
known=set()
for log in R.glob('deploy*.log'):known.update(re.findall(r'exporting manifest list (sha256:[a-f0-9]{64})',log.read_text()))
removed_images=[]
for iid in known-refs:
 result=subprocess.run(['docker','image','inspect',iid],capture_output=True,text=True)
 if result.returncode or json.loads(result.stdout)[0].get('RepoTags'):continue
 result=subprocess.run(['docker','rmi',iid],capture_output=True,text=True)
 if not result.returncode:removed_images.append(iid)
before=shutil.disk_usage(R)._asdict();bytes_removed=0
for p in [R/'ui-patch',Path('/tmp/clean-v023-ui.tar.gz')]:
 if p.exists():
  bytes_removed+=sum(v.stat().st_size for v in p.rglob('*') if v.is_file()) if p.is_dir() else p.stat().st_size
  if p.is_dir():shutil.rmtree(p)
  else:p.unlink()
spec=importlib.util.spec_from_file_location('release_verify',R/'deploy.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
business=module.verify('https://dataclean.cfang.com')
assert inspect(NAME)['State']['Health']['Status']=='healthy'
assert inspect('clean-role-bulk-prod-app-1')['State']['Running']
worker=inspect('clean-role-review-prod-worker-1');assert worker['State']['Running'] and worker['Image']==inspect('housing-cleaner:v0.2.21-role-review-final-oss')['Id']
assert not out('docker','ps','-aq','--filter','name=^/clean-memory-verify-db$')
logs=subprocess.run(['docker','logs','--tail','120',NAME],capture_output=True,text=True)
assert 'Traceback (most recent call last)' not in logs.stderr
result={'version':'0.2.23','runtimeFilesVerified':len(manifest['files']),'frontendUnitReviewEntry':True,'taskProcessNotRestartedForUiPatch':True,'businessAfterFinalCleanup':business,'rollback':'0.2.22','rollbackAndOldTasksRunning':True,'workerUnchanged':True,'temporaryDatabaseRemoved':True,'removedCandidateImages':removed_images,'additionalBuildBytesRemoved':bytes_removed,'diskBefore':before,'diskAfter':shutil.disk_usage(R)._asdict(),'resourceIssue':'Docker predefined address pools are full; unrelated networks were preserved'}
(R/'final-verification.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
