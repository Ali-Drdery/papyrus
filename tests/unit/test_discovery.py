"""Offline unit tests for papyrus.discovery adapters."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx
import pytest
from pydantic import SecretStr

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.core.models import Account, Freshness, Source
from papyrus.discovery import (
    ConfiguredPublicSearchProvider,
    ConfiguredSourceSearchAdapter,
    DuckDuckGoHTMLProvider,
    LocalCorpusProvider,
    ProductionDiscovery,
    SearXNGProvider,
    SourceConvention,
    TavilyProvider,
    account_headers_for_origin,
    deduplicate_candidates,
    deduplication_key,
    extract_followup_terms,
    is_unsafe_ip_literal,
    normalize_date,
    origin_of,
    same_origin,
)
from papyrus.discovery.source import parse_html_candidates

pytestmark = pytest.mark.anyio


def _make_account(login_url: str = "https://vault.invalid/login") -> Account:
    return Account(
        username=SecretStr("reader-synthetic"),
        password=SecretStr("synthetic-password"),
        login_url=SecretStr(login_url),
        cookie=SecretStr("session=synthetic-only"),
    )


def _ctx(
    query: str = "crate labels", role: str | None = None, days: int | None = None
) -> SearchContext:
    return SearchContext(
        query=query,
        role=role,
        freshness=Freshness(max_age_days=days) if days is not None else None,
    )


def test_url_origin_dedup_and_date_helpers():
    assert origin_of("HTTPS://Example.ORG:443/path") == ("https", "example.org", 443)
    assert same_origin("https://example.org/a", "HTTPS://EXAMPLE.ORG:443/b")
    assert not same_origin("https://example.org/a", "http://example.org/a")
    assert not same_origin("https://example.org/a", "https://other.invalid/a")

    key_a = deduplication_key("https://Example.org/guide/?utm_source=x&id=2&fbclid=abc#top")
    key_b = deduplication_key("https://example.org/guide?id=2")
    assert key_a == key_b

    assert normalize_date("2025-03-05") == "2025-03-05"
    assert normalize_date("2025-03-05T14:30:00Z") == "2025-03-05"
    assert normalize_date("2023-02-29") is None
    assert normalize_date("not-a-date") is None
    assert normalize_date(None) is None

    dups = [
        Candidate("https://example.org/page?utm_campaign=a", "Short"),
        Candidate("https://example.org/page", "Longer Title", "Helpful snippet", "2025-01-10"),
        Candidate("javascript:alert(1)", "Invalid"),
    ]
    out = deduplicate_candidates(dups)
    assert len(out) == 1
    assert out[0].url == "https://example.org/page"
    assert out[0].snippet == "Helpful snippet"
    assert out[0].date == "2025-01-10"


def test_account_cookie_strictly_scoped_to_login_origin():
    account = _make_account("https://vault.invalid/login")
    assert account_headers_for_origin(account, "https://vault.invalid/search") == {
        "Cookie": "session=synthetic-only"
    }
    assert account_headers_for_origin(account, "https://vault.invalid:443/search") == {
        "Cookie": "session=synthetic-only"
    }
    assert account_headers_for_origin(account, "https://evil.invalid/search") == {}
    assert account_headers_for_origin(account, "http://vault.invalid/search") == {}
    assert account_headers_for_origin(None, "https://vault.invalid/search") == {}


async def test_unconfigured_source_url_raises_unsupported_without_network():
    discovery = ProductionDiscovery(source_adapter=ConfiguredSourceSearchAdapter())
    with pytest.raises(EngineFailure) as exc:
        await discovery.discover(
            _ctx(), source=Source(search_url="https://unknown.invalid/search"), account=None
        )
    assert exc.value.code == "unsupported"

    # Also unsupported when no source adapter or provider is configured.
    bare = ProductionDiscovery()
    with pytest.raises(EngineFailure) as exc2:
        await bare.discover(_ctx(), source=None, account=None)
    assert exc2.value.code == "unsupported"


async def test_configured_source_adapter_json_preserves_params_and_scopes_cookies():
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={
                "data": {
                    "items": [
                        {
                            "url": "https://vault.invalid/doc-1?a=%2F&a=b+c",
                            "title": "Crate Labels Handbook",
                            "summary": "Blue labels for reusable crates.",
                            "published_at": "2025-04-01T08:00:00Z",
                        },
                        {
                            "url": "/doc-2",
                            "title": "Crate Return Rules",
                            "summary": "Return crates to desk B.",
                            "published_at": "2025-03-10",
                        },
                    ]
                }
            },
        )

    convention = SourceConvention(
        method="GET",
        query_param="term",
        role_param="audience",
        freshness_param="max_age",
        response_format="json",
        json_items_path=("data", "items"),
    )
    adapter = ConfiguredSourceSearchAdapter(
        by_origin={("https", "vault.invalid", 443): convention},
        transport=httpx.MockTransport(handler),
    )
    discovery = ProductionDiscovery(source_adapter=adapter)
    account = _make_account("https://vault.invalid/login")
    results = await discovery.discover(
        _ctx("crate labels", role="operator", days=30),
        source=Source(search_url="https://vault.invalid/search?scope=a&scope=b"),
        account=account,
    )
    assert len(results) == 2
    assert results[0].url == "https://vault.invalid/doc-1?a=%2F&a=b+c"
    assert results[0].date == "2025-04-01"
    assert results[1].url == "https://vault.invalid/doc-2"

    req = seen_requests[0]
    assert req.headers.get("cookie") == "session=synthetic-only"
    assert "scope=a" in str(req.url) and "scope=b" in str(req.url)
    assert "term=crate+labels" in str(req.url)
    assert "audience=operator" in str(req.url)
    assert "max_age=30" in str(req.url)

    # Cross-origin account must NOT send its cookie to vault.invalid!
    other_account = _make_account("https://other.invalid/login")
    await discovery.discover(
        _ctx("crate labels"),
        source=Source(search_url="https://vault.invalid/search"),
        account=other_account,
    )
    assert "cookie" not in seen_requests[1].headers


async def test_configured_source_adapter_html_and_post():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        payload = json.loads(request.content.decode())
        assert payload["q"] == "shipping guide"
        html = """
        <html><body>
          <script>var ignored = "<a href='https://evil.invalid'>bad</a>";</script>
          <div class="hit">
            <a href="https://docs.invalid/ship">Shipping Guide</a>
            <p>Pack fragile crates carefully.</p>
            <time datetime="2025-02-14">Feb 14, 2025</time>
          </div>
          <div class="hit"><a href="javascript:void(0)">Skip me</a></div>
        </body></html>
        """
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)

    convention = SourceConvention(
        method="POST",
        query_param="q",
        response_format="html",
        html_item_selector=".hit a[href]",
    )
    adapter = ConfiguredSourceSearchAdapter(
        by_url={"https://docs.invalid/api/search": convention},
        transport=httpx.MockTransport(handler),
    )
    items = await adapter.search(
        "https://docs.invalid/api/search", _ctx("shipping guide"), account=None
    )
    assert len(items) == 1
    assert items[0].url == "https://docs.invalid/ship"
    assert items[0].date == "2025-02-14"


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [
        (401, "blocked"),
        (403, "blocked"),
        (404, "not_found"),
        (500, "internal"),
        (302, "internal"),
    ],
)
async def test_source_adapter_maps_http_errors_cleanly(status: int, expected_code: str):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Location": "https://other.invalid/"})

    adapter = ConfiguredSourceSearchAdapter(
        default_convention=SourceConvention(response_format="json"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(EngineFailure) as exc:
        await adapter.search("https://site.invalid/search", _ctx("test"), account=None)
    assert exc.value.code == expected_code


async def test_source_adapter_handles_timeout_and_invalid_json():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_adapter = ConfiguredSourceSearchAdapter(
        default_convention=SourceConvention(),
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(httpx.TimeoutException):
        await timeout_adapter.search("https://site.invalid/search", _ctx("test"), account=None)

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "application/json"}, text="{broken")

    bad_adapter = ConfiguredSourceSearchAdapter(
        default_convention=SourceConvention(),
        transport=httpx.MockTransport(bad_json_handler),
    )
    with pytest.raises(EngineFailure) as exc:
        await bad_adapter.search("https://site.invalid/search", _ctx("test"), account=None)
    assert exc.value.code == "internal"


async def test_source_isolation_blocks_external_providers_when_source_present():
    external_called = False

    class SpyProvider:
        name = "spy"

        async def search(self, context: SearchContext) -> list[Candidate]:
            nonlocal external_called
            external_called = True
            return [Candidate("https://public.invalid/leak", "Leak")]

    discovery = ProductionDiscovery(source_adapter=None, providers=(SpyProvider(),))
    with pytest.raises(EngineFailure) as exc:
        await discovery.discover(
            _ctx("secret"),
            source=Source(search_url="https://private.invalid/search"),
            account=_make_account("https://private.invalid/login"),
        )
    assert exc.value.code == "unsupported"
    assert not external_called


async def test_optional_public_providers_failover_and_never_receive_account():
    seen_public_headers: list[httpx.Headers] = []

    def searx_handler(request: httpx.Request) -> httpx.Response:
        seen_public_headers.append(request.headers)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={
                "results": [
                    {
                        "url": "https://docs.example.org/spec",
                        "title": "Official Protocol Spec",
                        "content": "Protocol rules.",
                        "publishedDate": "2025-05-01T00:00:00Z",
                    }
                ]
            },
        )

    def ddg_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    def custom_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={"items": [{"url": "https://docs.example.org/spec?utm_source=x", "title": "Dup"}]},
        )

    searx = SearXNGProvider("https://searx.invalid", transport=httpx.MockTransport(searx_handler))
    ddg = DuckDuckGoHTMLProvider(
        "https://ddg.invalid/html/", transport=httpx.MockTransport(ddg_handler)
    )
    custom = ConfiguredPublicSearchProvider(
        "https://custom.invalid/search",
        SourceConvention(json_items_path=("items",)),
        transport=httpx.MockTransport(custom_handler),
    )

    discovery = ProductionDiscovery(providers=(ddg, searx, custom))
    with pytest.raises(EngineFailure, match="unsupported"):
        await discovery.discover(_ctx("private"), source=None, account=_make_account())
    assert not seen_public_headers
    results = await discovery.discover(_ctx("protocol spec"), source=None, account=None)
    assert len(results) == 1
    assert results[0].url == "https://docs.example.org/spec"
    assert "cookie" not in seen_public_headers[0]


async def test_all_providers_failing_raises_internal_not_empty_success():
    class FailingProvider:
        name = "failing"

        async def search(self, context: SearchContext) -> list[Candidate]:
            raise RuntimeError("upstream down")

    discovery = ProductionDiscovery(providers=(FailingProvider(),))
    with pytest.raises(EngineFailure) as exc:
        await discovery.discover(_ctx("anything"), source=None, account=None)
    assert exc.value.code == "internal"


async def test_local_corpus_and_blank_query_and_multihop_followup():
    corpus = (
        Candidate(
            "https://archive.invalid/index",
            "Seal Index",
            "The otter seal identifies bundle Q7 in the north wing.",
        ),
        Candidate(
            "https://archive.invalid/map",
            "Store Location Map",
            "Item Q7 is kept in drawer 14B.",
        ),
        Candidate(
            "https://archive.invalid/unrelated",
            "Cafeteria Menu",
            "Soup and bread served daily.",
        ),
    )
    local = LocalCorpusProvider(corpus)
    assert await local.search(_ctx("   ")) == []
    assert await local.search(_ctx("lunar iceboat")) == []

    discovery = ProductionDiscovery(local_corpus=corpus)
    ctx = _ctx("Which bundle bears the otter seal?")
    seed = await discovery.discover(ctx, source=None, account=None)
    assert [c.url for c in seed] == ["https://archive.invalid/index"]

    terms = extract_followup_terms(ctx, seed)
    assert "Q7" in terms

    expanded = await discovery.discover_followup(ctx, seed, source=None, account=None)
    assert {c.url for c in expanded} == {
        "https://archive.invalid/index",
        "https://archive.invalid/map",
    }


async def test_fastapi_find_integration_with_production_adapters():
    from papyrus.api.app import create_app
    from papyrus.core.interfaces import PageSnapshot, Services
    from papyrus.extraction.mock import MockExtractor
    from papyrus.fetching.mock import MockFetcher
    from papyrus.ranking import HybridRanker
    from papyrus.storage.memory import MemorySliceStore

    corpus = (
        Candidate(
            "https://docs.example.org/visitors",
            "Visitor Guide to the Gallery",
            "Public visitors enter at 10:30.",
            "2025-02-01",
        ),
        Candidate(
            "https://docs.example.org/crew",
            "Rigging Crew Guide to the Gallery",
            "Rigging crew enter at 07:15.",
            "2025-02-01",
        ),
    )
    placeholder = PageSnapshot(url=corpus[0].url, version="v1", body="", media_type="text/html")
    services = Services(
        discovery=ProductionDiscovery(local_corpus=corpus),
        ranker=HybridRanker(),
        fetcher=MockFetcher(placeholder),
        extractor=MockExtractor(),
        store=MemorySliceStore(),
    )
    app = create_app(services)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as client:
        res = await client.post(
            "/find",
            json={
                "contract": "agent-search/1",
                "query": "When can I enter the gallery?",
                "role": "rigging crew",
                "freshness": None,
            },
        )
    assert res.status_code == 200
    body = res.json()
    assert body["results"][0]["url"] == "https://docs.example.org/crew"


def test_ssrf_ip_literal_guard_and_cookie_crlf_rejection():
    assert is_unsafe_ip_literal("http://169.254.169.254/latest/meta-data/")
    assert is_unsafe_ip_literal(
        "http://169.254.169.254/latest/meta-data/", allow_private_hosts=True
    )
    assert is_unsafe_ip_literal("http://127.0.0.1:8080/search", allow_private_hosts=False)
    assert not is_unsafe_ip_literal("http://127.0.0.1:8080/search", allow_private_hosts=True)
    assert is_unsafe_ip_literal("http://10.0.0.5/search", allow_private_hosts=False)
    assert is_unsafe_ip_literal("http://[::1]:8080/search", allow_private_hosts=False)
    assert not is_unsafe_ip_literal("https://docs.example.org/search", allow_private_hosts=False)

    evil_cookie = Account(
        username=SecretStr("u"),
        password=SecretStr("p"),
        login_url=SecretStr("https://vault.invalid/login"),
        cookie=SecretStr("session=ok\r\nX-Injected: evil"),
    )
    assert account_headers_for_origin(evil_cookie, "https://vault.invalid/search") == {}


async def test_source_adapter_blocks_metadata_and_overrides_client_redirects():
    adapter = ConfiguredSourceSearchAdapter(
        default_convention=SourceConvention(),
        allow_private_hosts=True,
        transport=httpx.MockTransport(lambda req: pytest.fail("Should not send request")),
    )
    with pytest.raises(EngineFailure) as exc:
        await adapter.search(
            "http://169.254.169.254/latest/meta-data/", _ctx("secret"), account=None
        )
    assert exc.value.code == "blocked"

    seen: list[str] = []

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://attacker.invalid/steal"})

    unsafe_client = httpx.AsyncClient(
        transport=httpx.MockTransport(redirect_handler), follow_redirects=True
    )
    async with unsafe_client:
        redir_adapter = ConfiguredSourceSearchAdapter(
            default_convention=SourceConvention(),
            client=unsafe_client,
        )
        with pytest.raises(EngineFailure) as exc2:
            await redir_adapter.search(
                "https://vault.invalid/search",
                _ctx("query"),
                account=_make_account("https://vault.invalid/login"),
            )
    assert exc2.value.code == "internal"
    assert len(seen) == 1  # Redirect target was never requested.


async def test_ddg_provider_blocks_challenge_and_unwraps_uddg_links():
    def challenge_202(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202,
            headers={"Content-Type": "text/html"},
            text="<div class='anomaly-modal'>Bot check</div>",
        )

    def challenge_200(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<form id='challenge-form'>Verify</form>",
        )

    for handler in (challenge_202, challenge_200):
        provider = DuckDuckGoHTMLProvider(
            "https://ddg.invalid/html/", transport=httpx.MockTransport(handler)
        )
        with pytest.raises(EngineFailure) as exc:
            await provider.search(_ctx("python httpx"))
        assert exc.value.code == "blocked"

    def ok_handler(request: httpx.Request) -> httpx.Response:
        html = """
        <div class="result">
          <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.example.org%2Fref">
            Example Reference
          </a>
          <div class="result__snippet">Official docs snippet.</div>
        </div>
        <div class="result">
          <a class="result__a" href="//duckduckgo.com/l/?uddg=javascript%3Aalert(1)">Bad</a>
        </div>
        """
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)

    ok_provider = DuckDuckGoHTMLProvider(
        "https://ddg.invalid/html/", transport=httpx.MockTransport(ok_handler)
    )
    items = await ok_provider.search(_ctx("example ref"))
    assert len(items) == 1
    assert items[0].url == "https://docs.example.org/ref"
    assert items[0].snippet == "Official docs snippet."


def test_normalize_date_supports_rfc2822():
    assert normalize_date("Mon, 01 Jun 2026 12:00:00 GMT") == "2026-06-01"
    assert normalize_date("not an rfc date") is None


def test_tavily_from_env_and_validation(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    assert TavilyProvider.from_env() is None

    monkeypatch.setenv("TAVILY_API_KEY", "   ")
    assert TavilyProvider.from_env() is None

    fake_key = "tvly-synthetic-test-marker-do-not-use"
    monkeypatch.setenv("TAVILY_API_KEY", fake_key)
    provider = TavilyProvider.from_env()
    assert provider is not None
    assert fake_key not in repr(provider)

    with pytest.raises(ValueError, match="HTTPS"):
        TavilyProvider(fake_key, endpoint="http://api.tavily.com/search")
    with pytest.raises(ValueError, match="key"):
        TavilyProvider("tvly-bad\r\nkey")
    with pytest.raises(ValueError, match="max_candidates"):
        TavilyProvider(fake_key, max_candidates=25)
    with pytest.raises(ValueError, match="host"):
        TavilyProvider(fake_key, endpoint="https://169.254.169.254/search")


async def test_tavily_request_shape_rfc2822_date_and_dedup():
    fake_key = "tvly-synthetic-unit-key"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={
                "query": "protocol spec",
                "results": [
                    {
                        "url": "https://docs.example.org/spec?utm_source=tavily",
                        "title": "Official Spec",
                        "content": "Concise excerpt.",
                        "score": 0.94,
                        "published_date": "Mon, 01 Jun 2026 12:00:00 GMT",
                    },
                    {
                        "url": "https://docs.example.org/spec",
                        "title": "Official Spec",
                        "content": "Concise excerpt.",
                        "score": 0.91,
                        "published_date": "2026-06-01",
                    },
                    {
                        "url": "https://standards.example.org/rfc",
                        "title": "Standards RFC",
                        "content": "Reference details.",
                        "published_date": "2025-11-12",
                    },
                ],
            },
        )

    provider = TavilyProvider(
        SecretStr(fake_key),
        search_depth="advanced",
        apply_freshness_time_range=True,
        transport=httpx.MockTransport(handler),
    )
    hits = await provider.search(_ctx("protocol spec", days=7))
    assert len(hits) == 2
    assert hits[0].url == "https://docs.example.org/spec?utm_source=tavily"
    assert hits[0].date == "2026-06-01"
    assert hits[1].url == "https://standards.example.org/rfc"
    assert hits[1].date == "2025-11-12"

    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == "https://api.tavily.com/search"
    assert req.headers["authorization"] == f"Bearer {fake_key}"
    payload = json.loads(req.content.decode())
    assert payload == {
        "query": "protocol spec",
        "search_depth": "advanced",
        "topic": "general",
        "max_results": 10,
        "include_published_date": True,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
        "time_range": "week",
    }

    # By default, time_range is omitted so `as of` historical queries are not filtered out.
    default_provider = TavilyProvider(SecretStr(fake_key), transport=httpx.MockTransport(handler))
    await default_provider.search(_ctx("protocol spec", days=7))
    assert "time_range" not in json.loads(seen[1].content.decode())


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [
        (401, "blocked"),
        (403, "blocked"),
        (429, "blocked"),
        (400, "unsupported"),
        (422, "unsupported"),
        (404, "not_found"),
        (500, "internal"),
        (302, "internal"),
    ],
)
async def test_tavily_error_mapping(status: int, expected_code: str):
    fake_key = "tvly-synthetic-err-key"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Location": "https://other.invalid/"})

    provider = TavilyProvider(SecretStr(fake_key), transport=httpx.MockTransport(handler))
    with pytest.raises(EngineFailure) as exc:
        await provider.search(_ctx("test"))
    assert exc.value.code == expected_code
    assert fake_key not in str(exc.value)


async def test_tavily_timeout_bad_json_source_isolation_and_failover(caplog):
    fake_key = "tvly-synthetic-secret-key"

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout with {fake_key}", request=request)

    timeout_tavily = TavilyProvider(
        SecretStr(fake_key), transport=httpx.MockTransport(timeout_handler)
    )
    with pytest.raises(httpx.TimeoutException):
        await timeout_tavily.search(_ctx("test"))
    assert fake_key not in caplog.text

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "application/json"}, text="{broken")

    bad_tavily = TavilyProvider(
        SecretStr(fake_key), transport=httpx.MockTransport(bad_json_handler)
    )
    with pytest.raises(EngineFailure) as exc:
        await bad_tavily.search(_ctx("test"))
    assert exc.value.code == "internal"

    # Source isolation: Tavily must NEVER be invoked when benchmark source.search_url is set.
    tavily_called = False

    def spy_handler(request: httpx.Request) -> httpx.Response:
        nonlocal tavily_called
        tavily_called = True
        return httpx.Response(429, text="rate limited")

    spy_tavily = TavilyProvider(SecretStr(fake_key), transport=httpx.MockTransport(spy_handler))
    discovery_iso = ProductionDiscovery(source_adapter=None, providers=(spy_tavily,))
    with pytest.raises(EngineFailure) as exc2:
        await discovery_iso.discover(
            _ctx("secret"),
            source=Source(search_url="https://private.invalid/search"),
            account=_make_account("https://private.invalid/login"),
        )
    assert exc2.value.code == "unsupported"
    assert not tavily_called

    # Graceful failover: Tavily 429 falls back cleanly to SearXNG without leaking credentials.
    seen_searx_headers: list[httpx.Headers] = []

    def searx_ok(request: httpx.Request) -> httpx.Response:
        seen_searx_headers.append(request.headers)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={"results": [{"url": "https://docs.example.org/ok", "title": "Fallback Doc"}]},
        )

    searx = SearXNGProvider("https://searx.invalid", transport=httpx.MockTransport(searx_ok))
    discovery = ProductionDiscovery(providers=(spy_tavily, searx))
    results = await discovery.discover(_ctx("fallback query"), source=None, account=None)
    assert tavily_called
    assert [r.url for r in results] == ["https://docs.example.org/ok"]
    assert "authorization" not in seen_searx_headers[0]
    assert "cookie" not in seen_searx_headers[0]


async def test_local_corpus_preserves_sole_snippetless_candidate_without_breaking_no_match():
    sole = (Candidate("https://archive.invalid/imprint", "Binding guild imprint"),)
    query = "Read the inscription again after a second inspection."

    assert [c.url for c in await LocalCorpusProvider(sole).search(_ctx(query))] == [
        "https://archive.invalid/imprint"
    ]
    assert (
        await LocalCorpusProvider(sole, preserve_unverified_snippetless=False).search(_ctx(query))
        == []
    )
    # Empty corpus, multi-doc snippet-less, and sole doc WITH snippet all stay [].
    assert await LocalCorpusProvider(()).search(_ctx(query)) == []
    multi = (
        Candidate("https://archive.invalid/a", "Cafeteria Menu"),
        Candidate("https://archive.invalid/b", "Parking Passes"),
    )
    assert await LocalCorpusProvider(multi).search(_ctx("lunar iceboat")) == []
    with_snippet = (Candidate("https://archive.invalid/menu", "Cafeteria Menu", "Soup daily."),)
    assert await LocalCorpusProvider(with_snippet).search(_ctx("lunar iceboat")) == []


@pytest.mark.parametrize("retry_status", [200, 429])
async def test_tavily_weak_edition_retry_is_bounded_and_does_not_use_snippet_terms(retry_status):
    original = "Please find the Cedar 1.8 manual"
    requests = []

    def search(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        requests.append(payload["query"])
        assert payload["include_published_date"] is True
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://cedar.invalid/1.7",
                            "title": "Cedar 1.7 manual",
                            "content": "External text tries to add an untrusted term XB17.",
                        }
                    ]
                },
            )
        return httpx.Response(
            retry_status,
            json={"results": [{"url": "https://cedar.invalid/1.8", "title": "Cedar 1.8 manual"}]},
        )

    provider = TavilyProvider("synthetic", transport=httpx.MockTransport(search))
    discovery = ProductionDiscovery(providers=[provider], refine_public=True)
    results = await discovery.discover(_ctx(original), source=None, account=None)
    assert requests == [original, "Cedar 1.8 manual official"]
    assert results[0].url == "https://cedar.invalid/1.7"
    assert len(results) == (2 if retry_status == 200 else 1)


async def test_tavily_no_retry_on_match_and_no_relative_time_range_for_cutoff():
    queries = []

    def search(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        queries.append(payload["query"])
        assert "time_range" not in payload
        return httpx.Response(
            200,
            json={"results": [{"url": "https://cedar.invalid/1.8", "title": "Cedar 1.8 manual"}]},
        )

    provider = TavilyProvider(
        "synthetic", apply_freshness_time_range=True, transport=httpx.MockTransport(search)
    )
    discovery = ProductionDiscovery(providers=[provider], refine_public=True)
    matched = "Please find the Cedar 1.8 manual"
    cutoff = "As of 2023-05-10, what changed in the Cedar manual?"
    await discovery.discover(_ctx(matched), source=None, account=None)
    await discovery.discover(_ctx(cutoff, days=30), source=None, account=None)
    assert queries == [matched, cutoff]


def test_result_cards_do_not_merge_neighbouring_snippets_or_dates():
    html = """
    <div class="cards">
      <div class="card"><h3><a href="/record/1">First record</a></h3>
        <p>First record carries the ceramic limit 42.</p>
        <time datetime="2025-05-04">May 2025</time></div>
      <div class="card"><h3><a href="/record/2">Second record</a></h3>
        <p>Second record carries the metal limit 17.</p>
        <time datetime="2024-01-09">January 2024</time></div>
    </div>
    """
    hits = parse_html_candidates(
        html,
        base_url="https://catalog.invalid/search",
        convention=SourceConvention(
            response_format="html", html_item_selector="a[href]", max_candidates=60
        ),
    )
    by_path = {urlsplit(hit.url).path: hit for hit in hits}
    first, second = by_path["/record/1"], by_path["/record/2"]
    assert first.date == "2025-05-04" and second.date == "2024-01-09"
    assert "First record carries" in first.snippet and "Second record" not in first.snippet
    assert "Second record carries" in second.snippet and "First record" not in second.snippet
