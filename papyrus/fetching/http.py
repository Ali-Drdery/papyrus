"""Bounded, account-isolated HTTP retrieval behind the shared Fetcher protocol."""

import asyncio
import hmac
import json
import secrets
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit

import httpx

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.core.models import Account, EngineWarning, WarningCode

from .content import analyse, decode
from .pdf import pdf_text
from .safety import PinnedBackend, Resolver, allowed_address, system_resolver

_REDIRECTS = {301, 302, 303, 307, 308}
_TRANSIENT = {429, 502, 503, 504}
_HTML = {"text/html", "application/xhtml+xml"}
_OTHER_TEXT = {"application/json", "application/xml"}


@dataclass(frozen=True, slots=True)
class FetchConfig:
    total_timeout: float = 16.0
    large_total_timeout: float = 50.0
    large_source_urls: frozenset[str] = frozenset()
    request_timeout: float = 8.0
    max_bytes: int = 2 * 1024 * 1024
    enable_pdf: bool = False
    max_pdf_bytes: int = 8 * 1024 * 1024
    max_redirects: int = 5
    retries: int = 1
    cache_ttl: float = 60.0
    cache_entries: int = 64
    # Exact "host:port" values exempt from the public-address rule. Tests only.
    private_origins: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Download:
    status: int
    url: str
    content_type: str
    content: bytes
    cache_control: str
    last_modified: str = ""


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    default = 443 if parts.scheme == "https" else 80
    return parts.scheme, (parts.hostname or "").lower(), parts.port or default


def _warning(code: WarningCode, detail: str) -> EngineWarning:
    return EngineWarning(code=code, detail=detail)


async def _read(response: httpx.Response, limit: int) -> bytes:
    """Read and decompress without ever holding more than limit + 1 output bytes."""
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding not in {"identity", "gzip", "deflate"}:
        raise EngineFailure("unsupported")
    inflate = None if encoding == "identity" else zlib.decompressobj(wbits=47)
    output, received = bytearray(), 0
    try:
        async for chunk in response.stream:
            received += len(chunk)
            if inflate:
                chunk = inflate.decompress(chunk, limit - len(output) + 1)
            output += chunk
            if received > limit or len(output) > limit:
                raise EngineFailure("unsupported")
    except zlib.error:
        raise EngineFailure("internal") from None
    if inflate and received and not inflate.eof:
        raise EngineFailure("internal")
    return bytes(output)


