"""Run the production engine on loopback.

For source-free search, set TAVILY_API_KEY or PAPYRUS_SEARXNG_URL, or use --duckduckgo.
"""

import argparse
import asyncio
import os
from collections.abc import Sequence
from datetime import UTC, datetime

import uvicorn

from papyrus.api.app import create_app
from papyrus.core.config import DEFAULT_PORT, HOST, Settings
from papyrus.core.interfaces import Services
from papyrus.discovery import (
    DiscoveryProvider,
    DuckDuckGoHTMLProvider,
    ProductionDiscovery,
    SearXNGProvider,
    TavilyProvider,
)
from papyrus.discovery.forms import AdvertisedSearch
from papyrus.extraction.evidence import EvidenceExtractor
from papyrus.fetching import pdf
from papyrus.fetching.browser import BrowserRenderer
from papyrus.fetching.http import FetchConfig, HttpFetcher
from papyrus.ranking import HybridRanker, RankerConfig
from papyrus.storage.memory import MemorySliceStore

DEFAULT_LIVE_EVIDENCE_TOKENS = 1024


def live_services(
    fetcher: HttpFetcher,
    *,
    providers: Sequence[DiscoveryProvider] = (),
    refine_public: bool = False,
    source_forms: bool = False,
) -> Services:
    return Services(
        discovery=ProductionDiscovery(
            providers=providers,
            refine_public=refine_public,
            source_adapter=AdvertisedSearch(fetcher) if source_forms else None,
            restrict_source_to_origin=True,
        ),
        ranker=HybridRanker(RankerConfig(reference_date=datetime.now(UTC).date())),
        fetcher=fetcher,
        extractor=EvidenceExtractor(),
        store=MemorySliceStore(),
    )


async def serve(
    port: int,
    browser: bool,
    *,
    providers: Sequence[DiscoveryProvider] = (),
    enable_pdf: bool = False,
    refine_public: bool = False,
    source_forms: bool = False,
) -> None:
    budget = os.environ.get("PAPYRUS_EVIDENCE_TOKENS")
    settings = (
        Settings(evidence_tokens=int(budget))
        if budget is not None
        else Settings(evidence_tokens=DEFAULT_LIVE_EVIDENCE_TOKENS)
    )
    fetcher = HttpFetcher(
        FetchConfig(large_source_urls=settings.large_source_urls, enable_pdf=enable_pdf),
        renderer=BrowserRenderer() if browser else None,
    )
    try:
        services = live_services(
            fetcher, providers=providers, refine_public=refine_public, source_forms=source_forms
        )
        app = create_app(services, settings)
        await uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, access_log=False)).serve()
    finally:
        await fetcher.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", str(DEFAULT_PORT)))
    parser.add_argument("--browser", action="store_true", help="enable the Playwright fallback")
    parser.add_argument(
        "--pdf", action="store_true", default=None, help="enable bounded PDF text extraction"
    )
    parser.add_argument(
        "--no-pdf", dest="pdf", action="store_false", help="disable PDF text extraction"
    )
    parser.add_argument(
        "--refine",
        action="store_true",
        default=True,
        help="allow one targeted retry of weak Tavily searches (default)",
    )
    parser.add_argument(
        "--no-refine", dest="refine", action="store_false", help="disable weak-search retry"
    )
    parser.add_argument(
        "--source-forms",
        action="store_true",
        default=True,
        help="use an explicitly advertised HTTPS search form on the supplied site (default)",
    )
    parser.add_argument(
        "--no-source-forms", dest="source_forms", action="store_false", help="disable site forms"
    )
    parser.add_argument(
        "--duckduckgo", action="store_true", help="send source-free queries to DuckDuckGo HTML"
    )
    options = parser.parse_args()
    if not 1 <= options.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if options.pdf and not pdf.available():
        parser.error("--pdf requires Linux memfd, pdftotext and prlimit")
    enable_pdf = options.pdf if options.pdf is not None else pdf.available()

    providers: list[DiscoveryProvider] = []
    try:
        tavily = TavilyProvider.from_env(max_candidates=16, apply_freshness_time_range=True)
    except ValueError:
        parser.error("invalid TAVILY_API_KEY")
    if tavily is not None:
        providers.append(tavily)
    base_url = os.environ.get("PAPYRUS_SEARXNG_URL")
    if base_url:
        try:
            providers.append(SearXNGProvider(base_url))
        except ValueError:
            parser.error("invalid PAPYRUS_SEARXNG_URL")
    if options.duckduckgo:
        providers.append(DuckDuckGoHTMLProvider())
    if len(providers) > 1:
        parser.error("choose only one of TAVILY_API_KEY, PAPYRUS_SEARXNG_URL or --duckduckgo")
    if not providers:
        print("No search provider configured for public queries.", flush=True)
    asyncio.run(
        serve(
            options.port,
            options.browser,
            providers=providers,
            enable_pdf=enable_pdf,
            refine_public=options.refine,
            source_forms=options.source_forms,
        )
    )


if __name__ == "__main__":
    main()
