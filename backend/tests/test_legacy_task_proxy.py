import asyncio
import json

import httpx
import pytest

from backend import core
from backend.legacy_task_proxy import LegacyTaskProxyMiddleware, MAX_JSON_BODY, validate_upstream


class Chunks(httpx.AsyncByteStream):
    def __init__(self, parts):
        self.parts = parts
        self.closed = False

    async def __aiter__(self):
        for part in self.parts:
            yield part

    async def aclose(self):
        self.closed = True


class RelayTransport(httpx.AsyncBaseTransport):
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def handle_async_request(self, request):
        self.calls.append(request)
        return await self.handler(request)


async def local_app(scope, receive, send):
    if scope['type'] != 'http':
        return
    body = bytearray()
    while True:
        event = await receive()
        if event['type'] == 'http.disconnect':
            break
        body.extend(event.get('body', b''))
        if not event.get('more_body', False):
            break
    await send({'type': 'http.response.start', 'status': 209, 'headers': [(b'x-server', b'new')]})
    await send({'type': 'http.response.body', 'body': bytes(body), 'more_body': False})


def invoke(app, path, *, method='GET', parts=None, headers=None, query=b'', raw_path=None):
    async def run():
        body_parts = parts or [b'']
        events = [{'type': 'http.request', 'body': part, 'more_body': i + 1 < len(body_parts)} for i, part in enumerate(body_parts)]
        sent = []
        consumed = []

        async def receive():
            event = events.pop(0) if events else {'type': 'http.disconnect'}
            consumed.append(event)
            return event

        async def send(event):
            sent.append(event)

        scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'method': method, 'scheme': 'http',
            'path': path, 'raw_path': raw_path or path.encode(), 'query_string': query,
            'headers': headers or [], 'server': ('new', 8765), 'client': ('127.0.0.1', 1234)}
        await app(scope, receive, send)
        return sent, consumed

    return asyncio.run(run())


def response_body(events):
    return b''.join(event.get('body', b'') for event in events if event['type'] == 'http.response.body')


@pytest.fixture(autouse=True)
def isolated_tasks(monkeypatch):
    monkeypatch.setattr(core, 'TASKS', {'new123': {'id': 'new123'}})
    monkeypatch.setattr(core, 'resolve_download', lambda token: '/new.xlsx' if token == 'new-token' else None)


async def old_echo(request):
    body = await request.aread()
    return httpx.Response(207, headers={'x-server': 'old'}, stream=Chunks([body or b'old']))


def middleware(handler=old_echo, upstream='http://clean-prod-app-1:8765'):
    transport = RelayTransport(handler)
    return LegacyTaskProxyMiddleware(local_app, upstream=upstream, transport=transport), transport


def test_old_and_new_task_paths_keep_queries_and_cookies():
    seen = {}

    async def old(request):
        seen.update(url=request.url, cookie=request.headers.get('cookie'), marker=request.headers.get('x-clean-legacy-forwarded-v5'))
        return httpx.Response(200, stream=Chunks([b'old-result']))

    app, transport = middleware(old)
    query = b'q=%E5%90%8D%E7%A7%B0&groupKey=a%2Bb&page=2&page=3'
    events, _ = invoke(app, '/api/tasks/old123/estate-dictionary', headers=[(b'cookie', b'cleaner_session=secret')], query=query)
    assert events[0]['status'] == 200
    assert seen['url'].host == 'clean-prod-app-1'
    assert seen['url'].query == query
    assert seen['cookie'] == 'cleaner_session=secret'
    assert seen['marker'] == '1'
    events, _ = invoke(app, '/api/tasks/new123/upload')
    assert events[0]['status'] == 209
    assert len(transport.calls) == 1


@pytest.mark.parametrize('path', ['/api/select-sheet', '/api/mapping', '/api/review', '/api/building-review', '/api/building-confirm', '/api/export'])
def test_json_task_operations_preserve_exact_body_and_replay_new_tasks(path):
    app, transport = middleware()
    body = b'{ "taskId" : "old123", "mapping": {"a":"\\u5c0f\\u533a"}, "entrustDate": "2026-10-07" }'
    events, _ = invoke(app, path, method='POST', parts=[body[:13], body[13:]])
    assert events[0]['status'] == 207
    assert response_body(events) == body
    new_body = body.replace(b'old123', b'new123')
    events, consumed = invoke(app, path, method='POST', parts=[new_body[:10], new_body[10:]])
    assert events[0]['status'] == 209
    assert response_body(events) == new_body
    assert len(consumed) == 2  # replay does not ask the ASGI server for a second body
    assert len(transport.calls) == 1


