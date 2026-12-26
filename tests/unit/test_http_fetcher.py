"""Synthetic, offline HTTP exchanges. No source credentials or live DNS."""

import asyncio
import logging
from collections import Counter
from urllib.parse import parse_qs

import httpx
import pytest

from papyrus.core.interfaces import EngineFailure, Fetcher
from papyrus.core.models import Account
from papyrus.fetching.http import HTTPFetcher

pytestmark = pytest.mark.anyio
SITE = "https://press.invalid"
URL = SITE + "/one%2Ftwo?part=A&part=B"
HTML = {"content-type": "text/html; charset=utf-8"}
FORM = (
    '<form method="post" action="/session">'
    '<input type="hidden" name="check" value="synthetic">'
    '<input name="member"><input type="password" name="pass"></form>'
)


def account(**overrides: str) -> Account:
    return Account.model_validate(
        {
            "username": "MOCK-A",
            "password": "MOCK-PASS",
            "login_url": SITE + "/login",
            "cookie": "",
            **overrides,
        }
    )


def html(body: str, **headers: str) -> httpx.Response:
    return httpx.Response(200, text=body, headers=HTML | headers)


async def test_exact_source_and_version_after_redirect():
    original = URL.replace("press", "PRESS")
    seen = []
    bodies = iter(["Café", "Café", "Cafés"])

    def handle(request):
        seen.append(request.url.raw_path)
        if request.url.path != "/final":
            return httpx.Response(302, headers={"location": "/final"})
        encoded = (
            '<meta property="article:published_time" content="2024-02-29T07:00:00Z">'
            f"<p>{next(bodies)}</p>"
        ).encode("iso-8859-1")
        return httpx.Response(
            200,
            content=encoded,
            headers={
                "content-type": "Text/HTML; Charset=ISO-8859-1",
                "last-modified": "Sat, 15 Mar 2025 12:00:00 GMT",
            },
        )

    fetcher: Fetcher = HTTPFetcher(transport=httpx.MockTransport(handle), cache_size=0)
    first, second, third = [await fetcher.fetch(original, account=None) for _ in range(3)]
    assert seen == [b"/one%2Ftwo?part=A&part=B", b"/final"] * 3
    assert first == second and third.version != first.version
    assert first.url == original and first.media_type == "text/html"
    assert first.body.endswith("<p>Café</p>") and first.date == "2024-02-29"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (204, "not_found"),
        (401, "blocked"),
        (403, "blocked"),
        (404, "not_found"),
        (410, "not_found"),
        (429, "blocked"),
        (500, "internal"),
        (503, "internal"),
    ],
)
async def test_fixed_http_failures(status, code):
    fetcher = HTTPFetcher(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, text="private reason"))
    )
    with pytest.raises(EngineFailure, match=f"^{code}$"):
        await fetcher.fetch(URL, account=None)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("", "not_found"),
        ("<html><head><title>Title</title></head></html>", "not_found"),
        ("<form>Sign in to continue</form>", "blocked"),
        (FORM, "blocked"),
        ("<main>Loading…</main><script>void 0</script>", "unsupported"),
    ],
)
async def test_empty_and_blocked_documents(body, code):
    fetcher = HTTPFetcher(transport=httpx.MockTransport(lambda _: html(body)))
    with pytest.raises(EngineFailure, match=code):
        await fetcher.fetch(URL, account=None)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/",
        "http://localhost/a",
        "http://127.0.0.1/",
        "https://[::1]/",
        "https://169.254.169.254/",
        "https://10.1.2.3/",
        "https://224.0.0.1/",
        "https://[::ffff:127.0.0.1]/",
        "https://user@press.invalid/",
        "https://press.invalid:0/",
    ],
)
async def test_forbidden_destination_never_requested(url):
    fetcher = HTTPFetcher(transport=httpx.MockTransport(lambda _: pytest.fail("contacted host")))
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(url, account=None)


@pytest.mark.parametrize(
    "location",
    [
        "//other.invalid/",
        "http://press.invalid/",
        "https://press.invalid:444",
        "https://127.0.0.1/",
        "https://press.invalid@other.invalid",
        "file:///tmp/",
        URL,
    ],
)
async def test_disallowed_redirect_or_cycle(location):
    seen = []

    def redirect(request):
        seen.append(request.url)
        return httpx.Response(307, headers={"location": location})

    fetcher = HTTPFetcher(transport=httpx.MockTransport(redirect))
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(URL, account=account(cookie="id=MOCK"))
    assert len(seen) == 1


