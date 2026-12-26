import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from papyrus.core.config import Settings
from papyrus.core.interfaces import (
    Discovery,
    EngineFailure,
    Extraction,
    Extractor,
    Fetcher,
    PageSnapshot,
    Ranker,
    SelectedSlice,
    SliceStore,
)
from papyrus.core.models import ErrorResponse, FindResult, OpenResponse, OutlineSlice

pytestmark = pytest.mark.anyio
COMMON = {"contract": "agent-search/1"}
URL = "https://papyrus.invalid/workshop"
FIND = {**COMMON, "query": "labels", "role": None, "freshness": None}
INSPECT = {**COMMON, "url": URL, "query": FIND["query"]}
OPEN = {**COMMON, "url": URL, "slice_id": "s"}
SAMPLE = OutlineSlice(slice_id="s", kind="table", title="Labels", tokens=1)


def assert_error(response, status, code):
    assert response.status_code == status
    assert ErrorResponse.model_validate_json(response.content).error.code == code
    assert len(response.content) < 65536
    assert "synthetic-secret" not in response.text


@pytest.mark.parametrize(
    ("path", "request_body"),
    [
        ("/find", {"contract": "agent-search/1", "query": "notes"}),
        ("/find", FIND | {"contract": "wrong"}),
        ("/find", FIND | {"account": {"password": "synthetic-secret"}}),
        ("/find", FIND | {"source": {"search_url": "file:///etc/"}}),
        ("/inspect", INSPECT | {"url": "no-scheme"}),
        ("/inspect", INSPECT | {"query": None}),
        ("/open", OPEN | {"slice_id": ""}),
        ("/open", OPEN | {"role": None}),
    ],
)
async def test_request_rejected_with_protocol_error(client, path, request_body):
    assert_error(await client.post(path, json=request_body), 422, "unsupported")


async def test_malformed_json_never_echoes_input(client):
    result = await client.post(
        "/find", content=b'{"synthetic-secret":', headers={"Content-Type": "application/json"}
    )
    assert_error(result, 422, "unsupported")


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (EngineFailure("unsupported"), 422, "unsupported"),
        (EngineFailure("blocked"), 403, "blocked"),
        (EngineFailure("not_found"), 404, "not_found"),
        (EngineFailure("internal"), 500, "internal"),
        (RuntimeError("synthetic-secret"), 500, "internal"),
        (httpx.ReadTimeout("synthetic-secret"), 504, "internal"),
    ],
)
async def test_expected_and_unexpected_failures(client_for, caplog, failure, status, code):
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.side_effect = failure
    async with client_for(fetcher=fetcher) as client:
        assert_error(await client.post("/inspect", json=INSPECT), status, code)
    assert "synthetic-secret" not in caplog.text


@pytest.mark.parametrize(
    ("path", "body", "service", "interface", "method"),
    [
        ("/find", FIND, "discovery", Discovery, "discover"),
        ("/inspect", INSPECT, "fetcher", Fetcher, "fetch"),
        ("/open", OPEN, "store", SliceStore, "get"),
    ],
)
async def test_deadline_cancels_stalled_call(client_for, path, body, service, interface, method):
    cancelled = asyncio.Event()

    async def stall(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    adapter = AsyncMock(spec=interface)
    getattr(adapter, method).side_effect = stall
    async with client_for(settings=Settings(timeout_seconds=0.01), **{service: adapter}) as client:
        async with asyncio.timeout(2):
            assert_error(await client.post(path, json=body), 504, "internal")
    assert cancelled.is_set()


async def test_mismatched_page_or_slice_is_never_returned(client_for):
    fetcher, store = AsyncMock(spec=Fetcher), AsyncMock(spec=SliceStore)
    fetcher.fetch.return_value = PageSnapshot(URL + "/other", "v1", "", "text/html")
    store.get.return_value = OpenResponse(
        slice_id="wrong", kind="section", content="synthetic-secret", date=None, warnings=[]
    )
    async with client_for(fetcher=fetcher, store=store) as client:
        assert_error(await client.post("/inspect", json=INSPECT), 500, "internal")
        assert_error(await client.post("/open", json=OPEN), 500, "internal")


async def test_no_save_for_duplicate_ids_or_oversized_content(client_for):
    extractor, store = AsyncMock(spec=Extractor), AsyncMock(spec=SliceStore)
    item = SelectedSlice(SAMPLE, "sample", None)
    async with client_for(extractor=extractor, store=store) as client:
        for selection in ((item, item), (SelectedSlice(SAMPLE, "é" * 131072, None),)):
            extractor.extract.return_value = Extraction(selection)
            assert_error(await client.post("/inspect", json=INSPECT), 500, "internal")
    store.save.assert_not_awaited()


@pytest.mark.parametrize(
    ("path", "body", "limit"),
    [("/find", FIND, 65536), ("/inspect", INSPECT, 65536), ("/open", OPEN, 262144)],
)
async def test_encoded_byte_boundaries(client_for, path, body, limit):
    ranker = AsyncMock(spec=Ranker)
    extractor = AsyncMock(spec=Extractor)
    store = AsyncMock(spec=SliceStore)

    def set_field(value):
        ranker.rank.return_value = [
            FindResult(url=URL, title=value, date=None, trust=0, why="fixture")
        ]
        meta = OutlineSlice(slice_id="s", kind="chart", title=value, tokens=1)
        extractor.extract.return_value = Extraction((SelectedSlice(meta, "sample", None),))
        store.get.return_value = OpenResponse(
            slice_id="s", kind="chart", content=value, date=None, warnings=[]
        )

    async with client_for(ranker=ranker, extractor=extractor, store=store) as client:
        set_field("")
        empty = await client.post(path, json=body)
        assert empty.status_code == 200
        available = limit - len(empty.content)
        # Two UTF-8 bytes per character and two bytes for the escaped newline.
        exact = "\n" + "é" * ((available - 2) // 2) + "x" * (available % 2)
        set_field(exact)
        full = await client.post(path, json=body)
        assert full.status_code == 200 and len(full.content) == limit
        set_field(exact + "x")
        assert_error(await client.post(path, json=body), 500, "internal")


async def test_malformed_fixture_fails_before_publishing_slices(client_for):
    fetcher, store = AsyncMock(spec=Fetcher), AsyncMock(spec=SliceStore)
    body = '<section id="incomplete" data-tokens="3"><h2>Missing text</h2></section>'
    fetcher.fetch.return_value = PageSnapshot(URL, "v1", body, "text/html")
    async with client_for(fetcher=fetcher, store=store) as client:
        assert_error(await client.post("/inspect", json=INSPECT), 500, "internal")
    store.save.assert_not_awaited()


async def test_invalid_adapter_outputs_are_revalidated(client_for):
    ranker, store = AsyncMock(spec=Ranker), AsyncMock(spec=SliceStore)
    result = FindResult(url=URL, title="fixture", date=None, trust=0, why="fixture")
    ranker.rank.return_value = [result.model_copy(update={"trust": 5})]
    item = OpenResponse(slice_id="s", kind="section", content="text", date=None, warnings=[])
    store.get.return_value = item.model_copy(update={"date": "yesterday"})
    async with client_for(ranker=ranker, store=store) as client:
        assert_error(await client.post("/find", json=FIND), 500, "internal")
        assert_error(await client.post("/open", json=OPEN), 500, "internal")
