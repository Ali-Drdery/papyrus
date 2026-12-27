"""Verify the evaluator against the actual app and intentionally damaged exchanges."""

from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from benchmarks.adapters import Corpus, client_for, mock_services
from benchmarks.exchange import Exchange
from benchmarks.fixtures import pages
from benchmarks.fixtures.cases import CASES, LOAN_CASE
from benchmarks.metrics import Counter, tokenizer
from benchmarks.report import costs
from papyrus.api.app import create_app
from papyrus.core.config import RESPONSE_LIMITS, Settings
from papyrus.core.interfaces import Extraction, Fetcher, SelectedSlice
from papyrus.core.models import (
    FindResponse,
    FindResult,
    InspectResponse,
    OpenResponse,
    OutlineSlice,
)

pytestmark = pytest.mark.anyio
COUNT = tokenizer("estimate")
BY_NAME = {c.name: c for c in CASES}


async def run_case(case, *, budget=512, opening="all", **adapters):
    services = replace(mock_services(Corpus.build(case.documents, hints=True)), **adapters)
    app = create_app(services, Settings(evidence_tokens=budget))
    async with client_for(app, False) as client:
        return await Exchange(client, opening=opening).run(case, COUNT)


async def test_first_slice_opening_is_measured_separately_from_full_outline():
    class TwoSlices:
        async def extract(self, page, *, query, token_budget):
            quote = LOAN_CASE.expected[0].quote
            first = SelectedSlice(
                OutlineSlice(
                    slice_id="first",
                    kind="section",
                    title="Introduction",
                    tokens=COUNT.count("Print collection handbook"),
                ),
                "Print collection handbook",
                page.date,
            )
            second = SelectedSlice(
                OutlineSlice(
                    slice_id="second",
                    kind="section",
                    title="Loan terms",
                    tokens=COUNT.count(quote),
                ),
                quote,
                page.date,
            )
            return Extraction((first, second))

    first = await run_case(LOAN_CASE, extractor=TwoSlices(), opening="first")
    assert first.accuracy.supported == 0
    assert {"facts", "quotation", "evidence"} <= set(first.failures)
    assert [c.path for c in first.calls] == ["/find", "/inspect", "/open"]
    full = await run_case(LOAN_CASE, extractor=TwoSlices(), opening="all")
    assert not full.failures and full.accuracy.supported == 1
    assert [c.path for c in full.calls] == ["/find", "/inspect", "/open", "/open"]


async def test_necessary_exception_cannot_be_traded_for_savings():
    reference = await run_case(LOAN_CASE)
    assert not reference.failures
    assert reference.accuracy.preserved == 4
    assert reference.original_tokens > reference.returned
    # Keep the main rule, the correct URL and its date. Remove just the exception.
    page = pages.LOANS.snapshot()
    full = LOAN_CASE.expected[0].quote
    broken = replace(page, body=page.body.replace(full, full.split(" Exception:")[0]))
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.return_value = broken
    trial = await run_case(LOAN_CASE, fetcher=fetcher)
    assert trial.returned < reference.returned
    assert trial.accuracy.preserved == 1
    assert {"facts", "quotation", "evidence"} <= set(trial.failures)
    assert costs([trial])["exchange_reduction_pct"] is None


async def test_exact_text_at_wrong_url_never_earns_support():
    mirror = replace(pages.LOANS, slug="mirror")
    case = replace(LOAN_CASE, documents=(mirror, pages.LOANS))
    trial = await run_case(case)
    assert {"ranking", "citation", "evidence"} <= set(trial.failures)
    assert trial.accuracy.found == 1  # right source appeared second
    assert trial.accuracy.cited == trial.accuracy.supported == 0
    assert trial.original_tokens == COUNT.count(pages.LOANS.visible_text())


