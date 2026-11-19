# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Tiny HTTP client for CLI, MCP server and hooks (standard library only).

Every response *and* every ``HTTPError`` is closed here (an HTTPError owns the response
socket; leaving it to the garbage collector leaks the fd and raises ResourceWarning).

Credentials never travel further than the URL they were meant for: a request that carries one
(``Authorization``, ``ChatGPT-Account-Id``, ``X-Chaotic-Token``, cookies) never follows a redirect
(urllib would copy every such header to the new host), and it is never sent over plain
``http://`` except to this machine (the loopback daemon), and never through a proxy to this
machine (``127.0.0.1``, ``localhost``, ``::1``: a proxy would see the admin token).
"""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request

MAX_BODY = 8 << 20
CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "chatgpt-account-id",
                                "x-chaotic-token"})


class DaemonUnreachable(RuntimeError):
    pass


class HttpStatusError(RuntimeError):
    """A non-2xx answer, with the body already read and the socket closed."""

    def __init__(self, code: int, reason: str, body: bytes) -> None:
        super().__init__(f"HTTP {code} {reason}")
        self.code = code
        self.reason = reason
        self.body = body


class CredentialRefused(ValueError):
    """A credential-carrying request that would leave the URL it was meant for."""


def _carries_credentials(req) -> bool:
    if not isinstance(req, urllib.request.Request):
        return False
    names = list(req.headers) + list(req.unredirected_hdrs)
    return any(name.lower() in CREDENTIAL_HEADERS for name in names)


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirectWithCredentials(urllib.request.HTTPRedirectHandler):
    """Redirects are followed as usual, except for a request that carries a credential: that one
    stops at the redirect answer (an HttpStatusError with the 3xx code), so the credential is never
    sent to the redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _carries_credentials(req):
            raise urllib.error.HTTPError(req.full_url, code, f"redirect refused for an authenticated "
                                         f"request: {msg}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _LoopbackDirect(urllib.request.ProxyHandler):
    """The environment's proxies, except for a credential-carrying request to this machine, which
    is always sent directly."""

    def proxy_open(self, req, proxy, type):
        if _carries_credentials(req) and _loopback(urllib.parse.urlsplit(req.full_url).hostname):
            return None
        return super().proxy_open(req, proxy, type)


def _opener(context):
    handlers = [_LoopbackDirect(), _NoRedirectWithCredentials()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)


def open_bytes(req, timeout: float, limit: int = MAX_BODY, context=None) -> bytes:
    """urlopen + read, closing everything. Raises HttpStatusError for non-2xx answers (a refused
    redirect included) and CredentialRefused for a credential bound for plain http off this machine."""
    if _carries_credentials(req):
        parts = urllib.parse.urlsplit(req.full_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and _loopback(parts.hostname)):
            raise CredentialRefused(f"credentials are only sent over https (or to this machine): {parts.scheme}://"
                                    f"{parts.hostname}")
    try:
        with _opener(context).open(req, timeout=timeout) as r:
            return r.read(limit)
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                body = exc.read(limit)
            except OSError:
                body = b""
        raise HttpStatusError(exc.code, str(exc.reason), body) from None


def get_json_or_none(url: str, timeout: float = 2.0, limit: int = 1 << 20):
    """GET a loopback JSON endpoint; any failure (down, non-2xx, bad JSON) -> None."""
    try:
        return json.loads(open_bytes(url, timeout, limit).decode())
    except Exception:
        return None


def call(base_url: str, name: str, params: dict | None = None, timeout: float = 50.0,
         token: str | None = None) -> dict:
    """POST one op. ``token`` (the per-boot admin token, see core/admin_token.py) is sent as the
    ``X-Chaotic-Token`` header; only ``admin`` ops need it."""
    data = json.dumps(params or {}).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Chaotic-Token"] = token
    req = urllib.request.Request(f"{base_url}/v1/op/{name}", data=data, method="POST", headers=headers)
    try:
        return json.loads(open_bytes(req, timeout).decode())
    except HttpStatusError as exc:
        try:
            return json.loads(exc.body.decode())
        except ValueError:
            return {"ok": False, "error": f"http_{exc.code}", "message": str(exc)}
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
        raise DaemonUnreachable(str(exc)) from None


def get_json(base_url: str, path: str, timeout: float = 3.0) -> dict:
    try:
        return json.loads(open_bytes(f"{base_url}{path}", timeout).decode())
    except (HttpStatusError, urllib.error.URLError, ConnectionError, TimeoutError, OSError, ValueError) as exc:
        raise DaemonUnreachable(str(exc)) from None
