"""Offline fetcher tests with synthetic pages, transports and DNS answers."""

import asyncio
import gzip

import httpx
import pytest

from papyrus.core.interfaces import EngineFailure
from papyrus.core.models import Account
from papyrus.fetching.http import FetchConfig, HttpFetcher
from papyrus.fetching.safety import PinnedBackend

pytestmark = pytest.mark.anyio
URL = "https://site.invalid/page"
ARTICLE = "<html><body><h1>Crates</h1><p>Use blue labels for reusable crates.</p></body></html>"
LOGIN = '<html><body><h1>Sign in</h1><form><input type="password"></form></body></html>'
SHELL = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'


async def public_dns(host, port):
    return ["93.184.216.34"]


def html(body=ARTICLE, status=200, **headers):
    return httpx.Response(status, headers={"content-type": "text/html"} | headers, content=body)


def make(handler=lambda request: html(), **kwargs):
    options = {k: kwargs.pop(k) for k in list(kwargs) if k in FetchConfig.__slots__}
    kwargs.setdefault("resolver", public_dns)
    return HttpFetcher(FetchConfig(**options), transport=httpx.MockTransport(handler), **kwargs)


def account(cookie="session=synthetic", login="https://site.invalid/login"):
    return Account(username="mock", password="synthetic", login_url=login, cookie=cookie)


async def failure(fetcher, url=URL):
    with pytest.raises(EngineFailure) as caught:
        await fetcher.fetch(url, account=None)
    return caught.value.code


async def test_static_page_keeps_requested_url_and_reads_date():
    body = '<meta property="article:published_time" content="2026-05-01T10:00:00Z">' + ARTICLE
    page = await make(lambda r: html(body)).fetch(URL, account=None)
    assert (page.url, page.body, page.media_type, page.date) == (
        URL,
        body,
        "text/html",
        "2026-05-01",
    )
    assert page.warnings == () and len(page.version) == 16


async def test_plain_text_and_gzip():
    response = httpx.Response(
        200,
        headers={"content-type": "text/plain; charset=utf-8", "content-encoding": "gzip"},
        stream=httpx.ByteStream(gzip.compress("قواعد الصناديق".encode())),
    )
    page = await make(lambda r: response).fetch(URL, account=None)
    assert page.body == "قواعد الصناديق" and page.media_type == "text/plain"


async def test_redirect_keeps_url_and_cookie_stays_on_login_origin():
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers.get("cookie")))
        if request.url.path == "/page":
            return httpx.Response(302, headers={"location": "https://other.invalid/final"})
        return html()

    page = await make(handler).fetch(URL, account=account())
    assert page.url == URL
    assert seen == [("site.invalid", "session=synthetic"), ("other.invalid", None)]


async def test_private_redirect_and_loop_are_blocked():
    async def dns(host, port):
        return ["127.0.0.1"] if host == "internal.invalid" else ["93.184.216.34"]

    def to(target):
        return lambda r: httpx.Response(302, headers={"location": target})

    assert await failure(make(to("http://internal.invalid/"), resolver=dns)) == "blocked"
    assert await failure(make(to("/page"))) == "blocked"
    assert await failure(make(to("file:///etc/passwd"))) == "blocked"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "100.100.100.200",
        "0.0.0.0",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "64:ff9b::a00:1",
        "2002:7f00:1::",
    ],
)
async def test_non_public_addresses_never_reach_transport(address):
    async def dns(host, port):
        return ["93.184.216.34", address]

    calls = []
    assert await failure(make(calls.append, resolver=dns)) == "blocked"
    assert not calls


async def test_local_fixture_needs_explicit_permission():
    async def dns(host, port):
        return ["127.0.0.1"]

    url = "http://fixture.invalid:8000/x"
    assert await failure(make(resolver=dns), url) == "blocked"
    allowed = make(resolver=dns, private_origins=frozenset({"fixture.invalid:8000"}))
    assert (await allowed.fetch(url, account=None)).body == ARTICLE


async def test_socket_uses_checked_address():
    connected = []

    class Inner:
        async def connect_tcp(self, host, *args):
            connected.append(host)

    backend = PinnedBackend(Inner(), public_dns, frozenset())
    await backend.connect_tcp("site.invalid", 443)
    assert connected == ["93.184.216.34"]
    real = HttpFetcher()
    assert isinstance(real._transport._pool._network_backend, PinnedBackend)
    await real.aclose()


@pytest.mark.parametrize("url", ["ftp://site.invalid/", "http://user@site.invalid/", "nope"])
async def test_invalid_urls(url):
    assert await failure(make(), url) in {"blocked", "unsupported"}


