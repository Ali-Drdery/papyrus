import asyncio
from unittest.mock import AsyncMock

import pytest

from papyrus.core.config import Settings
from papyrus.core.interfaces import Discovery, Extraction, Extractor, Fetcher, Ranker, SelectedSlice
from papyrus.core.models import (
    ErrorResponse,
    FindResponse,
    Freshness,
    InspectResponse,
    OpenResponse,
    OutlineSlice,
)

pytestmark = pytest.mark.anyio
COMMON = {"contract": "agent-search/1"}
URL = "https://papyrus.invalid/workshop"
FIND = {**COMMON, "query": "Which labels?", "role": None, "freshness": None}
INSPECT = {**COMMON, "query": FIND["query"], "url": URL}
ACCOUNT = {
    "username": "mock-reader",
    "password": "synthetic-only",
    "login_url": "https://papyrus.invalid/login",
    "cookie": "synthetic-cookie",
}


async def test_fixture_round_trip_and_repeat_open(client):
    found = await client.post("/find", json=FIND)
    assert found.status_code == 200
    assert found.headers["content-type"] == "application/json"
    (result,) = FindResponse.model_validate_json(found.content).results
    assert result.url == URL and result.trust == 0 and "[MOCK]" in result.why
    assert result.title.startswith("[MOCK]")

    inspected = await client.post("/inspect", json=INSPECT)
    assert inspected.status_code == 200
    selection = InspectResponse.model_validate_json(inspected.content)
    assert len(selection.outline) == 2 and selection.warnings[0].code == "other"
    first, second = selection.outline
    assert first.slice_id != second.slice_id
    assert [first.tokens, second.tokens] == [11, 12]
    assert first.slice_id.startswith("mock-")
    assert "blue labels" not in inspected.text

    for item, expected in ((second, "west shelf"), (first, "blue labels"), (second, "west shelf")):
        body = {**COMMON, "url": result.url, "slice_id": item.slice_id}
        opened = await client.post("/open", json=body)
        assert opened.status_code == 200
        evidence = OpenResponse.model_validate_json(opened.content)
        assert evidence.slice_id == item.slice_id and evidence.kind == item.kind
        assert evidence.warnings == selection.warnings
        assert evidence.content.startswith("[MOCK]") and expected in evidence.content
        assert ("west shelf" in evidence.content) != ("blue labels" in evidence.content)
    assert (await client.post("/inspect", json=INSPECT)).content == inspected.content


async def test_open_only_uses_previously_saved_selection(services, client_for):
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.side_effect = services.fetcher.fetch
    extractor = AsyncMock(spec=Extractor)
    extractor.extract.side_effect = services.extractor.extract
    async with client_for(fetcher=fetcher, extractor=extractor) as client:
        reply = await client.post("/inspect", json=INSPECT)
        selected = reply.json()["outline"][0]["slice_id"]
        body = {**COMMON, "url": URL, "slice_id": selected}
        assert (await client.post("/open", json=body)).status_code == 200
        assert (await client.post("/open", json=body)).status_code == 200
        fetcher.fetch.assert_awaited_once_with(URL, account=None)
        extractor.extract.assert_awaited_once()
        assert extractor.extract.await_args.kwargs == {"query": FIND["query"], "token_budget": 512}
        for override in ({"url": URL + "?other=1"}, {"slice_id": "missing"}, {"account": ACCOUNT}):
            response = await client.post("/open", json=body | override)
            assert response.status_code == 404
            assert ErrorResponse.model_validate_json(response.content).error.code == "not_found"


async def test_account_isolation_and_redaction(client, caplog):
    result = await client.post("/find", json=FIND | {"account": ACCOUNT})
    assert result.status_code == 200
    reply = await client.post("/inspect", json=INSPECT | {"account": ACCOUNT})
    body = {**COMMON, "url": URL, "slice_id": reply.json()["outline"][0]["slice_id"]}
    assert (await client.post("/open", json=body)).status_code == 404
    for field in ACCOUNT:
        other = ACCOUNT | {field: "different"}
        assert (await client.post("/open", json=body | {"account": other})).status_code == 404
    opened = await client.post("/open", json=body | {"account": ACCOUNT})
    assert opened.status_code == 200
    bad = await client.post("/find", json=FIND | {"account": ACCOUNT | {"extra": 1}})
    assert bad.status_code == 422
    for value in ACCOUNT.values():
        assert value not in result.text + reply.text + opened.text + bad.text + caplog.text