async def test_resolution_is_checked_and_pinned_on_each_hop(monkeypatch):
    resolutions = iter([["93.184.216.34"], ["93.184.216.34", "192.168.0.4"]])
    seen = []

    async def resolve(host, port, **kwargs):
        assert host == "press.invalid" and port == 443
        return [(None, None, None, None, (ip, port)) for ip in next(resolutions)]

    class Probe(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            seen.append(
                (request.url.host, request.headers["host"], request.extensions["sni_hostname"])
            )
            return httpx.Response(303, headers={"location": "/after"})

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    with pytest.raises(EngineFailure, match="blocked"):
        await HTTPFetcher(transport=Probe()).fetch(URL, account=None)
    assert seen == [("93.184.216.34", "press.invalid", "press.invalid")]


async def test_redirect_limit():
    seen = []

    def redirect(request):
        seen.append(request.url)
        return httpx.Response(302, headers={"location": f"/hop{len(seen)}"})

    fetcher = HTTPFetcher(transport=httpx.MockTransport(redirect), max_redirects=2)
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(URL, account=None)
    assert len(seen) == 3


@pytest.mark.parametrize(
    "headers",
    [
        {"content-length": "20"},
        {},
        {"content-encoding": "gzip"},
    ],
)
async def test_stream_limit_and_close(headers):
    events = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            events.append("start")
            yield b"12345"
            yield b"6"
            pytest.fail("body read past limit")

        async def aclose(self):
            events.append("close")

    fetcher = HTTPFetcher(
        max_bytes=5,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers=headers, stream=Stream())
        ),
    )
    with pytest.raises(EngineFailure, match="unsupported"):
        await fetcher.fetch(URL, account=None)
    assert events == (["close"] if headers else ["start", "close"])


async def test_deadline_interrupts_transport_and_does_not_cache_failure():
    attempts = []

    async def stall(request):
        attempts.append(1)
        if len(attempts) == 1:
            await asyncio.Event().wait()
        return html("<p>Ready</p>")

    fetcher = HTTPFetcher(transport=httpx.MockTransport(stall), timeout=0.2)
    with pytest.raises(TimeoutError):
        await fetcher.fetch(URL, account=None)
    assert "Ready" in (await fetcher.fetch(URL, account=None)).body


async def test_httpx_errors_are_redacted_and_not_logged(caplog):
    caplog.set_level(logging.DEBUG)

    def fail(request):
        logging.getLogger("httpcore.http11").debug("MOCK-PASS")
        raise httpx.ConnectError(f"{request.url} MOCK-PASS")

    fetcher = HTTPFetcher(transport=httpx.MockTransport(fail))
    with pytest.raises(EngineFailure, match=r"^internal$") as exc:
        await fetcher.fetch(URL, account=account())
    for value in (URL, "MOCK-PASS"):
        assert value not in caplog.text + str(exc.value)


async def test_per_account_concurrent_cache_and_anonymous_isolation():
    counts: Counter[str | None] = Counter()
    sites = {"id=MOCK-X": "red", "id=MOCK-Y": "blue", None: "public"}

    async def handle(request):
        cookie = request.headers.get("cookie")
        counts[cookie] += 1
        await asyncio.sleep(0)
        return html(f"<p>{sites[cookie]}</p>", **{"set-cookie": "only=MOCK-REPLY; Path=/"})

    fetcher = HTTPFetcher(transport=httpx.MockTransport(handle))
    users = [account(cookie="id=MOCK-X"), account(cookie="id=MOCK-Y"), None]
    pages = await asyncio.gather(*(fetcher.fetch(URL, account=user) for user in users * 8))
    assert [p.body for p in pages] == ["<p>red</p>", "<p>blue</p>", "<p>public</p>"] * 8
    assert counts == dict.fromkeys(sites, 1)
    await fetcher.fetch(URL, account=account(cookie="id=MOCK-X", password="MOCK-CHANGED"))
    await fetcher.fetch(URL + "#fragment", account=users[0])
    assert counts["id=MOCK-X"] == 3


@pytest.mark.parametrize("login", ["https://other.invalid/login", "http://press.invalid/login", ""])
async def test_account_must_be_authorized_by_exact_login_origin(login):
    fetcher = HTTPFetcher(transport=httpx.MockTransport(lambda _: pytest.fail("scope leak")))
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(URL, account=account(login_url=login))


async def test_form_auth_is_challenge_based_and_session_is_local():
    submitted = []

    def handle(request):
        if request.url.path == "/login":
            return html(FORM, **{"set-cookie": "nonce=MOCK-CSRF; Path=/"})
        if request.url.path == "/session":
            assert request.method == "POST" and request.headers["cookie"] == "nonce=MOCK-CSRF"
            submitted.append(parse_qs(request.content.decode()))
            return httpx.Response(204, headers={"set-cookie": "active=MOCK-OK; Path=/"})
        if "active=MOCK-OK" in request.headers.get("cookie", ""):
            return html("<p>Permitted text</p>")
        return httpx.Response(401)

    fetcher = HTTPFetcher(transport=httpx.MockTransport(handle))
    assert "Permitted" in (await fetcher.fetch(URL, account=account())).body
    assert submitted == [{"member": ["MOCK-A"], "pass": ["MOCK-PASS"], "check": ["synthetic"]}]
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(URL, account=None)