def test_upload_is_streamed_without_buffering_and_response_chunks_are_preserved():
    parts = [b'PK' + b'a' * 8192, b'b' * 8192, b'last']
    uploaded = []
    download = Chunks([b'first-file-chunk', b'second-file-chunk'])

    async def old(request):
        async for chunk in request.stream:
            uploaded.append(chunk)
        return httpx.Response(202, headers={'content-type': 'application/octet-stream'}, stream=download)

    app, _ = middleware(old)
    events, _ = invoke(app, '/api/upload', method='POST', parts=parts,
        headers=[(b'x-task-id', b'old123'), (b'x-filename', b'file.xlsx'), (b'content-length', str(sum(map(len, parts))).encode())])
    assert uploaded == parts
    assert events[0]['status'] == 202
    assert [event['body'] for event in events[1:-1]] == download.parts
    assert download.closed


def test_upload_for_local_task_stays_local():
    app, transport = middleware()
    events, _ = invoke(app, '/api/upload', method='POST', parts=[b'one', b'two'], headers=[(b'x-task-id', b'new123')])
    assert events[0]['status'] == 209
    assert response_body(events) == b'onetwo'
    assert not transport.calls


@pytest.mark.parametrize(('cookie', 'status'), [(None, 401), (b'wrong-owner', 403)])
def test_upstream_auth_and_ownership_errors_are_preserved(cookie, status):
    async def old(request):
        assert request.headers.get('cookie') == (cookie.decode() if cookie else None)
        return httpx.Response(status, headers=[('set-cookie', 'one=1'), ('set-cookie', 'two=2')], stream=Chunks([b'{"error":"denied"}']))

    app, _ = middleware(old)
    events, _ = invoke(app, '/api/tasks/old123/mapping', headers=[(b'cookie', cookie)] if cookie else [])
    assert events[0]['status'] == status
    assert response_body(events) == b'{"error":"denied"}'
    assert [(key, value) for key, value in events[0]['headers'] if key == b'set-cookie'] == [(b'set-cookie', b'one=1'), (b'set-cookie', b'two=2')]


def test_hop_headers_are_removed_and_location_is_not_followed():
    async def old(request):
        assert 'x-hop' not in request.headers
        assert 'connection' not in request.headers
        assert request.headers['host'] == 'clean-prod-app-1:8765'
        return httpx.Response(302, headers=[('location', 'https://example.invalid/output.xlsx'), ('connection', 'x-upstream-hop'),
            ('x-upstream-hop', 'remove'), ('x-keep', 'yes')], stream=Chunks([]))

    app, transport = middleware(old)
    events, _ = invoke(app, '/download/old-token', headers=[(b'host', b'new.example'), (b'connection', b'x-hop, keep-alive'), (b'x-hop', b'remove')])
    assert events[0]['status'] == 302
    headers = dict(events[0]['headers'])
    assert headers[b'location'] == b'https://example.invalid/output.xlsx'
    assert b'connection' not in headers and b'x-upstream-hop' not in headers
    assert headers[b'x-keep'] == b'yes'
    assert len(transport.calls) == 1


def test_download_lookup_uses_local_registry_first():
    app, transport = middleware()
    assert invoke(app, '/download/new-token')[0][0]['status'] == 209
    assert invoke(app, '/download/old-token')[0][0]['status'] == 207
    assert len(transport.calls) == 1


def test_upstream_timeout_is_502_and_mutations_are_not_retried():
    async def timeout(request):
        raise httpx.ReadTimeout('private details must not leak', request=request)

    app, transport = middleware(timeout)
    events, _ = invoke(app, '/api/export', method='POST', parts=[b'{"taskId":"old123"}'])
    assert events[0]['status'] == 502
    assert b'private details' not in response_body(events)
    assert len(transport.calls) == 1


