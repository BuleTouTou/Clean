"""Incremental production release, retaining both generations of old tasks."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

ROOT = Path('/srv/xiaoniu/beijing/clean')
RELEASE = ROOT / 'releases/v0.2.17-20261007-01'
OLD = ['clean-prod-app-1', 'clean-dictionary-prod-app-1']
NEW = 'clean-unit-prod-app-1'
IMAGE = 'housing-cleaner:v0.2.17-oss'
GATEWAY = 'xiaoniu-shared-https'


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def inspect(name):
    return json.loads(run('docker', 'inspect', name))[0]


def identity(name):
    d = inspect(name)
    return {'id': d['Id'], 'started': d['State']['StartedAt']}


def get(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read()


def unchanged():
    before = json.loads((RELEASE / 'before.json').read_text())
    for name in OLD:
        assert identity(name) == before['containers'][name], 'Old task process changed: ' + name


def prepare():
    assert (ROOT / 'current').resolve().name == 'v0.2.16-20261007-01'
    assert not (RELEASE / '.env.production').exists(), 'Release already prepared'
    assert not run('docker', 'ps', '-a', '-q', '--filter', 'name=^/' + NEW + '$'), 'New container name already exists'
    live = inspect(OLD[1])
    assert list(live['NetworkSettings']['Networks']) == ['1panel-network']
    env = dict(v.split('=', 1) for v in live['Config']['Env'] if '=' in v)
    assert env.get('PHONE_WORKER_ENABLED') == 'false'
    assert env.get('LEGACY_CLEAN_UPSTREAM') == 'http://clean-prod-app-1:8765'
    env.update(PHONE_WORKER_ENABLED='false', LEGACY_CLEAN_UPSTREAM='http://clean-dictionary-prod-app-1:8765', UNIT_RULES_ENABLED='true')
    assert all('\n' not in value and '\r' not in value for value in env.values())
    fd = os.open(RELEASE / '.env.production', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(''.join(f'{key}={value}\n' for key, value in env.items()))
    config = {'services': {'app': {'image': IMAGE, 'restart': 'unless-stopped',
        'env_file': [{'path': str(RELEASE / '.env.production'), 'format': 'raw'}],
        'ports': ['127.0.0.1:18767:8765'], 'volumes': ['work_data:/tmp/housing-cleaner'], 'networks': ['infra']}},
        'volumes': {'work_data': {'external': True, 'name': 'clean-prod_work_data'}},
        'networks': {'infra': {'external': True, 'name': '1panel-network'}}}
    if live['HostConfig'].get('Memory'):
        config['services']['app']['mem_limit'] = live['HostConfig']['Memory']
    (RELEASE / 'compose.release.json').write_text(json.dumps(config, indent=2))
    (RELEASE / 'before.json').write_text(json.dumps({'containers': {name: identity(name) for name in OLD}, 'current': str((ROOT / 'current').resolve())}, indent=2))
    print('Prepared independent container and private configuration; no migrations')


def build():
    with (RELEASE / 'build.log').open('w') as log:
        subprocess.run(['docker', 'build', '-f', str(RELEASE / 'infra/Dockerfile.unit-incremental'), '-t', IMAGE, str(RELEASE)], stdout=log, stderr=subprocess.STDOUT, check=True)
    subprocess.run(['docker', 'compose', '-p', 'clean-unit-prod', '-f', str(RELEASE / 'compose.release.json'), 'up', '-d', '--no-build', '--wait', '--wait-timeout', '120'], check=True)
    for attempt in range(30):
        try:
            assert json.loads(get('http://127.0.0.1:18767/healthz')) == {'ok': True}
            break
        except Exception:
            if attempt == 29:
                raise
            time.sleep(1)
    schema = json.loads(get('http://127.0.0.1:18767/openapi.json'))
    assert schema['info']['version'] == '0.2.17'
    assert '/api/tasks/{task_id}/unit-review' in schema['paths']
    env = dict(v.split('=', 1) for v in inspect(NEW)['Config']['Env'] if '=' in v)
    assert env['PHONE_WORKER_ENABLED'] == 'false' and env['UNIT_RULES_ENABLED'] == 'true'
    adapter = run('docker', 'exec', OLD[1], 'sha256sum', '/app/backend/storage.py').split()[0]
    assert run('docker', 'exec', NEW, 'sha256sum', '/app/backend/storage.py').split()[0] == adapter
    for name in ['backend/app.py', 'backend/core.py', 'backend/unit_rules.py', 'backend/unit_service.py', 'backend/unit_api.py', 'backend/legacy_task_proxy.py']:
        expected = hashlib.sha256((RELEASE / name).read_bytes()).hexdigest()
        assert run('docker', 'exec', NEW, 'sha256sum', '/app/' + name).split()[0] == expected
    unchanged()
    print(json.dumps({'candidate': NEW, 'version': schema['info']['version'], 'oldContainersUnchanged': True, 'storageAdapterUnchanged': True}))


def cutover():
    unchanged()
    assert json.loads(get('http://127.0.0.1:18767/healthz')) == {'ok': True}
    mounts = inspect(GATEWAY)['Mounts']
    path = Path(next(m['Source'] for m in mounts if m['Destination'] == '/etc/nginx/nginx.conf'))
    before = path.read_text()
    match = re.search(r'server_name\s+dataclean\.cfang\.com\s*;', before)
    assert match, 'Gateway server block missing'
    end = before.find('\n    server {', match.end())
    end = len(before) if end < 0 else end
    block = before[match.start():end]
    assert block.count('127.0.0.1:18766') == 1, 'Unexpected existing upstream'
    block = block.replace('127.0.0.1:18766', '127.0.0.1:18767')
    after = before[:match.start()] + block + before[end:]
    (RELEASE / 'nginx-before.conf').write_text(before)
    (RELEASE / 'nginx-after.conf').write_text(after)
    old_inode = path.stat().st_ino
    # Keep inode: this configuration is a single-file bind mount.
    try:
        with path.open('w') as f:
            f.write(after)
            f.flush()
            os.fsync(f.fileno())
        assert path.stat().st_ino == old_inode
        subprocess.run(['docker', 'exec', GATEWAY, 'nginx', '-t'], check=True)
        subprocess.run(['docker', 'exec', GATEWAY, 'nginx', '-s', 'reload'], check=True)
        assert get('https://dataclean.cfang.com/') == get('http://127.0.0.1:18767/')
        schema = json.loads(get('https://dataclean.cfang.com/openapi.json'))
        assert schema['info']['version'] == '0.2.17'
        unchanged()
    except Exception:
        with path.open('w') as f:
            f.write(before)
        subprocess.run(['docker', 'exec', GATEWAY, 'nginx', '-t'], check=True)
        subprocess.run(['docker', 'exec', GATEWAY, 'nginx', '-s', 'reload'], check=True)
        raise
    # Symlink switch does not remove any retained release directory.
    temporary = ROOT / 'current-v0217'
    assert not temporary.exists()
    temporary.symlink_to(RELEASE)
    os.replace(temporary, ROOT / 'current')
    result = {'version': '0.2.17', 'image': inspect(NEW)['Image'], 'candidate': identity(NEW),
              'oldContainersUnchanged': True, 'upstream': 18767, 'current': str(RELEASE)}
    (RELEASE / 'publication.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == '__main__':
    {'prepare': prepare, 'build': build, 'cutover': cutover}[sys.argv[1]]()