async def test_basic_auth_only_after_explicit_challenge():
    steps = []

    def handle(request):
        steps.append(request.headers.get("authorization", "").startswith("Basic "))
        if steps[-1]:
            return html("<p>Authorized.</p>")
        return httpx.Response(401, headers={"www-authenticate": 'Basic realm="MOCK"'})

    fetcher = HTTPFetcher(transport=httpx.MockTransport(handle))
    await fetcher.fetch(URL, account=account(login_url=URL))
    assert steps == [False, True]


async def test_credentials_never_posted_to_another_origin():
    def handle(request):
        assert request.method == "GET"
        return html(FORM.replace("/session", "https://other.invalid/collect"))

    fetcher = HTTPFetcher(transport=httpx.MockTransport(handle))
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(URL, account=account())


@pytest.mark.parametrize("control", ["no-cache", "private, no-store", "max-age=0"])
async def test_cache_directives_block_reuse(control):
    texts = iter(["one", "two"])
    fetcher = HTTPFetcher(
        transport=httpx.MockTransport(lambda _: html(next(texts), **{"cache-control": control}))
    )
    assert [(await fetcher.fetch(URL, account=None)).body for _ in range(2)] == ["one", "two"]


@pytest.mark.skipif(not hasattr(asyncio, "start_unix_server"), reason="Unix socket required")
async def test_real_httpx_transport_over_local_socket(tmp_path, monkeypatch, caplog):
    """Exercise HTTP/1.1 chunking and Host without external DNS or network requests."""
    caplog.set_level(logging.DEBUG, logger="httpcore")
    caplog.set_level(logging.DEBUG, logger="httpx")
    path = str(tmp_path / "source.sock")
    seen = []

    async def resolve(*args, **kwargs):
        return [(None, None, None, None, ("93.184.216.34", 80))]

    async def serve(reader, writer):
        seen.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n"
            b"Content-Type: text/html\r\nSet-Cookie: trial=MOCK-TRANSPORT\r\n"
            b"Last-Modified: Fri, 28 Feb 2025 10:00:00 GMT\r\n\r\n"
            b"3\r\n<p>\r\n6\r\n10</p>\r\n0\r\n\r\n"
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    async with (
        await asyncio.start_unix_server(serve, path) as server,
        httpx.AsyncHTTPTransport(uds=path, trust_env=False) as transport,
    ):
        assert server.is_serving()
        fetcher = HTTPFetcher(transport=transport)
        page = await fetcher.fetch("http://press.invalid/read?key=MOCK-ROUTE", account=None)
    assert page.body == "<p>10</p>" and page.date == "2025-02-28"
    assert len(seen) == 1 and b"Host: press.invalid\r\n" in seen[0]
    assert b"GET /read?key=MOCK-ROUTE HTTP/1.1" in seen[0]
    assert "MOCK-ROUTE" not in caplog.text and "MOCK-TRANSPORT" not in caplog.text


async def test_ttl_lru_and_revised_document(monkeypatch):
    now = 1.0
    monkeypatch.setattr("papyrus.fetching.http.monotonic", lambda: now)
    responses = iter(["A", "B", "C", "B2", "A2"])
    fetcher = HTTPFetcher(
        transport=httpx.MockTransport(
            lambda _: html(next(responses), **{"cache-control": "max-age=3"})
        ),
        cache_size=2,
        cache_ttl=10,
    )
    first = await fetcher.fetch(SITE + "/a", account=None)
    await fetcher.fetch(SITE + "/b", account=None)
    assert await fetcher.fetch(SITE + "/a", account=None) == first
    await fetcher.fetch(SITE + "/c", account=None)
    assert (await fetcher.fetch(SITE + "/b", account=None)).body == "B2"
    now += 3
    assert (await fetcher.fetch(SITE + "/b", account=None)).body == "A2"


async def test_cancellation_releases_lock_and_slot():
    entered = asyncio.Event()

    async def handle(request):
        if not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        return html("<main>Second call</main>")

    fetcher = HTTPFetcher(transport=httpx.MockTransport(handle), concurrency=1)
    pending = asyncio.create_task(fetcher.fetch(URL, account=None))
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert "Second call" in (await fetcher.fetch(URL, account=None)).body
