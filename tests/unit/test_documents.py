"""Synthetic offline files for the optional PDF text path and fixed-layout evidence."""

from contextlib import aclosing

import httpx
import pytest

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.extraction.evidence import EvidenceExtractor
from papyrus.fetching import pdf
from papyrus.fetching.http import FetchConfig, HttpFetcher

pytestmark = pytest.mark.anyio
URL = "https://publisher.invalid/statement"
COLUMNS = [
    "Harbor summary",
    "Amounts in millions of credits",
    "                   Year ended",
    "                   2025      2024",
    "Rents              81.2      72.7",
    "Solar leases       10.4       8.1",
    "Repairs            58.1      41.6",
]
AVAILABLE = pytest.mark.skipif(not pdf.available(), reason="optional Linux PDF tools unavailable")


def _pdf(lines: list[str]) -> bytes:
    """An original one-page document using the standard monospace typeface."""
    stream = "BT /F1 10 Tf 40 730 Td 14 TL\n"
    stream += "".join(f"({line}) Tj T*\n" for line in lines) + "ET\n"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}endstream",
    ]
    body = "%PDF-1.4\n"
    offsets = "0000000000 65535 f \n"
    for i, obj in enumerate(objects, 1):
        offsets += f"{len(body):010} 00000 n \n"
        body += f"{i} 0 obj\n{obj}\nendobj\n"
    trailer = (
        f"xref\n0 6\n{offsets}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF"
    )
    return (body + trailer).encode("ascii")


def _fetcher(content: bytes, **config) -> HttpFetcher:
    async def resolve(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    def reply(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content, headers={"content-type": "application/pdf"})

    return HttpFetcher(
        FetchConfig(**config), resolver=resolve, transport=httpx.MockTransport(reply)
    )


@AVAILABLE
async def test_pdf_through_real_converter_and_smaller_document_limit():
    data = _pdf(COLUMNS)
    async with aclosing(_fetcher(data, enable_pdf=True, max_bytes=300)) as fetcher:
        assert len(data) > fetcher.config.max_bytes
        page = await fetcher.fetch(URL, account=None)
        selection = await EvidenceExtractor().extract(page, query="Solar leases", token_budget=512)
    assert page.url == URL and page.date is None
    assert selection.slices[0].outline.kind == "table"
    text = " ".join(selection.slices[0].content.split())
    assert "2025 2024" in text and "Solar leases 10.4 8.1" in text and "in millions" in text


@AVAILABLE
async def test_pdf_rejects_oversized_output_and_empty_text_is_not_evidence():
    async with aclosing(_fetcher(_pdf(COLUMNS), enable_pdf=True, max_bytes=32)) as fetcher:
        with pytest.raises(EngineFailure, match="unsupported"):
            await fetcher.fetch(URL, account=None)
    async with aclosing(_fetcher(_pdf([]), enable_pdf=True)) as fetcher:
        empty = await fetcher.fetch(URL, account=None)
        assert not empty.body and empty.warnings[0].code == "partial"


@pytest.mark.parametrize("config", [{}, {"enable_pdf": True, "max_pdf_bytes": 100}])
async def test_optional_converter_does_not_bypass_transport_limits(config, monkeypatch):
    monkeypatch.setattr(
        "papyrus.fetching.http.pdf_text", lambda *_: pytest.fail("unexpected parser")
    )
    async with aclosing(_fetcher(_pdf(COLUMNS), **config)) as fetcher:
        with pytest.raises(EngineFailure, match="unsupported"):
            await fetcher.fetch(URL, account=None)


async def test_missing_pdf_tool_fails_without_logging_source(monkeypatch, caplog):
    monkeypatch.setattr("papyrus.fetching.pdf.shutil.which", lambda name: None)
    async with aclosing(_fetcher(_pdf(COLUMNS), enable_pdf=True)) as fetcher:
        with pytest.raises(EngineFailure, match="unsupported"):
            await fetcher.fetch(URL, account=None)
    assert URL not in caplog.text and "Solar leases" not in caplog.text


async def test_layout_preserves_subheadings_and_distinguishes_same_row_name():
    rows = [
        *COLUMNS[:4],
        "Sales:",
        "Rental        90.1      80.2",
        "Costs:",
        "Rental        8.6       9.3",
    ]
    rows.extend(f"Other {i}        10.1       9.2" for i in range(100))
    page = PageSnapshot(URL, "v1", "\n".join(rows) + "\f", "text/plain")
    result = await EvidenceExtractor().extract(
        page, query="Rental sales and costs", token_budget=512
    )
    sales, costs = result.slices[:2]
    assert sales.outline.title != costs.outline.title
    for item, field, value in [(sales, "Sales:", "90.1"), (costs, "Costs:", "8.6")]:
        assert field in item.outline.title and field in item.content and value in item.content
        assert "in millions" in item.content and "2025" in item.content and "2024" in item.content
