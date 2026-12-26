"""Exercise the backend through injected services without changing application wiring."""

import asyncio
from collections.abc import Callable
from contextlib import aclosing
from pathlib import Path

import httpx
import pytest

from papyrus.core.models import CONTRACT, OpenResponse
from papyrus.extraction.evidence import EvidenceExtractor
from papyrus.fetching.http import FetchConfig, HttpFetcher
from papyrus.storage.memory import MemorySliceStore

pytestmark = pytest.mark.anyio
SITE = "https://station.invalid"
SOURCE = (Path(__file__).parents[1] / "fixtures/backend/observatory.html").read_text()
URL = SITE + "/notes?edition=1&edition=2"
REQUEST = {"contract": CONTRACT, "url": URL}
ACCOUNT = {
    "username": "MOCK",
    "password": "",
    "login_url": SITE + "/login",
    "cookie": "user=MOCK-FIRST",
}


def offline_fetcher(handler: Callable[[httpx.Request], httpx.Response]) -> HttpFetcher:
    async def resolve(host: str, port: int) -> list[str]:
        assert (host, port) == ("station.invalid", 443)
        return ["93.184.216.34"]

    return HttpFetcher(
        FetchConfig(cache_ttl=0), transport=httpx.MockTransport(handler), resolver=resolve
    )


async def test_open_uses_exact_scoped_snapshot_despite_reinspection_and_eviction(client_for):
    requests = []
    version = SOURCE

    def handle(request):
        requests.append(request.method)
        return httpx.Response(200, text=version, headers={"content-type": "text/html"})

    async with (
        aclosing(offline_fetcher(handle)) as fetcher,
        client_for(
            fetcher=fetcher,
            extractor=EvidenceExtractor(),
            store=MemorySliceStore(capacity=2),
        ) as client,
    ):

        async def inspect():
            response = await client.post(
                "/inspect", json={**REQUEST, "account": ACCOUNT, "query": "upper rack angle"}
            )
            assert response.status_code == 200
            (outline,) = response.json()["outline"]
            assert outline["kind"] == "table"
            assert response.json()["warnings"][0]["code"] == "injection"
            return {**REQUEST, "account": ACCOUNT, "slice_id": outline["slice_id"]}

        original = await inspect()
        first = await client.post("/open", json=original)
        opened = OpenResponse.model_validate_json(first.content)
        assert opened.kind == "table" and opened.date == "2025-06-11"
        assert opened.warnings[0].code == "injection"
        assert opened.content == (
            "Calibration\nMirror alignment\nRack\tAngle (°)\tCondition\n"
            "Lower\t\N{MINUS SIGN}1.25\tDry weather only\nUpper\t+2.50\tNever during frost.\n"
            "Readings exclude drift."
        )
        assert "MOCK" not in first.text
        assert await inspect() == original
        version = SOURCE.replace("+2.50", "+3.75")
        revised = await inspect()
        assert original["slice_id"] != revised["slice_id"]
        assert "+3.75" in (await client.post("/open", json=revised)).json()["content"]
        copies = await asyncio.gather(*(client.post("/open", json=original) for _ in range(12)))
        assert all(r.content == first.content for r in copies)
        for other in [
            {**REQUEST, "slice_id": original["slice_id"]},
            {**original, "url": URL + "#anchor"},
            {**original, "account": {**ACCOUNT, "cookie": "user=MOCK-SECOND"}},
            {**original, "slice_id": "unknown"},
        ]:
            miss = await client.post("/open", json=other)
            assert miss.status_code == 404 and miss.json()["error"]["code"] == "not_found"
        assert requests == ["GET"] * 3
        version = SOURCE.replace("+2.50", "+7.00")
        await inspect()
        assert (await client.post("/open", json=revised)).status_code == 404
        assert (await client.post("/open", json=original)).content == first.content
        assert requests == ["GET"] * 4


async def test_timeout_is_a_fixed_504_without_source_details(client_for):
    def fail(request):
        raise httpx.ReadTimeout(str(request.url))

    async with (
        aclosing(offline_fetcher(fail)) as fetcher,
        client_for(fetcher=fetcher, extractor=EvidenceExtractor()) as client,
    ):
        response = await client.post("/inspect", json={**REQUEST, "query": "platform"})
        assert response.status_code == 504
        assert response.json()["error"]["code"] == "internal" and SITE not in response.text


@pytest.mark.parametrize(
    ("body", "warning"),
    [
        ('<form><input type="password">Sign in</form>', "login_required"),
        ('<div id="app"></div><script>load()</script>', "partial"),
        ("", "partial"),
    ],
)
async def test_withheld_snapshot_has_one_fetch_warning_and_no_evidence(client_for, body, warning):
    def handle(request):
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    async with (
        aclosing(offline_fetcher(handle)) as fetcher,
        client_for(fetcher=fetcher, extractor=EvidenceExtractor()) as client,
    ):
        result = await client.post("/inspect", json={**REQUEST, "query": ""})
        assert result.status_code == 200 and result.json()["outline"] == []
        assert [w["code"] for w in result.json()["warnings"]] == [warning]


async def test_concurrent_inspections_keep_original_selections_without_refetch(client_for):
    requests = 0

    def handle(request):
        nonlocal requests
        requests += 1
        return httpx.Response(200, text=SOURCE, headers={"content-type": "text/html"})

    async with (
        aclosing(offline_fetcher(handle)) as fetcher,
        client_for(fetcher=fetcher, extractor=EvidenceExtractor()) as client,
    ):
        queries = ["platform", "mirror", "solar"] * 3
        outlines = await asyncio.gather(
            *(client.post("/inspect", json={**REQUEST, "query": q}) for q in queries)
        )
        ids = [reply.json()["outline"][0]["slice_id"] for reply in outlines]
        assert ids == ids[:3] * 3 and len(set(ids)) == 3
        assert requests == len(queries)
        replies = await asyncio.gather(
            *(client.post("/open", json={**REQUEST, "slice_id": key}) for key in ids)
        )
        opened = [OpenResponse.model_validate_json(r.content) for r in replies]
        assert [item.kind for item in opened] == ["section", "table", "chart"] * 3
        assert [item.slice_id for item in opened] == ids and opened == opened[:3] * 3
        assert requests == len(queries)
