# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Keep credentials on the URL they were meant for, in every process that runs upstream code.

The vendored upstream modules send the Codex login (``Authorization: Bearer``,
``chatgpt-account-id``) with ``urllib.request.urlopen``.  urllib copies every such header onto a
redirect, whatever host the redirect names.  ``install()`` puts a process-wide opener in place
(no upstream file is edited) under which a request that carries a credential:

* never follows a redirect: the 3xx answer comes back as an ``HTTPError``;
* is never sent over plain ``http://`` except to this machine;
* to this machine (``127.0.0.1``, ``localhost``, ``::1``) never goes through a proxy.

Every path is covered, not only the installed opener: ``urlopen(..., context=...)`` (which builds
its own opener), an opener installed later with ``install_opener()`` and any other
``OpenerDirector`` hand a credential-carrying request to a guarded opener that keeps their TLS
context.  Requests without a credential behave exactly as before.
"""

from __future__ import annotations

import ipaddress
import ssl
import urllib.error
import urllib.parse
import urllib.request

CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "chatgpt-account-id",
                                "x-chaotic-token"})


def carries_credentials(req) -> bool:
    names = list(getattr(req, "headers", {}) or {}) + list(getattr(req, "unredirected_hdrs", {}) or {})
    return any(str(name).lower() in CREDENTIAL_HEADERS for name in names)


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class CredentialGuard(urllib.request.HTTPRedirectHandler):
    """The redirect handler of the guarded opener, plus a check on every outgoing http request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if carries_credentials(req):
            raise urllib.error.HTTPError(req.full_url, code, f"redirect refused for an authenticated request: {msg}",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

    def http_request(self, req):
        if carries_credentials(req) and not _loopback(urllib.parse.urlsplit(req.full_url).hostname):
            raise urllib.error.URLError("credentials are only sent over https (or to this machine)")
        return req


class LoopbackDirect(urllib.request.ProxyHandler):
    """The environment's proxies, except for a credential-carrying request to this machine: that
    one is always sent directly (a proxy would see the token)."""

    def proxy_open(self, req, proxy, type):
        if carries_credentials(req) and _loopback(urllib.parse.urlsplit(req.full_url).hostname):
            return None
        return super().proxy_open(req, proxy, type)


def opener(context: ssl.SSLContext | None = None) -> urllib.request.OpenerDirector:
    handlers = [LoopbackDirect(), CredentialGuard()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    director = urllib.request.build_opener(*handlers)
    director._chaotic_guarded = True
    return director


def _https_context(director) -> ssl.SSLContext | None:
    for handler in getattr(director, "handlers", ()):
        if isinstance(handler, urllib.request.HTTPSHandler):
            return getattr(handler, "_context", None)
    return None


# the unpatched functions, also when this module is imported again after install()
_ORIGINAL_OPEN = getattr(urllib.request.OpenerDirector.open, "__wrapped__", urllib.request.OpenerDirector.open)
_ORIGINAL_URLOPEN = getattr(urllib.request.urlopen, "__wrapped__", urllib.request.urlopen)
_TIMEOUT_DEFAULT = object()


def _guarded_open(self, fullurl, data=None, timeout=_TIMEOUT_DEFAULT, **kwargs):
    if getattr(self, "_chaotic_guarded", False) or not carries_credentials(fullurl):
        args = (fullurl, data) if timeout is _TIMEOUT_DEFAULT else (fullurl, data, timeout)
        return _ORIGINAL_OPEN(self, *args, **kwargs)
    # any other opener (urlopen with a context, a later install_opener, one built by hand):
    # the request goes through a guarded opener that keeps this one's TLS settings
    director = opener(_https_context(self))
    args = (fullurl, data) if timeout is _TIMEOUT_DEFAULT else (fullurl, data, timeout)
    return director.open(*args, **kwargs)


def _urlopen(url, data=None, timeout=_TIMEOUT_DEFAULT, *, context=None, cafile=None, capath=None, **kwargs):
    if context is None and (cafile or capath):
        context = ssl.create_default_context(cafile=cafile, capath=capath)
    if context is not None or carries_credentials(url):
        director = opener(context)
        args = (url, data) if timeout is _TIMEOUT_DEFAULT else (url, data, timeout)
        return director.open(*args, **kwargs)
    args = (url, data) if timeout is _TIMEOUT_DEFAULT else (url, data, timeout)
    return _ORIGINAL_URLOPEN(*args, **kwargs)


_urlopen.__wrapped__ = _ORIGINAL_URLOPEN
_urlopen._chaotic_guarded = True
_guarded_open.__wrapped__ = _ORIGINAL_OPEN
_guarded_open._chaotic_guarded = True


def install() -> None:
    """Guard every urllib path in this process: the installed opener, ``urlopen`` itself (also
    with ``context``/``cafile``/``capath``) and ``OpenerDirector.open`` for any other opener."""
    urllib.request.install_opener(opener())
    if not getattr(urllib.request.urlopen, "_chaotic_guarded", False):
        urllib.request.urlopen = _urlopen
    if not getattr(urllib.request.OpenerDirector.open, "_chaotic_guarded", False):
        urllib.request.OpenerDirector.open = _guarded_open


def uninstall() -> None:
    """Undo ``install()`` (tests)."""
    urllib.request.install_opener(None)
    urllib.request.urlopen = _ORIGINAL_URLOPEN
    urllib.request.OpenerDirector.open = _ORIGINAL_OPEN
