"""Keep a deliberately retained legacy process responsible for its old tasks.

This optional ASGI middleware routes task-bound requests only. Authentication and
task ownership are still checked by the legacy application's normal endpoints.
It never retries mutations and never follows upstream redirects.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from collections.abc import AsyncIterator
from urllib.parse import quote, urlsplit

import httpx
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import core


MAX_JSON_BODY = 1024 * 1024
# A fifth generation marker lets retained v0.2.20 relay its older tasks.
# Any generation marker returning to this process blocks a loop.
FORWARDED_HEADER = b"x-clean-legacy-forwarded-v5"
FOURTH_FORWARDED_HEADER = b"x-clean-legacy-forwarded-v4"
THIRD_FORWARDED_HEADER = b"x-clean-legacy-forwarded-v3"
PREVIOUS_FORWARDED_HEADER = b"x-clean-legacy-forwarded-v2"
OLDEST_FORWARDED_HEADER = b"x-clean-legacy-forwarded"
TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
TASK_PATH = re.compile(r"/api/tasks/([A-Za-z0-9_-]{1,128})/[^\x00-\x1f]*\Z")
DOWNLOAD_PATH = re.compile(r"/download/([A-Za-z0-9_-]{1,128})\Z")
JSON_TASK_PATHS = frozenset({
    "/api/select-sheet", "/api/mapping", "/api/review", "/api/building-review",
    "/api/building-confirm", "/api/export",
})
HOP_HEADERS = frozenset({
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"transfer-encoding", b"upgrade",
})


def validate_upstream(value: str) -> httpx.URL | None:
    """Accept only a fixed private HTTP origin, without credentials or a path."""
    if not value:
        return None
    error = "LEGACY_CLEAN_UPSTREAM 必须为无凭据、无路径的私网 HTTP 服务地址"
    if any(char.isspace() for char in value) or "\\" in value or "%" in value:
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError(error) from None
    if (parsed.scheme != "http" or not host or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError(error)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Docker service names are single-label DNS names, never a public FQDN.
        if (not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", host)
                or host.isdigit() or re.fullmatch(r"0[xX][0-9A-Fa-f]+", host)):
            raise ValueError(error) from None
    else:
        private_ranges = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("fc00::/7"))
        if not address.is_loopback and not any(address.version == network.version and address in network for network in private_ranges):
            raise ValueError(error)
    return httpx.URL(value).copy_with(path="/")


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> bytes | None:
    return next((value for key, value in headers if key.lower() == name), None)


def strip_hop_headers(headers: list[tuple[bytes, bytes]], *, request: bool = False) -> list[tuple[bytes, bytes]]:
    connection_tokens = {
        token.strip().lower()
        for key, value in headers if key.lower() == b"connection"
        for token in value.split(b",") if token.strip()
    }
    blocked = HOP_HEADERS | connection_tokens
    if request:
        blocked |= {b"host", FORWARDED_HEADER, FOURTH_FORWARDED_HEADER, THIRD_FORWARDED_HEADER, PREVIOUS_FORWARDED_HEADER, OLDEST_FORWARDED_HEADER}
    return [(key.lower(), value) for key, value in headers if key.lower() not in blocked]


async def _error(send: Send, status: int, message: str) -> None:
    body = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode()),
    ]})
    await send({"type": "http.response.body", "body": body, "more_body": False})


class LegacyTaskProxyMiddleware:
    """Install with ``app.add_middleware(LegacyTaskProxyMiddleware)``.

    Empty or absent LEGACY_CLEAN_UPSTREAM leaves all application behavior intact.
    The optional transport/timeout parameters support isolated streaming tests.
    """

    def __init__(self, app: ASGIApp, upstream: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 timeout: httpx.Timeout | float | None = None):
        self.app = app
        self.upstream = validate_upstream(os.getenv("LEGACY_CLEAN_UPSTREAM", "") if upstream is None else upstream)
        self.transport = transport
        self.timeout = timeout if timeout is not None else httpx.Timeout(connect=5, read=120, write=120, pool=5)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.upstream is None:
            await self.app(scope, receive, send)
            return
        path, method = scope.get("path", ""), scope.get("method", "GET")
        headers = list(scope.get("headers", []))
        captured: list[Message] = []
        task_id = None
        match = TASK_PATH.fullmatch(path)
        download = DOWNLOAD_PATH.fullmatch(path)
        if match:
            task_id = match.group(1)
        elif path == "/api/upload" and method == "POST":
            value = _header(headers, b"x-task-id")
            if value is not None:
                try:
                    task_id = value.decode("ascii")
                except UnicodeDecodeError:
                    pass
        elif path in JSON_TASK_PATHS and method == "POST":
            declared_size = _header(headers, b"content-length")
            if declared_size and declared_size.isdigit() and (len(declared_size) > 20 or int(declared_size) > MAX_JSON_BODY):
                await _error(send, 413, "清洗操作请求不能超过 1 MiB")
                return
            body = bytearray()
            while True:
                event = await receive()
                captured.append(event)
                if event["type"] == "http.disconnect":
                    break
                if event["type"] != "http.request":
                    continue
                body.extend(event.get("body", b""))
                if len(body) > MAX_JSON_BODY:
                    await _error(send, 413, "清洗操作请求不能超过 1 MiB")
                    return
                if not event.get("more_body", False):
                    break
            try:
                data = json.loads(body)
                if isinstance(data, dict):
                    task_id = data.get("taskId")
            except (ValueError, UnicodeDecodeError):
                pass

        async def replay_receive() -> Message:
            return captured.pop(0) if captured else await receive()

        old_task = isinstance(task_id, str) and TASK_ID.fullmatch(task_id) and task_id not in core.TASKS
        old_download = download is not None and core.resolve_download(download.group(1)) is None
        if not old_task and not old_download:
            await self.app(scope, replay_receive, send)
            return
        if any(_header(headers, name) is not None for name in (FORWARDED_HEADER, FOURTH_FORWARDED_HEADER, THIRD_FORWARDED_HEADER, PREVIOUS_FORWARDED_HEADER, OLDEST_FORWARDED_HEADER)):
            await _error(send, 508, "旧批次转发配置出现循环，请联系管理员")
            return
        await self._forward(scope, replay_receive, send, headers)

    async def _forward(self, scope: Scope, receive: Receive, send: Send,
                       headers: list[tuple[bytes, bytes]]) -> None:
        assert self.upstream is not None
        # copy_with fixes the origin. Request paths can never replace its host.
        raw_path = scope.get("raw_path") or quote(scope["path"], safe="/").encode("ascii")
        # raw_path and query are copied in separate steps: HTTPX interprets a
        # raw_path assignment as replacing the query as well.
        try:
            target = self.upstream.copy_with(raw_path=raw_path).copy_with(query=scope.get("query_string", b""))
        except (httpx.InvalidURL, UnicodeError, ValueError):
            await _error(send, 400, "旧批次请求路径无效")
            return
        if not raw_path.startswith(b"/") or raw_path.startswith(b"//") or target.path != scope["path"]:
            await _error(send, 400, "旧批次请求路径无效")
            return
        request_headers = strip_hop_headers(headers, request=True)
        request_headers.append((FORWARDED_HEADER, b"1"))
        started = False

        async def request_body() -> AsyncIterator[bytes]:
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    raise ClientDisconnect()
                if event["type"] != "http.request":
                    continue
                if event.get("body"):
                    yield event["body"]
                if not event.get("more_body", False):
                    break

        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout,
                                         trust_env=False, follow_redirects=False) as client:
                client.headers.clear()
                request = client.build_request(scope.get("method", "GET"), target,
                    headers=request_headers, content=request_body())
                response = await client.send(request, stream=True)
                try:
                    await send({"type": "http.response.start", "status": response.status_code,
                        "headers": strip_hop_headers(list(response.headers.raw))})
                    started = True
                    async for chunk in response.aiter_raw():
                        await send({"type": "http.response.body", "body": chunk, "more_body": True})
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                finally:
                    await response.aclose()
        except ClientDisconnect:
            return
        except (httpx.HTTPError, OSError):
            if started:
                # Never append a fabricated success or JSON error to a partial file.
                # Raising aborts the response, making truncation visible to clients.
                raise
            await _error(send, 502, "旧批次服务暂时无法连接，已保留原批次，请稍后重试当前操作")
