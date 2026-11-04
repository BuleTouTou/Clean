#!/usr/bin/env python3
"""Publish this UI only; never restart, recreate, stop, or remove any container.

Run on the ECS host after copying a reviewed package to its own directory:
    python3 deploy_ui.py /absolute/path/to/ui-patch

The package contains manifest.json and frontend/dist/.  See deployment.md for
the schema, rollback contract, and separate cleanup review.  --check-package
validates a local package without Docker or network access. --preflight-only
checks the production baseline and authenticated APIs without publishing.
--inventory-only
prints a read-only, project-scoped cleanup inventory and never publishes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


ROOT = Path('/srv/xiaoniu/beijing/clean')
RELEASE = ROOT / 'releases/v0.2.23-20261016-review-memory'
CONTAINER = 'clean-review-memory-prod-app-1'
LEGACY = 'clean-role-bulk-prod-app-1'
WORKER = 'clean-role-review-prod-worker-1'
EXPECTED_STARTED = '2026-10-16T06:21:41.751461389Z'
EXPECTED_RUNNING_IMAGE = 'sha256:1cd7e9371bf487a11e9333ac560fe035fb29fad1ec46930e0ce940a379842c93'
EXPECTED_CONFIGURED_IMAGE = 'housing-cleaner:v0.2.23-review-memory-unitui-oss'
TARGET_IMAGE = 'housing-cleaner:v0.2.23-module-continuity-20261104-oss'
UI_RELEASE = 'module-continuity-20261104'
API_VERSION = '0.2.23'
PUBLIC_BASE = 'https://dataclean.cfang.com'
DIST = '/app/frontend/dist'
PREFIX = 'frontend/dist/'
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
COMMIT = re.compile(r'[0-9a-f]{40}\Z')
ASSET = re.compile(r'assets/[A-Za-z0-9_.-]+-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+\Z')
CONTAINER_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*\Z')


class DeployError(Exception):
    """A safe error code; never include command output, HTTP bodies, or secrets."""


def require(condition: object, code: str) -> None:
    if not condition:
        raise DeployError(code)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run(*args: str, code: str = 'COMMAND_FAILED', input_bytes: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(args, input=input_bytes, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, check=False)
    except OSError:
        raise DeployError(code) from None
    require(result.returncode == 0, code)
    return result.stdout


def inspect(name: str) -> dict:
    try:
        return json.loads(run('docker', 'inspect', name, code='CONTAINER_INSPECT_FAILED'))[0]
    except (ValueError, IndexError):
        raise DeployError('CONTAINER_INSPECT_INVALID') from None


def image_info(name: str) -> dict:
    try:
        return json.loads(run('docker', 'image', 'inspect', name, code='IMAGE_INSPECT_FAILED'))[0]
    except (ValueError, IndexError):
        raise DeployError('IMAGE_INSPECT_INVALID') from None


def environment(container: dict) -> dict[str, str]:
    # This includes secrets. It stays in memory and must never enter evidence.
    return dict(value.split('=', 1) for value in container['Config'].get('Env', []) if '=' in value)


def process_snapshot(container: dict) -> dict:
    state = container['State']
    return {
        'id': container['Id'], 'imageId': container['Image'],
        'configuredImage': container['Config']['Image'],
        'startedAt': state['StartedAt'], 'status': state['Status'],
        'running': state['Running'], 'restartCount': container['RestartCount'],
        'health': state.get('Health', {}).get('Status'),
    }


def require_healthy(snapshot: dict) -> None:
    require(snapshot['running'] and snapshot['status'] == 'running', 'PROTECTED_PROCESS_NOT_RUNNING')
    require(snapshot['health'] in {None, 'healthy'}, 'PROTECTED_PROCESS_NOT_HEALTHY')


def protected_processes() -> tuple[dict[str, dict], dict]:
    """Follow existing legacy links, protecting the complete current task chain."""
    pending = [CONTAINER, LEGACY, WORKER]
    snapshots: dict[str, dict] = {}
    main = None
    while pending:
        name = pending.pop()
        if name in snapshots:
            continue
        require(CONTAINER_NAME.fullmatch(name), 'INVALID_PROTECTED_CONTAINER_NAME')
        container = inspect(name)
        require(container['Name'].removeprefix('/') == name, 'CONTAINER_NAME_MISMATCH')
        snapshot = process_snapshot(container)
        require_healthy(snapshot)
        snapshots[name] = snapshot
        if name == CONTAINER:
            main = container
        upstream = environment(container).get('LEGACY_CLEAN_UPSTREAM', '')
        if upstream:
            parsed = urlsplit(upstream)
            require(parsed.scheme == 'http' and parsed.hostname is not None
                    and CONTAINER_NAME.fullmatch(parsed.hostname)
                    and parsed.username is None and parsed.password is None
                    and parsed.path in {'', '/'} and not parsed.query and not parsed.fragment,
                    'UNSUPPORTED_LEGACY_UPSTREAM')
            pending.append(parsed.hostname)
    require(main is not None, 'MAIN_CONTAINER_MISSING')
    return snapshots, main


def verify_processes(before: dict[str, dict]) -> dict[str, dict]:
    after, _main = protected_processes()
    require(after == before, 'PROTECTED_PROCESS_CHANGED')
    return after


def validate_package(patch: Path) -> dict:
    require(patch.is_absolute() and patch.is_dir() and not patch.is_symlink(), 'PATCH_DIRECTORY_INVALID')
    manifest_path = patch / 'manifest.json'
    require(manifest_path.is_file() and not manifest_path.is_symlink(), 'MANIFEST_MISSING')
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError):
        raise DeployError('MANIFEST_INVALID') from None
    require(manifest.get('uiRelease') == UI_RELEASE and manifest.get('apiVersion') == API_VERSION,
            'RELEASE_MARKER_MISMATCH')
    require(isinstance(manifest.get('commit'), str) and COMMIT.fullmatch(manifest['commit']),
            'SOURCE_COMMIT_INVALID')
    files = manifest.get('files')
    require(isinstance(files, dict) and len(files) >= 4, 'MANIFEST_FILES_INVALID')
    relative_names: set[str] = set()
    for name, digest in files.items():
        require(isinstance(name, str) and name.startswith(PREFIX), 'NON_FRONTEND_PACKAGE_PATH')
        relative = name.removeprefix(PREFIX)
        path = PurePosixPath(relative)
        require(not path.is_absolute() and '..' not in path.parts and str(path) == relative,
                'PACKAGE_PATH_INVALID')
        require(relative in {'index.html', 'release.json'} or ASSET.fullmatch(relative),
                'PACKAGE_FILE_NOT_ALLOWED')
        require(isinstance(digest, str) and SHA256.fullmatch(digest), 'PACKAGE_HASH_INVALID')
        local = patch / name
        require(all(not candidate.is_symlink() for candidate in [local, *local.parents]
                    if candidate == patch or patch in candidate.parents), 'PACKAGE_SYMLINK_FORBIDDEN')
        require(local.is_file() and sha256_file(local) == digest, 'PACKAGE_HASH_MISMATCH')
        relative_names.add(relative)
    require({'index.html', 'release.json'}.issubset(relative_names), 'ENTRY_OR_RELEASE_MARKER_MISSING')
    require(any(name.endswith('.js') for name in relative_names)
            and any(name.endswith('.css') for name in relative_names), 'JS_OR_CSS_MISSING')
    actual = set()
    for path in (patch / PREFIX).rglob('*'):
        require(not path.is_symlink(), 'PACKAGE_SYMLINK_FORBIDDEN')
        if path.is_file():
            actual.add(path.relative_to(patch / PREFIX).as_posix())
    require(actual == relative_names, 'UNMANIFESTED_DIST_FILE')
    try:
        marker = json.loads((patch / PREFIX / 'release.json').read_text())
    except (OSError, ValueError):
        raise DeployError('RELEASE_JSON_INVALID') from None
    require(marker.get('uiRelease') == UI_RELEASE and marker.get('apiVersion') == API_VERSION
            and marker.get('sourceCommit') == manifest['commit'], 'RELEASE_JSON_MISMATCH')
    html = (patch / PREFIX / 'index.html').read_text()
    references = re.findall(r'(?:src|href)=[\"\']/?(assets/[^\"\']+)[\"\']', html)
    require(references and all(name in relative_names for name in references), 'ENTRY_ASSET_REFERENCE_INVALID')
    return manifest


STATIC_INVENTORY = r'''
import hashlib,json
from pathlib import Path
root=Path('/app/frontend/dist')
items={}
total=0
for p in sorted(root.rglob('*')):
    if p.is_symlink(): raise RuntimeError('Static symlink forbidden')
    if p.is_file():
        h=hashlib.sha256()
        with p.open('rb') as f:
            for b in iter(lambda:f.read(1048576),b''): h.update(b)
        items[p.relative_to(root).as_posix()]=h.hexdigest()
        total+=p.stat().st_size
print(json.dumps({'files':items,'bytes':total}))
'''


def static_inventory() -> dict:
    try:
        return json.loads(run('docker', 'exec', CONTAINER, 'python', '-c', STATIC_INVENTORY,
                              code='STATIC_INVENTORY_FAILED'))
    except ValueError:
        raise DeployError('STATIC_INVENTORY_INVALID') from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, _req, _fp, _code, _msg, _headers, _newurl):
        return None


class PublicChecks:
    def __init__(self):
        self.cookie: str | None = None
        # Do not send credentials through environment-configured proxies.
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def read(self, path: str, body: dict | None = None) -> tuple[bytes, object]:
        require(path.startswith('/') and not path.startswith('//'), 'PUBLIC_PATH_INVALID')
        headers = {'Cache-Control': 'no-cache', 'Accept-Encoding': 'identity'}
        if self.cookie:
            headers['Cookie'] = self.cookie
        data = None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body).encode()
        request = Request(PUBLIC_BASE + path, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=45) as response:
                require(response.status == 200, 'PUBLIC_HTTP_STATUS_FAILED')
                return response.read(), response.headers
        except HTTPError as error:
            # Error bodies and request headers can contain sensitive information.
            raise DeployError('PUBLIC_HTTP_' + str(error.code)) from None
        except (URLError, OSError):
            raise DeployError('PUBLIC_CONNECTION_FAILED') from None

    def json(self, path: str, body: dict | None = None) -> dict:
        raw, _headers = self.read(path, body)
        try:
            result = json.loads(raw)
        except ValueError:
            raise DeployError('PUBLIC_JSON_INVALID') from None
        require(isinstance(result, dict), 'PUBLIC_JSON_NOT_OBJECT')
        return result

    def login(self, env: dict[str, str]) -> None:
        password = env.get('ADMIN_INITIAL_PASSWORD')
        require(password, 'ADMIN_VERIFICATION_CREDENTIAL_MISSING')
        raw, headers = self.read('/api/auth/login', {'username': env.get('ADMIN_USERNAME', 'admin'),
                                                    'password': password})
        cookie = SimpleCookie()
        for value in headers.get_all('Set-Cookie', []):
            cookie.load(value)
        require('cleaner_session' in cookie, 'VERIFICATION_SESSION_MISSING')
        self.cookie = 'cleaner_session=' + cookie['cleaner_session'].value
        try:
            user = json.loads(raw)['user']
        except (ValueError, KeyError, TypeError):
            raise DeployError('VERIFICATION_LOGIN_RESPONSE_INVALID') from None
        require(user.get('mustChangePassword') is False, 'VERIFICATION_ACCOUNT_REQUIRES_PASSWORD_CHANGE')

    def business(self) -> dict:
        require(self.json('/healthz').get('ok') is True, 'HEALTH_FAILED')
        require(self.json('/openapi.json').get('info', {}).get('version') == API_VERSION,
                'API_VERSION_CHANGED')
        me = self.json('/api/auth/me')
        require(isinstance(me.get('user'), dict) and me['user'].get('mustChangePassword') is False,
                'AUTHENTICATED_ACCOUNT_NOT_READY')
        status = self.json('/api/status')
        files = status.get('files')
        require(isinstance(files, list) and files and all(item.get('exists') is True for item in files),
                'REQUIRED_RESOURCE_MISSING')
        require(isinstance(status.get('tasks'), int), 'STATUS_TASK_COUNT_INVALID')
        dictionary = self.json('/api/dictionary?q=%E5%90%8D%E9%83%BD%E5%9B%AD&page=1&pageSize=10')
        require(isinstance(dictionary.get('items'), list) and dictionary.get('total', 0) > 0
                and isinstance(dictionary.get('dictionaryVersion'), int), 'DICTIONARY_READ_FAILED')
        memory = self.json('/api/review-memory/groups')
        require(isinstance(memory.get('items'), list), 'MEMORY_READ_FAILED')
        reports = self.json('/api/reports?page=1&pageSize=1')
        require(isinstance(reports.get('items'), list) and isinstance(reports.get('total'), int),
                'REPORTS_READ_FAILED')
        # Only structural/count evidence; never persist names, phones, or reports.
        return {'authenticated': True, 'apiVersion': API_VERSION, 'statusReadable': True,
                'requiredResourcesPresent': True, 'mainProcessTaskCount': status['tasks'],
                'dictionaryVersion': dictionary['dictionaryVersion'], 'dictionaryReadable': True,
                'memoryReadable': True, 'reportsReadable': True, 'reportCount': reports['total']}

    def verify_files(self, manifest: dict) -> dict:
        checked = {}
        for name, expected in sorted(manifest['files'].items()):
            relative = name.removeprefix(PREFIX)
            raw, _headers = self.read('/' + relative)
            actual = hashlib.sha256(raw).hexdigest()
            require(actual == expected, 'PUBLIC_ASSET_HASH_MISMATCH')
            checked[relative] = actual
        root, _headers = self.read('/')
        require(hashlib.sha256(root).hexdigest() == manifest['files'][PREFIX + 'index.html'],
                'PUBLIC_ROOT_ENTRY_MISMATCH')
        return checked

    def logout(self) -> bool:
        if not self.cookie:
            return True
        try:
            require(self.json('/api/auth/logout', {}).get('ok') is True, 'VERIFICATION_LOGOUT_FAILED')
            return True
        except DeployError:
            return False
        finally:
            self.cookie = None


def write_json(path: Path, value: dict) -> None:
    with path.open('x') as stream:
        os.chmod(path, 0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def atomic_host_write(path: Path, contents: bytes, mode: int) -> None:
    temporary = path.with_name(path.name + '.module-continuity-next')
    require(not temporary.exists(), 'HOST_TEMPORARY_FILE_ALREADY_EXISTS')
    try:
        with temporary.open('xb') as stream:
            os.chmod(temporary, mode)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_container_file(source: Path, relative: str) -> None:
    target = DIST + '/' + relative
    staging = target + '.module-continuity-next'
    run('docker', 'exec', CONTAINER, 'python', '-c',
        'import os,sys; assert not os.path.lexists(sys.argv[1])', staging,
        code='CONTAINER_TEMPORARY_FILE_ALREADY_EXISTS')
    try:
        run('docker', 'cp', str(source), CONTAINER + ':' + staging, code='STAGED_FILE_COPY_FAILED')
        run('docker', 'exec', CONTAINER, 'python', '-c',
            'import os,sys; os.replace(sys.argv[1],sys.argv[2])', staging, target,
            code='ENTRY_ATOMIC_REPLACE_FAILED')
    except DeployError:
        # A partial staging copy must not prevent a later rollback of the entry.
        try:
            run('docker', 'exec', CONTAINER, 'python', '-c',
                'import os,sys; p=sys.argv[1]; os.unlink(p) if os.path.lexists(p) else None', staging,
                code='STAGING_CLEANUP_FAILED')
        except DeployError:
            pass
        raise


def backup_static(directory: Path, inventory: dict) -> dict:
    archive = directory / 'static-before.tar.gz'
    with archive.open('xb') as stream:
        os.chmod(archive, 0o600)
        result = subprocess.run(['docker', 'exec', CONTAINER, 'tar', '-C', '/app/frontend', '-czf', '-', 'dist'],
                                stdout=stream, stderr=subprocess.PIPE, check=False)
    require(result.returncode == 0, 'STATIC_BACKUP_FAILED')
    found = {}
    with tarfile.open(archive, 'r:gz') as tar:
        for member in tar.getmembers():
            path = PurePosixPath(member.name)
            require(not path.is_absolute() and '..' not in path.parts and path.parts[0] == 'dist'
                    and (member.isdir() or member.isfile()), 'STATIC_BACKUP_UNSAFE_MEMBER')
            if member.isfile():
                source = tar.extractfile(member)
                require(source is not None, 'STATIC_BACKUP_FILE_MISSING')
                digest = hashlib.sha256()
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    digest.update(chunk)
                found[path.relative_to('dist').as_posix()] = digest.hexdigest()
    require(found == inventory['files'], 'STATIC_BACKUP_HASH_MISMATCH')
    for relative in ('index.html', 'release.json'):
        if relative in inventory['files']:
            run('docker', 'cp', CONTAINER + ':' + DIST + '/' + relative,
                str(directory / (relative + '.before')), code='ENTRY_BACKUP_FAILED')
            require(sha256_file(directory / (relative + '.before')) == inventory['files'][relative],
                    'ENTRY_BACKUP_HASH_MISMATCH')
    return {'archive': str(archive), 'sha256': sha256_file(archive),
            'fileCount': len(found), 'bytes': archive.stat().st_size}


def build_image(patch: Path, manifest: dict, base: dict) -> dict:
    context = patch / 'deployment-image-context'
    require(not context.exists(), 'IMAGE_CONTEXT_ALREADY_EXISTS')
    context.mkdir(mode=0o700)
    # Copy only static files into the build context: never credentials or backups.
    shutil.copytree(patch / PREFIX, context / PREFIX)
    manifest_hash = sha256_file(patch / 'manifest.json')
    dockerfile = ('FROM ' + EXPECTED_CONFIGURED_IMAGE + '\n'
                  'COPY frontend/dist/ /app/frontend/dist/\n'
                  'LABEL clean.ui.release="' + UI_RELEASE + '"\n'
                  'LABEL clean.ui.manifest-sha256="' + manifest_hash + '"\n'
                  'LABEL org.opencontainers.image.revision="' + manifest['commit'] + '"\n')
    (context / 'Dockerfile').write_text(dockerfile)
    # Do not overwrite an existing tag, even on a retry; review its use first.
    existing = subprocess.run(['docker', 'image', 'inspect', TARGET_IMAGE], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, check=False)
    require(existing.returncode != 0, 'TARGET_IMAGE_ALREADY_EXISTS_REVIEW_REQUIRED')
    run('docker', 'build', '--pull=false', '-t', TARGET_IMAGE, str(context), code='REBUILD_IMAGE_FAILED')
    require(image_info(EXPECTED_CONFIGURED_IMAGE)['Id'] == base['Id'], 'BASE_IMAGE_TAG_CHANGED')
    image = image_info(TARGET_IMAGE)
    labels = image['Config'].get('Labels') or {}
    require(labels.get('clean.ui.release') == UI_RELEASE
            and labels.get('clean.ui.manifest-sha256') == manifest_hash
            and labels.get('org.opencontainers.image.revision') == manifest['commit'],
            'REBUILD_IMAGE_LABEL_MISMATCH')
    return {'tag': TARGET_IMAGE, 'id': image['Id'], 'baseTag': EXPECTED_CONFIGURED_IMAGE,
            'baseId': base['Id'], 'manifestSha256': manifest_hash}


def inventory_only() -> dict:
    """No deletion or broad prune commands exist in this script."""
    processes, _main = protected_processes()
    container_ids = run('docker', 'ps', '-aq', code='CONTAINER_LIST_FAILED').decode().split()
    all_containers = [inspect(container_id) for container_id in container_ids]
    image_lines = run('docker', 'image', 'ls', '--no-trunc', '--format', '{{json .}}',
                      code='IMAGE_LIST_FAILED').decode().splitlines()
    images = []
    for line in image_lines:
        row = json.loads(line)
        if row.get('Repository') != 'housing-cleaner':
            continue
        image_id = row['ID']
        references = [value['Name'].removeprefix('/') for value in all_containers
                      if value['Image'] == image_id]
        images.append({'tag': row['Repository'] + ':' + row['Tag'], 'id': image_id,
                       'containerReferences': references, 'size': row['Size'],
                       'automaticDeletionAllowed': False})
    releases = []
    for directory in sorted((ROOT / 'releases').iterdir()):
        if directory.is_dir() and not directory.is_symlink():
            releases.append({'path': str(directory), 'current': directory == RELEASE,
                             'automaticDeletionAllowed': False})
    disk = shutil.disk_usage(ROOT)
    return {'mode': 'read-only-inventory', 'protectedProcesses': processes, 'images': images,
            'releaseDirectories': releases, 'diskFreeBytes': disk.free,
            'deletionsPerformed': [],
            'reviewRequired': 'Keep current UI, previous complete UI/image, active legacy task chains and worker dependencies; verify every reference before any cleanup.'}


def preflight(patch: Path, manifest: dict) -> tuple:
    require((ROOT / 'current').resolve() == RELEASE, 'CURRENT_RELEASE_CHANGED')
    require(RELEASE.resolve() != patch and RELEASE not in patch.parents,
            'PATCH_MUST_BE_OUTSIDE_CURRENT_RELEASE')
    compose_path = RELEASE / 'compose.release.json'
    compose_before = compose_path.read_bytes()
    compose_mode = compose_path.stat().st_mode & 0o777
    compose = json.loads(compose_before)
    require(compose['services']['app']['image'] == EXPECTED_CONFIGURED_IMAGE,
            'COMPOSE_IMAGE_CHANGED')
    before, main = protected_processes()
    require(before[CONTAINER]['startedAt'] == EXPECTED_STARTED
            and before[CONTAINER]['imageId'] == EXPECTED_RUNNING_IMAGE,
            'MAIN_PROCESS_BASELINE_CHANGED')
    require(environment(main).get('LEGACY_CLEAN_UPSTREAM', '').rstrip('/')
            == 'http://' + LEGACY + ':8765', 'MAIN_LEGACY_LINK_CHANGED')
    old_static = static_inventory()
    require('index.html' in old_static['files'], 'EXISTING_ENTRY_MISSING')
    require(not any(name.endswith('.module-continuity-next') for name in old_static['files']),
            'PREVIOUS_STAGING_FILE_REQUIRES_REVIEW')
    for name, digest in manifest['files'].items():
        relative = name.removeprefix(PREFIX)
        if relative.startswith('assets/') and relative in old_static['files']:
            require(old_static['files'][relative] == digest, 'EXISTING_HASH_ASSET_COLLISION')
    base = image_info(EXPECTED_CONFIGURED_IMAGE)
    package_bytes = sum((patch / name).stat().st_size for name in manifest['files'])
    required_free = max(2 * 1024 ** 3, 3 * (old_static['bytes'] + package_bytes))
    disk_before = shutil.disk_usage(ROOT).free
    require(disk_before > required_free, 'INSUFFICIENT_FREE_DISK')
    return (compose_path, compose_before, compose_mode, compose, before, main,
            old_static, base, disk_before)


def preflight_only(patch: Path, manifest: dict) -> dict:
    (_compose_path, _compose_before, _compose_mode, _compose, before, main,
     old_static, base, disk_before) = preflight(patch, manifest)
    client = PublicChecks()
    result = {'ok': False, 'mode': 'preflight-only', 'uiRelease': UI_RELEASE,
              'sourceCommit': manifest['commit'], 'protectedProcessesBefore': before,
              'staticFileCount': len(old_static['files']), 'staticBytes': old_static['bytes'],
              'baseImage': {'tag': EXPECTED_CONFIGURED_IMAGE, 'id': base['Id']},
              'diskFreeBytes': disk_before, 'publicationPerformed': False}
    try:
        client.login(environment(main))
        result['business'] = client.business()
        result['protectedProcessesAfter'] = verify_processes(before)
        result['ok'] = True
    finally:
        result['verificationSessionLoggedOut'] = client.logout()
    if not result['verificationSessionLoggedOut']:
        result['ok'] = False
        result['errorCode'] = 'VERIFICATION_LOGOUT_FAILED'
    return result


def deploy(patch: Path, manifest: dict) -> dict:
    (compose_path, compose_before, compose_mode, compose, before, main,
     old_static, base, disk_before) = preflight(patch, manifest)
    backup = patch / ('deployment-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    backup.mkdir(mode=0o700)
    (backup / 'compose.before.json').write_bytes(compose_before)
    (backup / 'compose.before.json').chmod(0o600)
    client = PublicChecks()
    published = False
    changed_marker = False
    changed_compose = False
    result = {'ok': False, 'uiRelease': UI_RELEASE, 'apiVersion': API_VERSION,
              'sourceCommit': manifest['commit'], 'backupDirectory': str(backup),
              'diskFreeBytesBefore': disk_before, 'protectedProcessesBefore': before,
              'deletionsPerformed': [], 'automaticCleanupPerformed': False}
    try:
        client.login(environment(main))
        result['businessBefore'] = client.business()
        result['staticBackup'] = backup_static(backup, old_static)
        write_json(backup / 'static-before-manifest.json', old_static)
        result['rebuildImage'] = build_image(patch, manifest, base)
        verify_processes(before)
        require(compose_path.read_bytes() == compose_before, 'COMPOSE_CHANGED_DURING_BUILD')
        require(static_inventory() == old_static, 'STATIC_CHANGED_DURING_BUILD')
        # Add new content-addressed files; every old asset remains available to
        # browsers already executing the previous UI, including lazy imports.
        run('docker', 'cp', str(patch / PREFIX / 'assets') + '/.',
            CONTAINER + ':' + DIST + '/assets/', code='ASSET_COPY_FAILED')
        current_static = static_inventory()
        for name, digest in manifest['files'].items():
            relative = name.removeprefix(PREFIX)
            if relative.startswith('assets/'):
                require(current_static['files'].get(relative) == digest, 'COPIED_ASSET_HASH_MISMATCH')
        for relative, digest in old_static['files'].items():
            require(current_static['files'].get(relative) == digest, 'PREVIOUS_STATIC_FILE_CHANGED')
        changed_marker = True
        atomic_container_file(patch / PREFIX / 'release.json', 'release.json')
        # Atomic entry replacement is the publication point.
        published = True
        atomic_container_file(patch / PREFIX / 'index.html', 'index.html')
        compose['services']['app']['image'] = TARGET_IMAGE
        changed_compose = True
        atomic_host_write(compose_path, (json.dumps(compose, indent=2) + '\n').encode(), compose_mode)
        result['publicAssetHashes'] = client.verify_files(manifest)
        result['businessAfter'] = client.business()
        require(result['businessAfter']['dictionaryVersion'] == result['businessBefore']['dictionaryVersion'],
                'DICTIONARY_VERSION_CHANGED_DURING_UI_PUBLICATION')
        result['protectedProcessesAfter'] = verify_processes(before)
        require(image_info(EXPECTED_CONFIGURED_IMAGE)['Id'] == base['Id'], 'ROLLBACK_IMAGE_CHANGED')
        require(sha256_file(backup / 'static-before.tar.gz') == result['staticBackup']['sha256'],
                'ROLLBACK_ARCHIVE_CHANGED')
        result.update({'ok': True, 'taskProcessesNotRestarted': True,
                       'previousAssetsRetained': True, 'rollbackImage': {'tag': EXPECTED_CONFIGURED_IMAGE,
                                                                      'id': base['Id']},
                       'diskFreeBytesAfter': shutil.disk_usage(ROOT).free})
    except Exception as error:
        result['errorCode'] = str(error) if isinstance(error, DeployError) else type(error).__name__
        try:
            if published:
                atomic_container_file(backup / 'index.html.before', 'index.html')
            if changed_marker:
                if 'release.json' in old_static['files']:
                    atomic_container_file(backup / 'release.json.before', 'release.json')
                else:
                    run('docker', 'exec', CONTAINER, 'python', '-c',
                        'from pathlib import Path; Path("/app/frontend/dist/release.json").unlink(missing_ok=True)',
                        code='ROLLBACK_RELEASE_MARKER_REMOVE_FAILED')
            if changed_compose:
                atomic_host_write(compose_path, compose_before, compose_mode)
            restored = static_inventory()['files']
            require(all(restored.get(name) == digest for name, digest in old_static['files'].items()),
                    'ROLLBACK_STATIC_MISMATCH')
            require(compose_path.read_bytes() == compose_before, 'ROLLBACK_COMPOSE_MISMATCH')
            result['protectedProcessesAfter'] = verify_processes(before)
            root, _headers = client.read('/')
            require(hashlib.sha256(root).hexdigest() == old_static['files']['index.html'],
                    'ROLLBACK_PUBLIC_ENTRY_MISMATCH')
            result['rollbackVerified'] = True
        except Exception as rollback_error:
            result['rollbackVerified'] = False
            result['rollbackErrorCode'] = (str(rollback_error) if isinstance(rollback_error, DeployError)
                                           else type(rollback_error).__name__)
    finally:
        result['verificationSessionLoggedOut'] = client.logout()
        # This is a session created solely by this script; no browser cookies or
        # passwords are changed. A failed logout is visible for follow-up.
        write_json(backup / 'deployment-result.json', result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('patch_directory', nargs='?', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-package', action='store_true')
    modes.add_argument('--preflight-only', action='store_true')
    modes.add_argument('--inventory-only', action='store_true')
    args = parser.parse_args()
    try:
        if args.inventory_only:
            require(args.patch_directory is None, 'INVENTORY_TAKES_NO_PATCH_DIRECTORY')
            result = inventory_only()
        else:
            require(args.patch_directory is not None, 'PATCH_DIRECTORY_REQUIRED')
            # Resolve only after rejecting a symlink supplied as the root.
            require(not args.patch_directory.is_symlink(), 'PATCH_DIRECTORY_SYMLINK_FORBIDDEN')
            patch = args.patch_directory.resolve(strict=True)
            manifest = validate_package(patch)
            if args.check_package:
                result = {'ok': True, 'mode': 'package-validation-only', 'uiRelease': UI_RELEASE,
                          'sourceCommit': manifest['commit'], 'fileCount': len(manifest['files']),
                          'manifestSha256': sha256_file(patch / 'manifest.json')}
            elif args.preflight_only:
                result = preflight_only(patch, manifest)
            else:
                result = deploy(patch, manifest)
        print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
        return 0 if result.get('ok', True) else 1
    except Exception as error:
        code = str(error) if isinstance(error, DeployError) else type(error).__name__
        print(json.dumps({'ok': False, 'errorCode': code}, separators=(',', ':')))
        return 1


if __name__ == '__main__':
    sys.exit(main())
