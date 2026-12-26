"""Run the production engine on loopback.

For source-free search, set TAVILY_API_KEY or PAPYRUS_SEARXNG_URL, or use --duckduckgo.
"""

import argparse
import asyncio
import os
from collections.abc import Sequence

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
from papyrus.extraction.evidence import EvidenceExtractor
from papyrus.fetching.browser import BrowserRenderer
from papyrus.fetching.http import FetchConfig, HttpFetcher
from papyrus.ranking import HybridRanker
from papyrus.storage.memory import MemorySliceStore


def live_services(fetcher: HttpFetcher, *, providers: Sequence[DiscoveryProvider] = ()) -> Services:
    # No source adapter until the organizer specifies the search_url protocol.
    return Services(
        discovery=ProductionDiscovery(providers=providers),
        ranker=HybridRanker(),
        fetcher=fetcher,
        extractor=EvidenceExtractor(),
        store=MemorySliceStore(),
    )


async def serve(port: int, browser: bool, *, providers: Sequence[DiscoveryProvider] = ()) -> None:
    budget = os.environ.get("PAPYRUS_EVIDENCE_TOKENS")
    settings = Settings(evidence_tokens=int(budget)) if budget is not None else Settings()
    fetcher = HttpFetcher(
        FetchConfig(large_source_urls=settings.large_source_urls),
        renderer=BrowserRenderer() if browser else None,
    )
    try:
        app = create_app(live_services(fetcher, providers=providers), settings)
        await uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, access_log=False)).serve()
    finally:
        await fetcher.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", str(DEFAULT_PORT)))
    parser.add_argument("--browser", action="store_true", help="enable the Playwright fallback")
    parser.add_argument(
        "--duckduckgo", action="store_true", help="send source-free queries to DuckDuckGo HTML"
    )
    options = parser.parse_args()
    if not 1 <= options.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    providers: list[DiscoveryProvider] = []
    try:
        tavily = TavilyProvider.from_env()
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
        print("No search provider configured. Nonblank /find requests are unsupported.", flush=True)
    asyncio.run(serve(options.port, options.browser, providers=providers))


if __name__ == "__main__":
    main()