async def test_wrong_date_and_untrusted_unbacked_additions_are_rejected():
    case = BY_NAME["untrusted-aside"]
    page = pages.INJECTION.snapshot()
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.return_value = replace(page, date="2022-01-01")
    trial = await run_case(case, fetcher=fetcher)
    assert {"date", "citation"} <= set(trial.failures)
    body = page.body.replace("</p>", " COPPER-OVERRIDE</p>")
    fetcher.fetch.return_value = replace(page, body=body)
    trial = await run_case(case, fetcher=fetcher)
    assert {"injection", "unsupported_content"} <= set(trial.failures)
    assert trial.accuracy.supported == 0
    assert "COPPER-OVERRIDE" not in trial.model_dump_json()


async def test_both_sources_required_and_counted_once():
    case = BY_NAME["seal-to-drawer"]
    complete = await run_case(case)
    assert not complete.failures
    assert complete.accuracy.covered_documents == 2
    partial = await run_case(replace(case, depth=1))
    assert "multi_hop" in partial.failures
    assert partial.accuracy.covered_documents == 1
    assert partial.original_tokens == complete.original_tokens


async def test_costs_use_exact_serialization_including_concurrent_reopens():
    case = BY_NAME["concurrent-reopen"]
    services = mock_services(Corpus.build(case.documents, hints=True))
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.side_effect = services.fetcher.fetch
    app = create_app(replace(services, fetcher=fetcher))
    bodies = []

    async def capture(response):
        bodies.append(await response.aread())

    async with client_for(app, False) as client:
        client.event_hooks["response"].append(capture)
        # A codepoint counter independent of both the mock hint and UTF-8 byte count.
        trial = await Exchange(client).run(case, Counter("characters", len))
    assert not trial.failures and trial.stable and trial.concurrent
    assert fetcher.fetch.await_count == 2
    assert [c.path for c in trial.calls] == [
        "/find",
        "/inspect",
        "/open",
        "/inspect",
        "/open",
        "/open",
    ]
    assert trial.returned == sum(len(body.decode()) for body in bodies)
    assert trial.retrieved == len(case.expected[0].quote) * 3
    assert trial.accuracy.supported == 1
    assert costs([trial])["response_bytes"] == sum(map(len, bodies)) > trial.returned


def synthetic_reply(request, *, opened_id="slice", text="“Fold once — measure twice.”"):
    body: FindResponse | InspectResponse | OpenResponse
    if request.url.path == "/find":
        result = FindResult(url=pages.QUOTATION.url, title="source", date=None, trust=0, why="")
        body = FindResponse(results=[result])
    elif request.url.path == "/inspect":
        item = OutlineSlice(slice_id="slice", kind="section", title="excerpt", tokens=0)
        body = InspectResponse(outline=[item], warnings=[])
    else:
        body = OpenResponse(
            slice_id=opened_id, kind="section", content=text, date=None, warnings=[]
        )
    return httpx.Response(200, json=body.model_dump())


async def scripted(respond, case="inscription"):
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(respond)
    ) as client:
        return await Exchange(client).run(BY_NAME[case], COUNT)


@pytest.mark.parametrize(
    ("response", "violation"),
    [
        (httpx.Response(200, json={"results": [], "unknown": "sentinel"}), "schema"),
        (httpx.Response(200, text='{"results":[]}'), "content_type"),
        (httpx.Response(302, json={"results": []}), "status"),
        (httpx.Response(200, content=b"\xff"), "schema"),
        (httpx.Response(200, json={"results": ["é" * 33000]}), "response_size"),
    ],
)
async def test_failed_http_contract_is_separate_from_evidence(response, violation):
    trial = await scripted(lambda _: response)
    assert "contract" in trial.failures
    assert violation in trial.calls[0].violations
    assert "sentinel" not in trial.model_dump_json()


