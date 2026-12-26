"""The real fetcher behind the API, with an offline transport."""

from pathlib import Path

import httpx
import pytest

from papyrus.api.live import live_services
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


async def test_inspect_then_open_fetches_once(client_for):
    calls = []
    async with client_for(fetcher=offline_fetcher(calls)) as client:
        outline = (await client.post("/inspect", json=INSPECT)).json()["outline"]
        body = {**COMMON, "url": URL, "slice_id": outline[0]["slice_id"]}
        opened = await client.post("/open", json=body)
    assert opened.status_code == 200 and "blue labels" in opened.json()["content"]
    assert len(calls) == 1


async def test_live_mode_never_serves_mock_results(client_for):
    services = live_services(offline_fetcher([]))
    adapters = {name: getattr(services, name) for name in services.__dataclass_fields__}
    async with client_for(**adapters) as client:
        find = {**COMMON, "query": "labels", "role": None, "freshness": None}
        for path, body in (("/find", find), ("/inspect", INSPECT)):
            reply = await client.post(path, json=body)
            assert reply.status_code == 422 and reply.json()["error"]["code"] == "unsupported"
