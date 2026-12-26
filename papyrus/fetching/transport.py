"""Origin-locked HTTPX requests. No ambient proxies, redirects or shared cookies."""

import asyncio
import ipaddress
import logging
import socket
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx
from pydantic import TypeAdapter

from papyrus.core.interfaces import EngineFailure
from papyrus.core.models import HttpURL

_URL = TypeAdapter(HttpURL)
_REDIRECTS = {301, 302, 303, 307, 308}
_PRIVATE_REQUEST = ContextVar("papyrus_private_request", default=False)


def _safe_to_log(record: logging.LogRecord) -> bool:
    # httpcore debug traces can include response headers (including Set-Cookie).
    return not _PRIVATE_REQUEST.get()


def target(url: str, *, site: httpx.URL | None = None) -> httpx.URL:
    """Validate with the same parser that will send the request, including after joins."""
    try:
        parsed = httpx.URL(_URL.validate_python(url))
    except (ValueError, httpx.InvalidURL):
        raise EngineFailure("blocked") from None
    if not parsed.raw_host or parsed.userinfo or b"%" in parsed.raw_host:
        raise EngineFailure("blocked")
    if site is not None and (parsed.scheme, parsed.netloc) != (site.scheme, site.netloc):
        raise EngineFailure("blocked")
    host = parsed.host.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise EngineFailure("blocked")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        _check_ip(address)
    return parsed


def _check_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise EngineFailure("blocked")


async def _pin(url: httpx.URL) -> httpx.URL:
    """Check all DNS answers and connect to a checked literal without a second lookup."""
    results = await asyncio.get_running_loop().getaddrinfo(
        url.raw_host.decode("ascii"),
        url.port or (443 if url.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    if not results:
        raise EngineFailure("internal")
    addresses = [ipaddress.ip_address(info[4][0]) for info in results]
    for address in addresses:
        _check_ip(address)
    # Prefer IPv4 on hosts that advertise IPv6 without a working route.
    return url.copy_with(host=str(min(addresses, key=lambda ip: ip.version)))


async def _read(response: httpx.Response, limit: int) -> bytes:
    # Request identity encoding. Do not feed unbounded compressed input to a decoder.
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise EngineFailure("unsupported")
    length = response.headers.get("content-length")
    if length and (not length.isdecimal() or int(length) > limit):
        raise EngineFailure("unsupported")
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(chunk) > limit - len(data):
            raise EngineFailure("unsupported")
        data.extend(chunk)
    return bytes(data)


@dataclass(frozen=True, slots=True, repr=False)
class Resource:
    url: httpx.URL
    status: int
    headers: httpx.Headers
    data: bytes


class Session:
    """One fetch transaction, including redirects and an optional login."""

    def __init__(
        self,
        site: httpx.URL,
        transport: httpx.AsyncBaseTransport,
        *,
        timeout: float,
        max_bytes: int,
        max_redirects: int,
        cookie: str,
    ) -> None:
        self.site = site
        self.transport = transport
        self.timeout = httpx.Timeout(timeout).as_dict()
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.auth: httpx.BasicAuth | None = None
        self.cookies = httpx.Cookies()
        if cookie:
            for pair in cookie.split(";"):
                name, sep, value = pair.strip().partition("=")
                if not name or not sep or not pair.isascii() or not pair.isprintable():
                    raise EngineFailure("blocked")
                self.cookies.set(name, value)

    async def request(
        self, url: httpx.URL, *, form: dict[str, str] | None = None, byte_limit: int | None = None
    ) -> Resource:
        limit = self.max_bytes if byte_limit is None else min(self.max_bytes, byte_limit)
        seen = set()
        for _ in range(self.max_redirects + 1):
            url = target(str(url), site=self.site)
            if url in seen:
                raise EngineFailure("blocked")
            seen.add(url)
            request = httpx.Request(
                "POST" if form is not None else "GET",
                url,
                data=form,
                headers={"accept-encoding": "identity", "user-agent": "Papyrus/1"},
                extensions={"timeout": self.timeout},
            )
            self.cookies.set_cookie_header(request)
            if self.auth is not None:
                request = next(self.auth.auth_flow(request))
            # A closed MockTransport or ASGI app must never invoke DNS.
            if not isinstance(self.transport, httpx.MockTransport | httpx.ASGITransport):
                request.url = await _pin(url)
                request.extensions["sni_hostname"] = url.raw_host.decode("ascii")
            # The transport API leaves redirects and logging under our control.
            token = _PRIVATE_REQUEST.set(True)
            try:
                response = await self.transport.handle_async_request(request)
                try:
                    request.url = url  # Host and cookie policy use the original authority.
                    response.request = request
                    self.cookies.extract_cookies(response)
                    status = response.status_code
                    if status not in _REDIRECTS:
                        data = await _read(response, limit) if status == 200 else b""
                        return Resource(url, status, response.headers, data)
                    location = response.headers.get("location")
                    if not location or (form is not None and status in {307, 308}):
                        raise EngineFailure("blocked")
                    form = None
                    url = target(urljoin(str(url), location), site=self.site)
                finally:
                    await response.aclose()
            finally:
                _PRIVATE_REQUEST.reset(token)
        raise EngineFailure("blocked")


# Scope suppression to this adapter's tasks, leaving other traffic and logger levels alone.
for _name in ("httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_name).addFilter(_safe_to_log)
