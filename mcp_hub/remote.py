"""MCP servers reached at a web address: apps already running here, or online services."""

from __future__ import annotations

import asyncio
import ipaddress
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Mapping

import httpx
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamablehttp_client

_SESSION = "mcp-session-id"


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Endpoint:
    url: str = field(repr=False)  # the address itself can contain a key
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    transport: str = "http"  # or "sse", the older protocol


class _Guard(httpx.AsyncBaseTransport):
    """Keeps one failed request from ending the connection.

    The SDK tears the whole connection down on any HTTP error and leaves the caller
    waiting for a timeout. Here a failure becomes an error answer to that one request,
    and a session the server forgot (the app was restarted) is opened again.
    Redirects can't take the key, or the certificate exception, to another origin.
    """

    def __init__(self, endpoint: Endpoint) -> None:
        url = httpx.URL(endpoint.url)
        self._origin = (url.scheme, url.host, url.port)
        shown_host = f"[{url.host}]" if ":" in url.host else url.host
        self._where = f"{url.scheme}://{shown_host}" + (f":{url.port}" if url.port else "")
        self._local = is_loopback(url.host)
        self._streamable = endpoint.transport == "http"
        # Local apps such as Obsidian make their own certificate. On loopback there is no
        # network for anyone to sit in, so it's accepted there and nowhere else.
        self._inner = httpx.AsyncHTTPTransport(verify=not self._local)
        self._session: str | None = None
        self._hello: bytes | None = None
        self._renewing = asyncio.Lock()

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()  # after a redirect (/mcp to /mcp/) the body is a stream
        if (request.url.scheme, request.url.host, request.url.port) != self._origin:
            return self._fail(request, "The server redirected to another address. Add that address instead.")
        if not self._streamable or request.method != "POST":
            if self._session and _SESSION in request.headers:
                request.headers[_SESSION] = self._session
            return await self._inner.handle_async_request(request)
        try:
            return await self._post(request)
        except httpx.TimeoutException:
            return self._fail(request, f"{self._where} didn't answer in time.")
        except httpx.TransportError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                return self._fail(request, f"The certificate of {self._where} isn't trusted.")
            hint = "Is the app running, with its MCP server switched on?" if self._local else "Check the address."
            return self._fail(request, f"Couldn't connect to {self._where}. {hint}")

    async def _post(self, request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)
        hello = message.get("method") == "initialize"
        if hello:
            self._hello = request.content
            self._session = None
        elif self._session:
            request.headers[_SESSION] = self._session
        used = request.headers.get(_SESSION)

        response = await self._inner.handle_async_request(request)
        if used and not hello and response.status_code in (400, 404):
            body = await response.aread()
            await response.aclose()
            if response.status_code == 404 or b"session" in body.lower():
                await self._renew(request, used)
                if self._session and self._session != used:
                    request.headers[_SESSION] = self._session
                    response = await self._inner.handle_async_request(request)

        status = response.status_code
        if status < 400:
            if hello and status == 200:
                self._session = response.headers.get(_SESSION)
            kind = response.headers.get("content-type", "").lower()
            expects_answer = "method" in message and "id" in message
            if status == 200 and expects_answer and not kind.startswith(("application/json", "text/event-stream")):
                await response.aclose()
                return self._fail(
                    request, f"{self._where} answered, but not as an MCP server. The path often ends in /mcp."
                )
            return response

        await response.aclose()
        if status in (401, 403):
            reason = f"{self._where} refused the key ({status}). Copy the API key again and check it's complete."
            if not self._local:
                reason += " If the service signs in through a browser, paste: npx -y mcp-remote <its address>"
        elif status in (404, 405):
            reason = f"There's no MCP server at that path on {self._where} ({status}). The path often ends in /mcp."
        else:
            reason = f"{self._where} answered with error {status}."
        return self._fail(request, reason)

    async def _renew(self, request: httpx.Request, stale: str) -> None:
        async with self._renewing:
            if self._session != stale or self._hello is None:
                return  # another request already did it
            headers = {
                key: value
                for key, value in request.headers.items()
                if key.lower() not in (_SESSION, "content-length", "mcp-protocol-version")
            }

            async def send(content: bytes, extra: dict[str, str]) -> httpx.Response:
                sent = httpx.Request(
                    "POST", request.url, headers={**headers, **extra}, content=content, extensions=request.extensions
                )
                response = await self._inner.handle_async_request(sent)
                await response.aread()
                await response.aclose()
                return response

            response = await send(self._hello, {})
            session = response.headers.get(_SESSION)
            if response.status_code != 200 or not session:
                return
            extra = {_SESSION: session}
            if version := request.headers.get("mcp-protocol-version"):
                extra["mcp-protocol-version"] = version
            await send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}', extra)
            self._session = session

    def _fail(self, request: httpx.Request, reason: str) -> httpx.Response:
        if not self._streamable or request.method != "POST":
            return httpx.Response(502, text=reason, request=request)
        message = json.loads(request.content)
        if "method" not in message or "id" not in message:
            return httpx.Response(202, request=request)  # nothing is waiting for an answer
        error = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": reason}}
        return httpx.Response(200, json=error, request=request)


@asynccontextmanager
async def open_remote(endpoint: Endpoint) -> AsyncIterator[tuple[Any, Any]]:
    def client(
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.AsyncClient:
        read = timeout.read if timeout else 300.0
        return httpx.AsyncClient(
            transport=_Guard(endpoint),
            trust_env=False,  # an environment proxy would bypass the guard
            follow_redirects=True,
            headers=headers,
            timeout=httpx.Timeout(30.0, connect=10.0, read=read),
            auth=auth,
        )

    options = {"headers": dict(endpoint.headers), "httpx_client_factory": client}
    if endpoint.transport == "sse":
        async with sse_client(endpoint.url, **options) as streams:
            yield streams
    else:
        async with streamablehttp_client(endpoint.url, **options) as (read, write, _):
            yield read, write