async def test_source_and_search_context_reach_only_intended_adapters(client_for):
    discovery, ranker = AsyncMock(spec=Discovery), AsyncMock(spec=Ranker)
    discovery.discover.return_value = ()
    ranker.rank.return_value = ()
    source = {"search_url": "https://example.org/S?a=%2F&a=b+c&n=1"}
    body = {
        **FIND,
        "role": "maker",
        "freshness": {"max_age_days": 3},
        "source": source,
        "account": ACCOUNT,
    }
    async with client_for(discovery=discovery, ranker=ranker) as client:
        assert (await client.post("/find", json=body)).json() == {"results": []}
    (context,) = discovery.discover.await_args.args
    args = discovery.discover.await_args.kwargs
    assert args["source"].search_url == source["search_url"]
    assert args["account"].username.get_secret_value() == ACCOUNT["username"]
    assert context.query == FIND["query"] and context.role == "maker"
    assert context.freshness == Freshness(max_age_days=3)
    ranker.rank.assert_awaited_once_with(context, ())
    assert not hasattr(context, "account")


async def test_fixture_support_is_explicit(client):
    source = {"search_url": "https://papyrus.invalid/search"}
    assert (await client.post("/find", json=FIND | {"source": source})).status_code == 200
    assert (await client.post("/find", json=FIND | {"query": ""})).json() == {"results": []}
    unsupported = {"search_url": "https://other.invalid/search"}
    response = await client.post("/find", json=FIND | {"source": unsupported})
    assert response.json()["error"]["code"] == "unsupported"
    missing = await client.post("/inspect", json=INSPECT | {"url": URL + "/unknown"})
    assert missing.json()["error"]["code"] == "not_found"
    assert (await client.post("/find/", json=FIND)).status_code == 404


async def test_local_budget_affects_only_inspection(client_for):
    async with client_for(settings=Settings(evidence_tokens=11)) as client:
        result = (await client.post("/inspect", json=INSPECT)).json()
        assert len(result["outline"]) == 1
        assert "partial" in {warning["code"] for warning in result["warnings"]}
        body = {**COMMON, "url": URL, "slice_id": result["outline"][0]["slice_id"]}
        assert (await client.post("/open", json=body)).status_code == 200
        assert (await client.post("/open", json=body | {"query": "x"})).status_code == 422
        assert (await client.post("/open", json=body | {"token_budget": 10})).status_code == 422


async def test_concurrent_queries_on_one_page_keep_separate_selections(client_for):
    class QueryExtractor:
        async def extract(self, page, *, query, token_budget):
            await asyncio.sleep(0)
            meta = OutlineSlice(slice_id="test-" + query, kind="section", title=query, tokens=1)
            return Extraction((SelectedSlice(meta, query, None),))

    async with client_for(extractor=QueryExtractor()) as client:
        queries = ["red", "green", "yellow"]
        replies = await asyncio.gather(
            *(client.post("/inspect", json=INSPECT | {"query": query}) for query in queries)
        )
        for query, reply in zip(queries, replies, strict=True):
            body = {**COMMON, "url": URL, "slice_id": reply.json()["outline"][0]["slice_id"]}
            assert (await client.post("/open", json=body)).json()["content"] == query


async def test_documented_openapi_models_and_error_envelopes(client):
    schema = (await client.get("/openapi.json")).json()
    assert set(schema["paths"]) == {"/find", "/inspect", "/open"}
    models = schema["components"]["schemas"]
    assert set(models["OpenRequest"]["properties"]) == {"contract", "url", "slice_id", "account"}
    assert set(models["FindRequest"]["required"]) == set(FIND)
    assert set(models["InspectRequest"]["required"]) == set(INSPECT)
    for operations in schema["paths"].values():
        assert set(operations) == {"post"}
        for status, response in operations["post"]["responses"].items():
            if status != "200":
                ref = response["content"]["application/json"]["schema"]["$ref"]
                assert ref == "#/components/schemas/ErrorResponse"