@pytest.mark.parametrize('path', ['/api/task', '/api/auth/me', '/api/dictionary', '/api/phone-detection/tasks/old123', '/api/reports'])
def test_non_task_modules_always_stay_new(path):
    app, transport = middleware()
    events, _ = invoke(app, path, method='POST', parts=[b'{"taskId":"old123"}'])
    assert events[0]['status'] == 209
    assert not transport.calls


def test_disabled_configuration_never_reads_or_limits_json(monkeypatch):
    monkeypatch.delenv('LEGACY_CLEAN_UPSTREAM', raising=False)
    app = LegacyTaskProxyMiddleware(local_app)
    oversized = b'x' * (MAX_JSON_BODY + 1)
    events, _ = invoke(app, '/api/mapping', method='POST', parts=[oversized])
    assert events[0]['status'] == 209
    assert response_body(events) == oversized


def test_invalid_json_stays_local_and_json_limit_is_enforced():
    app, transport = middleware()
    invalid = b'{not-json'
    events, _ = invoke(app, '/api/mapping', method='POST', parts=[invalid])
    assert events[0]['status'] == 209
    assert response_body(events) == invalid
    events, _ = invoke(app, '/api/mapping', method='POST', parts=[b'x' * (MAX_JSON_BODY + 1)])
    assert events[0]['status'] == 413
    assert not transport.calls


def test_proxy_loop_marker_cannot_forward_again():
    app, transport = middleware()
    events, _ = invoke(app, '/api/tasks/old123/mapping', headers=[(b'x-clean-legacy-forwarded', b'1')])
    assert events[0]['status'] == 508
    assert not transport.calls


@pytest.mark.parametrize('url', ['https://legacy:8765', 'http://example.com:8765', 'http://8.8.8.8:8765',
    'http://169.254.169.254', 'http://134744072:8765', 'http://0x08080808:8765',
    'http://user:pass@legacy:8765', 'http://legacy:8765/api', 'http://legacy:8765?next=evil', 'http://legacy:8765#fragment'])
def test_upstream_must_be_fixed_private_http_origin(url):
    with pytest.raises(ValueError, match='私网 HTTP'):
        validate_upstream(url)


def test_private_origin_acceptance_and_encoded_path_cannot_change_host():
    assert str(validate_upstream('http://clean-prod-app-1:8765')) == 'http://clean-prod-app-1:8765/'
    assert validate_upstream('http://10.2.3.4:8765') is not None
    assert validate_upstream('http://[fd00::1]:8765') is not None
    app, transport = middleware()
    events, _ = invoke(app, '/api/tasks/old123/../../auth/me', raw_path=b'/api/tasks/old123/../../auth/me')
    assert events[0]['status'] == 400
    assert not transport.calls


def test_json_task_id_cannot_inject_upstream_path():
    app, transport = middleware()
    body = json.dumps({'taskId': '//other-host/api/task'}).encode()
    events, _ = invoke(app, '/api/review', method='POST', parts=[body])
    assert events[0]['status'] == 209
    assert not transport.calls


@pytest.mark.parametrize("header", [b"x-clean-legacy-forwarded-v5", b"x-clean-legacy-forwarded-v4", b"x-clean-legacy-forwarded-v3", b"x-clean-legacy-forwarded-v2", b"x-clean-legacy-forwarded"])
def test_all_proxy_generations_reject_a_returned_marker(header):
    app, transport = middleware()
    events, _ = invoke(app, '/api/tasks/old123/mapping', headers=[(header, b'1')])
    assert events[0]['status'] == 508
    assert not transport.calls


def test_generation_marker_allows_retained_v19_to_relay_once():
    async def retained(request):
        # v0.2.20 recognizes v4 and forwards to retained v0.2.19 with its own
        # marker. This generation uses v5 and never replays a mutation.
        assert request.headers.get('x-clean-legacy-forwarded') is None
        assert request.headers.get('x-clean-legacy-forwarded-v2') is None
        assert request.headers.get('x-clean-legacy-forwarded-v3') is None
        assert request.headers['x-clean-legacy-forwarded-v5'] == '1'
        assert json.loads(await request.aread()) == {"taskId": "old123"}
        return httpx.Response(200, stream=Chunks([b'{"ok":true}']))
    app, transport = middleware(retained)
    events, _ = invoke(app, '/api/export', method='POST', parts=[b'{"taskId":"old123"}'])
    assert events[0]['status'] == 200
    assert len(transport.calls) == 1