@pytest.mark.parametrize(
    ("status", "code"),
    [(403, "blocked"), (404, "not_found"), (410, "not_found"), (500, "internal")],
)
async def test_status_errors(status, code):
    assert await failure(make(lambda r: html(status=status))) == code


async def test_transient_errors_retry_once():
    replies = [httpx.ConnectError("synthetic"), html(status=503)]
    calls = []

    def handler(request):
        calls.append(1)
        reply = replies[len(calls) - 1] if len(calls) <= 1 else html()
        if isinstance(reply, Exception):
            raise reply
        return reply

    await make(handler).fetch(URL, account=None)
    assert len(calls) == 2

    def down(request):
        raise httpx.ConnectError("synthetic")

    assert await failure(make(down)) == "internal"


async def test_timeouts():
    def slow(request):
        raise httpx.ReadTimeout("synthetic")

    with pytest.raises(httpx.TimeoutException):
        await make(slow).fetch(URL, account=None)

    async def stall(request):
        await asyncio.sleep(5)

    with pytest.raises(TimeoutError):
        await make(stall, total_timeout=0.01).fetch(URL, account=None)


async def test_size_limits_and_media_types():
    assert await failure(make(lambda r: html("x" * 101), max_bytes=100)) == "unsupported"
    bomb = httpx.Response(
        200,
        headers={"content-type": "text/plain", "content-encoding": "gzip"},
        stream=httpx.ByteStream(gzip.compress(b"0" * 100_000)),
    )
    assert await failure(make(lambda r: bomb, max_bytes=1000)) == "unsupported"
    pdf = httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
    assert await failure(make(lambda r: pdf)) == "unsupported"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (html(LOGIN), "login_required"),
        (html(status=401), "login_required"),
        (html(SHELL), "partial"),
        (html(""), "partial"),
    ],
)
async def test_inaccessible_pages_carry_no_body(response, code):
    page = await make(lambda r: response).fetch(URL, account=None)
    assert page.body == "" and [w.code for w in page.warnings] == [code]


async def test_article_with_login_box_is_still_content():
    body = f"<article>{'Real evidence. ' * 30}</article>" + LOGIN
    assert (await make(lambda r: html(body)).fetch(URL, account=None)).body == body


async def test_cache_expiry_isolation_and_no_store():
    calls, now = [], [0.0]

    def handler(request):
        calls.append(request.headers.get("cookie"))
        return html()

    fetcher = make(handler, clock=lambda: now[0], cache_ttl=10)
    for who in (None, None, account("a=1"), account("b=2"), account("a=1")):
        await fetcher.fetch(URL, account=who)
    assert calls == [None, "a=1", "b=2"]
    now[0] = 11
    await fetcher.fetch(URL, account=None)
    assert len(calls) == 4

    private = make(lambda r: calls.append(1) or html(**{"cache-control": "no-store"}))
    await private.fetch(URL, account=None)
    await private.fetch(URL, account=None)
    assert len(calls) == 6


async def test_server_cookies_do_not_persist_between_calls():
    seen = []

    def handler(request):
        seen.append(request.headers.get("cookie"))
        return html(**{"set-cookie": "leak=1"})

    fetcher = make(handler, cache_ttl=0)
    await fetcher.fetch(URL, account=None)
    await fetcher.fetch(URL, account=None)
    assert seen == [None, None]


class Renderer:
    def __init__(self, result):
        self.result = result

    async def render(self, url, fetcher, account):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_browser_fallback_success_and_failure():
    good = await make(lambda r: html(SHELL), renderer=Renderer(ARTICLE)).fetch(URL, account=None)
    assert good.body == ARTICLE and not good.warnings
    broken = make(lambda r: html(SHELL), renderer=Renderer(RuntimeError("synthetic")))
    page = await broken.fetch(URL, account=None)
    assert page.body == "" and page.warnings[0].code == "partial"


async def test_json_ld_and_last_modified_dates_are_preserved():
    json_ld = (
        '<script type="application/ld+json">{"datePublished": "2025-07-09"}</script>' + ARTICLE
    )
    assert (await make(lambda r: html(json_ld)).fetch(URL, account=None)).date == "2025-07-09"
    headers = {
        "content-type": "text/html",
        "last-modified": "Wed, 09 Jul 2025 12:00:00 GMT",
    }
    plain = lambda r: httpx.Response(200, headers=headers, content=ARTICLE)  # noqa: E731
    assert (await make(plain).fetch(URL, account=None)).date == "2025-07-09"