class HttpFetcher:
    """Implements Fetcher. Call aclose() on shutdown.

    Requests go straight to a transport, so there is no shared cookie jar,
    automatic redirect or environment proxy. Only connections are reused.
    """

    def __init__(
        self,
        config: FetchConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = system_resolver,
        renderer=None,
        clock=time.monotonic,
    ) -> None:
        self.config = config or FetchConfig()
        self._resolver = resolver
        self._renderer = renderer
        self._clock = clock
        self._pdf_slots = asyncio.Semaphore(2)
        if transport is None:
            transport = httpx.AsyncHTTPTransport(trust_env=False)
            # HTTPX has no public hook for this. Versions are pinned and a test covers it.
            pool = transport._pool
            pool._network_backend = PinnedBackend(
                pool._network_backend, resolver, self.config.private_origins
            )
        self._transport = transport
        self._scope_key = secrets.token_bytes(32)
        self._cache: OrderedDict[tuple[str, bytes], tuple[float, PageSnapshot]] = OrderedDict()

    async def aclose(self) -> None:
        if self._renderer:
            await self._renderer.aclose()
        await self._transport.aclose()

    def _scope(self, account: Account | None) -> bytes:
        if account is None:
            return b""
        fields = (account.username, account.password, account.login_url, account.cookie)
        encoded = json.dumps([f.get_secret_value() for f in fields]).encode()
        return hmac.digest(self._scope_key, encoded, "sha256")

    async def fetch(self, url: str, *, account: Account | None) -> PageSnapshot:
        key = (url, self._scope(account))
        if entry := self._cache.get(key):
            if entry[0] > self._clock():
                self._cache.move_to_end(key)
                return entry[1]
            del self._cache[key]
        large = url in self.config.large_source_urls
        total = self.config.large_total_timeout if large else self.config.total_timeout
        async with asyncio.timeout(total):
            page, ttl = await self._load(url, account)
        if ttl > 0:
            self._cache[key] = (self._clock() + ttl, page)
            while len(self._cache) > self.config.cache_entries:
                self._cache.popitem(last=False)
        return page

    async def download(
        self, url: str, account: Account | None, *, follow_redirects: bool = True
    ) -> Download:
        """Follow vetted redirects. Also used for every browser subrequest."""
        jar = httpx.Cookies()  # Lives for this call only.
        current = url
        for _ in range(self.config.max_redirects + 1):
            response = await self._send(current, account, jar)
            try:
                location = response.headers.get("location")
                if response.status_code in _REDIRECTS and location:
                    if not follow_redirects:
                        raise EngineFailure("blocked")
                    try:
                        target = str(httpx.URL(current).join(location))
                        if _origin(target) != _origin(current):
                            jar = httpx.Cookies()
                        current = target
                    except (ValueError, httpx.InvalidURL):
                        raise EngineFailure("blocked") from None
                    continue
                content = b""
                if 200 <= response.status_code < 300:
                    media = response.headers.get("content-type", "").partition(";")[0].strip()
                    pdf = self.config.enable_pdf and media.lower() == "application/pdf"
                    limit = self.config.max_pdf_bytes if pdf else self.config.max_bytes
                    content = await _read(response, limit)
                return Download(
                    response.status_code,
                    current,
                    response.headers.get("content-type", ""),
                    content,
                    response.headers.get("cache-control", "").lower(),
                    response.headers.get("last-modified", ""),
                )
            finally:
                await response.aclose()
        raise EngineFailure("blocked")

    async def _send(self, url: str, account: Account | None, jar: httpx.Cookies):
        try:
            parsed = httpx.URL(url)
            parts = urlsplit(url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.host
                or parts.username is not None
                or parts.port == 0
                or "\\" in url
            ):
                raise EngineFailure("blocked")
            origin = _origin(url)
        except (ValueError, httpx.InvalidURL):
            raise EngineFailure("unsupported") from None
        host = parsed.raw_host.decode("ascii")
        await allowed_address(host, origin[2], self._resolver, self.config.private_origins)

        headers = {
            "Host": parsed.netloc.decode("ascii"),
            "User-Agent": "Papyrus/0.1",
            "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5",
            "Accept-Encoding": "gzip, deflate",
        }
        request = httpx.Request("GET", parsed, headers=headers)
        jar.set_cookie_header(request)
        # The supplied cookie goes only to the exact origin of the supplied login page.
        if account and (cookie := account.cookie.get_secret_value()):
            login = account.login_url.get_secret_value()
            try:
                same = _origin(login) == origin and urlsplit(login).username is None
            except ValueError:
                same = False
            if same:
                if any(not (32 <= ord(c) < 127) for c in cookie):
                    raise EngineFailure("unsupported")
                earlier = request.headers.get("cookie")
                request.headers["Cookie"] = f"{cookie}; {earlier}" if earlier else cookie
        request.extensions["timeout"] = httpx.Timeout(self.config.request_timeout).as_dict()

        for attempt in range(self.config.retries + 1):
            last = attempt == self.config.retries
            try:
                response = await self._transport.handle_async_request(request)
            except httpx.TimeoutException:
                raise
            except httpx.TransportError:
                if last:
                    raise EngineFailure("internal") from None
            else:
                response.request = request
                if response.status_code not in _TRANSIENT or last:
                    jar.extract_cookies(response)
                    return response
                await response.aclose()
            await asyncio.sleep(0.2)
        raise EngineFailure("internal")

    async def _load(self, url: str, account: Account | None) -> tuple[PageSnapshot, float]:
        result = await self.download(url, account)
        if result.status == 401:
            return self._withheld(url, "login_required", "The source requires sign-in."), 0
        if result.status in {403, 407, 451}:
            raise EngineFailure("blocked")
        if result.status in {404, 410}:
            raise EngineFailure("not_found")
        if not 200 <= result.status < 300 or result.status == 206:
            raise EngineFailure("internal")

        message = httpx.Response(200, headers={"content-type": result.content_type})
        media = result.content_type.split(";")[0].strip().lower()
        if media == "application/pdf" and self.config.enable_pdf:
            async with self._pdf_slots:
                body = await asyncio.to_thread(pdf_text, result.content, self.config.max_bytes)
            media, lossy = "text/plain", False
        elif media.startswith("text/") or media in _HTML | _OTHER_TEXT:
            body, lossy = decode(result.content, message.charset_encoding)
        else:
            raise EngineFailure("unsupported")
        if "\x00" in body:
            raise EngineFailure("unsupported")

        warnings, declared, kind = [], None, "ok" if body.strip() else "empty"
        if media in _HTML:
            kind, declared = await asyncio.to_thread(analyse, body, result.last_modified)
        if kind == "shell" and self._renderer:
            try:
                rendered = await self._renderer.render(result.url, self, account)
                if len(rendered.encode()) <= self.config.max_bytes:
                    rendered_kind, rendered_date = await asyncio.to_thread(analyse, rendered)
                    if rendered_kind != "shell":
                        body, kind, declared = rendered, rendered_kind, rendered_date
            except Exception:
                # Browser errors can quote private URLs. Keep only the fixed warning below.
                pass
        if kind == "login":
            return self._withheld(url, "login_required", "The page only offers sign-in."), 0
        if kind == "challenge":
            raise EngineFailure("blocked")
        if kind == "shell":
            return self._withheld(url, "partial", "Page needs JavaScript; no text retrieved."), 0
        if kind == "empty":
            return self._withheld(url, "partial", "The page has no readable text."), 0
        if lossy:
            warnings.append(_warning("partial", "Some characters could not be decoded."))

        version = sha256(f"{media}\0{body}".encode()).hexdigest()[:16]
        page = PageSnapshot(url, version, body, media, declared, tuple(warnings))
        control = result.cache_control
        ttl = 0.0 if "no-store" in control or "no-cache" in control else self.config.cache_ttl
        for directive in control.split(","):
            name, _, value = directive.strip().partition("=")
            if name == "max-age" and value.isdigit():
                ttl = min(ttl, float(value))
        return page, ttl

    @staticmethod
    def _withheld(url: str, code: WarningCode, detail: str) -> PageSnapshot:
        return PageSnapshot(url, "withheld", "", "text/plain", warnings=(_warning(code, detail),))