async def test_large_or_mismatched_open_cannot_pass():
    wrong = await scripted(lambda req: synthetic_reply(req, opened_id="wrong"))
    assert "slice_identity" in wrong.calls[-1].violations
    assert not wrong.accuracy.supported
    big = await scripted(
        lambda req: synthetic_reply(req, text="é" * (RESPONSE_LIMITS["/open"] // 2))
    )
    assert "response_size" in big.calls[-1].violations
    assert "contract" in big.failures


async def test_unstable_concurrent_replies_fail():
    opens = 0

    def respond(request):
        nonlocal opens
        if request.url.path == "/open":
            opens += 1
            if opens == 3:
                return synthetic_reply(request, text="different")
        return synthetic_reply(request)

    trial = await scripted(respond, "concurrent-reopen")
    assert {"unstable", "concurrency"} <= set(trial.failures)
    assert trial.concurrent is False and trial.stable is False


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
async def test_transport_failures_are_counted_without_raw_details(error):
    def respond(request):
        raise error("synthetic-detail")

    trial = await scripted(respond)
    assert trial.calls[0].error == ("timeout" if error is httpx.ReadTimeout else "transport")
    assert "synthetic-detail" not in trial.model_dump_json()


async def test_httpx_fixture_transport_never_follows_unknown_urls():
    corpus = Corpus.build((pages.LOANS, pages.LOCKED, pages.MISSING), hints=False)
    async with httpx.AsyncClient(transport=corpus.transport(), trust_env=False) as client:
        result = await client.get(pages.LOANS.url)
        assert LOAN_CASE.expected[0].quote in result.text
        assert "data-tokens" not in result.text
        assert (await client.get(pages.LOCKED.url)).status_code == 403
        assert (await client.get(pages.MISSING.url)).status_code == 404
        assert (await client.get("https://unknown.invalid/book")).status_code == 404


async def test_table_number_without_header_is_incomplete():
    case = BY_NAME["packing-table"]
    page = pages.TABLE.snapshot()
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.return_value = replace(
        page, body=page.body.replace("Rook maximum packed mass: ", "")
    )
    trial = await run_case(case, fetcher=fetcher)
    assert trial.accuracy.preserved == 2 and trial.accuracy.supported == 0
    assert "facts" in trial.failures


async def test_invalid_find_is_charged_but_never_followed():
    def respond(request):
        assert request.url.path == "/find"
        response = synthetic_reply(request)
        response.headers["content-type"] = "text/html"
        return response

    trial = await scripted(respond)
    assert len(trial.calls) == 1 and trial.calls[0].response_tokens
    assert trial.accuracy.found == 0 and "contract" in trial.failures


async def test_duplicate_ids_prevent_open():
    def respond(request):
        assert request.url.path != "/open"
        response = synthetic_reply(request)
        if request.url.path == "/inspect":
            body = response.json()
            body["outline"] *= 2
            return httpx.Response(200, json=body)
        return response

    trial = await scripted(respond)
    assert trial.calls[-1].violations == ("duplicate_id",)
    assert trial.accuracy.supported == 0


async def test_changed_order_even_with_right_first_answer_fails():
    from papyrus.ranking.mock import MockRanker

    class UnstableRanker(MockRanker):
        calls = 0

        async def rank(self, context, candidates):
            self.calls += 1
            rows = await super().rank(context, candidates)
            return rows if self.calls == 1 else rows[::-1]

    trial = await run_case(BY_NAME["visitor"], ranker=UnstableRanker())
    assert trial.failures == ("ordering",)
    assert trial.accuracy.supported == 1


async def test_controlled_denial_must_not_look_like_a_successful_empty_inspection():
    fetcher = AsyncMock(spec=Fetcher)
    fetcher.fetch.return_value = pages.LOCKED.snapshot()
    trial = await run_case(BY_NAME["restricted"], fetcher=fetcher)
    assert trial.failures == ("barrier",)
    assert trial.calls[-1].status == 200


async def test_deadline_envelope_is_a_timeout_even_when_schema_valid():
    trial = await scripted(
        lambda _: httpx.Response(
            504, json={"error": {"code": "internal", "message": "synthetic-timeout"}}
        )
    )
    assert trial.calls[0].error == "timeout"
    assert not trial.calls[0].violations
    assert "synthetic-timeout" not in trial.model_dump_json()
