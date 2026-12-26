"""Bounded asynchronous retrieval for one event loop."""

import asyncio
import hmac
import json
import math
import re
import secrets
from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from time import monotonic
from weakref import WeakValueDictionary

import httpx

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.core.models import Account
from papyrus.fetching.browser import Renderer
from papyrus.fetching.document import Document, decode, login_form
from papyrus.fetching.transport import Resource, Session, target


def _lifetime(headers: httpx.Headers, ceiling: float) -> float:
    control = headers.get("cache-control", "").lower()
    if "no-store" in control or "no-cache" in control or headers.get("vary") == "*":
        return 0
    match = re.search(r'\bmax-age\s*=\s*"?(\d+)', control)
    if match:
        age = headers.get("age", "0")
        return min(ceiling, max(0, int(match[1]) - int(age))) if age.isdecimal() else 0
    return ceiling


async def _retrieve(
    session: Session, login: httpx.URL | None, account: Account | None
) -> tuple[Resource, Document]:
    resource = await session.request(session.site)
    document = None
    if resource.status not in {401, 403}:
        document = await asyncio.to_thread(decode, resource)
        if not document.gated:
            return resource, document

    if not account or not login or not account.username or not account.password:
        raise EngineFailure("blocked")
    # A single challenge-response attempt, never replay credentials after a redirect.
    challenge = resource if resource.url == login else await session.request(login)
    if challenge.status == 401 and re.match(
        r"Basic\b", challenge.headers.get("www-authenticate", ""), re.I
    ):
        session.auth = httpx.BasicAuth(
            account.username.get_secret_value(), account.password.get_secret_value()
        )
    else:
        action, fields = await asyncio.to_thread(login_form, challenge, account)
        result = await session.request(action, form=fields)
        if result.status not in {200, 204}:
            raise EngineFailure("blocked")
    resource = await session.request(session.site)
    document = await asyncio.to_thread(decode, resource)
    if document.gated:
        raise EngineFailure("blocked")
    return resource, document


class HTTPFetcher:
    """Inject a closed HTTPX transport for offline callers. The caller owns its lifetime."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        renderer: Renderer | None = None,
        timeout: float = 12,
        max_bytes: int = 2 * 1024 * 1024,
        max_redirects: int = 4,
        cache_size: int = 32,
        cache_ttl: float = 30,
        concurrency: int = 8,
    ) -> None:
        if (
            not math.isfinite(timeout)
            or not math.isfinite(cache_ttl)
            or timeout <= 0
            or min(max_bytes, concurrency) < 1
            or min(max_redirects, cache_size, cache_ttl) < 0
        ):
            raise ValueError("Invalid fetch limits")
        self._transport = transport
        self._renderer = renderer
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._cache_size = cache_size
        self._cache_ttl = cache_ttl
        self._key = secrets.token_bytes(32)
        self._cache: OrderedDict[bytes, tuple[float, PageSnapshot]] = OrderedDict()
        self._locks: WeakValueDictionary[bytes, asyncio.Lock] = WeakValueDictionary()
        self._slots = asyncio.Semaphore(concurrency)

    async def fetch(self, url: str, *, account: Account | None) -> PageSnapshot:
        try:
            async with asyncio.timeout(self._timeout):
                return await self._fetch(url, account)
        except EngineFailure:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise TimeoutError from None  # API maps timeouts to a fixed 504.
        except Exception:
            raise EngineFailure("internal") from None

    async def _fetch(self, url: str, account: Account | None) -> PageSnapshot:
        site = target(url)
        login = None
        cookie = ""
        scope = [url]
        if account is not None:
            login = target(account.login_url.get_secret_value(), site=site)
            if site.scheme != "https":
                raise EngineFailure("blocked")
            cookie = account.cookie.get_secret_value()
            scope.extend(
                field.get_secret_value()
                for field in (
                    account.username,
                    account.password,
                    account.login_url,
                    account.cookie,
                )
            )
        key = hmac.digest(self._key, json.dumps(scope).encode(), "sha256")
        async with self._locks.setdefault(key, asyncio.Lock()):
            if cached := self._cache.get(key):
                if cached[0] > monotonic():
                    self._cache.move_to_end(key)
                    return cached[1]
                del self._cache[key]
            async with self._slots:
                manager = (
                    nullcontext(self._transport)
                    if self._transport is not None
                    else httpx.AsyncHTTPTransport(trust_env=False)
                )
                async with manager as transport:
                    session = Session(
                        site,
                        transport,
                        timeout=self._timeout,
                        max_bytes=self._max_bytes,
                        max_redirects=self._max_redirects,
                        cookie=cookie,
                    )
                    resource, document = await _retrieve(session, login, account)
                    if document.shell:
                        if self._renderer is None:
                            raise EngineFailure("unsupported")
                        markup = await self._renderer.render(resource, session)
                        if len(markup) > self._max_bytes:
                            raise EngineFailure("unsupported")
                        headers = httpx.Headers(resource.headers)
                        headers["content-type"] = "text/html; charset=utf-8"
                        rendered = replace(resource, headers=headers, data=markup)
                        document = await asyncio.to_thread(decode, rendered)
                        if document.gated:
                            raise EngineFailure("blocked")
                        if document.shell:
                            raise EngineFailure("unsupported")
            # Never send credentials reflected by a source into extraction or storage.
            if account is not None:
                secrets_used = [account.password.get_secret_value(), cookie]
                secrets_used.extend(c.value for c in session.cookies.jar if c.value)
                if any(value and value in document.body for value in secrets_used):
                    raise EngineFailure("blocked")
            revision = json.dumps([document.media_type, document.date]).encode()
            version = sha256(revision + document.body.encode()).hexdigest()
            page = PageSnapshot(url, version, document.body, document.media_type, document.date)
            ttl = _lifetime(resource.headers, self._cache_ttl)
            if self._cache_size and ttl:
                self._cache[key] = (monotonic() + ttl, page)
                if len(self._cache) > self._cache_size:
                    self._cache.popitem(last=False)
            return page
