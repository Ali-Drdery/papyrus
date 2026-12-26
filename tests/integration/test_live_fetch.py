"""Loopback API integration using synthetic search results and offline HTTP transports."""

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from benchmarks.adapters import client_for as app_client
from papyrus.api.app import create_app
from papyrus.api.live import live_services, main
from papyrus.discovery import DiscoveryProvider, SearXNGProvider
from papyrus.fetching.http import HttpFetcher

pytestmark = pytest.mark.anyio
FIXTURE = Path(__file__).parents[1] / "fixtures" / "workshop.html"
COMMON = {"contract": "agent-search/1"}
URL = "https://papyrus.invalid/workshop"
INSPECT = {**COMMON, "url": URL, "query": "labels"}


async def public_dns(host, port):
    return ["93.184.216.34"]


def offline_fetcher(calls):
    def handler(request):
        calls.append(request.url)
        return httpx.Response(
            200, headers={"content-type": "text/html"}, content=FIXTURE.read_bytes()
        )

    return HttpFetcher(transport=httpx.MockTransport(handler), resolver=public_dns)


@asynccontextmanager
async def production_client(
    fetcher: HttpFetcher, *providers: DiscoveryProvider
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(live_services(fetcher, providers=providers))
    async with aclosing(fetcher), app_client(app, loopback=False) as client:
        yield client


async def test_inspect_then_open_fetches_once(client_for):
    calls = []
    async with client_for(fetcher=offline_fetcher(calls)) as client:
        outline = (await client.post("/inspect", json=INSPECT)).json()["outline"]
        body = {**COMMON, "url": URL, "slice_id": outline[0]["slice_id"]}
        opened = await client.post("/open", json=body)
    assert opened.status_code == 200 and "blue labels" in opened.json()["content"]
    assert len(calls) == 1


async def test_no_provider_still_allows_direct_inspection():
    calls = []
    async with production_client(offline_fetcher(calls)) as client:
        find = {**COMMON, "query": "labels", "role": None, "freshness": None}
        reply = await client.post("/find", json=find)
        assert reply.status_code == 422 and reply.json()["error"]["code"] == "unsupported"
        assert not calls
        inspected = await client.post("/inspect", json=INSPECT)
        assert inspected.status_code == 200
        assert len(inspected.json()["outline"]) == 1
    assert len(calls) == 1


async def test_production_find_inspect_and_reopen_exact_snapshot():
    url = "https://kiln.invalid/guide%2Fwest?edition=3&line=7&line=8"
    query = "West kiln cooling limit"
    calls = []

    def search(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        assert request.url.params["q"] == query
        assert "cookie" not in request.headers
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://kiln.invalid/map", "title": "Kiln map"},
                    {"url": url, "title": query, "content": "Cooling limits for the west kiln."},
                ]
            },
        )

    def page(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        assert str(request.url) == url
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "cache-control": "no-store"},
            text="""
                <meta name="date" content="2025-08-12">
                <h2>West kiln cooling limit</h2>
                <p>Open the kiln below 60 °C.</p>
                <p>Exception: glazed tiles must cool below 35 °C.</p>
                <h2>Dispatch</h2><p>Cartons leave at noon.</p>
            """,
        )

    provider = SearXNGProvider("https://search.invalid", transport=httpx.MockTransport(search))
    fetcher = HttpFetcher(transport=httpx.MockTransport(page), resolver=public_dns)
    async with production_client(fetcher, provider) as client:
        find = {**COMMON, "query": query, "role": None, "freshness": None}
        found = await client.post("/find", json=find)
        assert found.status_code == 200
        first = found.json()["results"][0]
        assert first["url"] == url and first["trust"] > 0

        inspected = await client.post(
            "/inspect", json={**COMMON, "url": first["url"], "query": query}
        )
        assert inspected.status_code == 200
        assert inspected.json()["warnings"] == []
        item = inspected.json()["outline"][0]
        body = {**COMMON, "url": first["url"], "slice_id": item["slice_id"]}
        opened, repeated = await asyncio.gather(
            client.post("/open", json=body), client.post("/open", json=body)
        )
        assert opened.status_code == repeated.status_code == 200
        assert opened.json() == repeated.json()
        evidence = opened.json()
        assert evidence["slice_id"] == item["slice_id"]
        assert evidence["kind"] == item["kind"] == "section"
        assert evidence["date"] == "2025-08-12" and evidence["warnings"] == []
        assert "below 60 °C." in evidence["content"]
        assert "Exception: glazed tiles must cool below 35 °C." in evidence["content"]
        assert "Cartons" not in evidence["content"]
        account = {"username": "synthetic", "password": "", "login_url": url, "cookie": ""}
        for change in ({"url": url + "&other=1"}, {"account": account}, {"slice_id": "unknown"}):
            wrong = await client.post("/open", json={**body, **change})
            assert wrong.status_code == 404 and wrong.json()["error"]["code"] == "not_found"
    assert calls == ["search.invalid", "kiln.invalid"]


async def test_unverified_source_never_falls_back_to_public_search():
    calls = []

    def empty_search(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(200, json={"results": []})

    provider = SearXNGProvider(
        "https://search.invalid", transport=httpx.MockTransport(empty_search)
    )
    async with production_client(offline_fetcher(calls), provider) as client:
        find = {**COMMON, "query": "kiln", "role": None, "freshness": None}
        source = {"search_url": "https://unknown.invalid/opaque"}
        refused = await client.post("/find", json={**find, "source": source})
        assert refused.status_code == 422 and refused.json()["error"]["code"] == "unsupported"
        assert not calls
        empty = await client.post("/find", json=find)
        assert empty.status_code == 200 and empty.json() == {"results": []}
    assert calls == ["search.invalid"]


@pytest.mark.parametrize(
    ("arguments", "base_url", "port", "browser", "names"),
    [
        ([], "", 8788, False, []),
        (["--port", "8789", "--browser"], "https://search.invalid", 8789, True, ["searxng"]),
        (["--duckduckgo"], "", 8788, False, ["duckduckgo-html"]),
    ],
)
def test_production_cli_selects_only_the_requested_provider(
    monkeypatch, arguments, base_url, port, browser, names
):
    launch = AsyncMock()
    monkeypatch.setattr("papyrus.api.live.serve", launch)
    monkeypatch.setenv("PORT", "8788")
    monkeypatch.setenv("PAPYRUS_SEARXNG_URL", base_url)
    monkeypatch.setattr(sys, "argv", ["papyrus.api.live", *arguments])
    main()
    launch.assert_awaited_once()
    assert launch.await_args.args == (port, browser)
    assert [provider.name for provider in launch.await_args.kwargs["providers"]] == names
