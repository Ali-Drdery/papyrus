"""Live fetching on loopback. Unfinished adapters fail openly; nothing is mocked.

Run: python -m papyrus.api.live --port 8787 [--browser]
"""

import argparse
import asyncio

import uvicorn

from papyrus.api.app import create_app
from papyrus.core.config import DEFAULT_PORT, HOST, Settings
from papyrus.core.interfaces import EngineFailure, Services
from papyrus.fetching.browser import BrowserRenderer
from papyrus.fetching.http import FetchConfig, HttpFetcher
from papyrus.storage.memory import MemorySliceStore


class Unavailable:
    """Placeholder until discovery, ranking and extraction are merged."""

    async def discover(self, *args, **kwargs):
        raise EngineFailure("unsupported")

    async def rank(self, *args, **kwargs):
        raise EngineFailure("unsupported")

    async def extract(self, *args, **kwargs):
        raise EngineFailure("unsupported")


def live_services(fetcher: HttpFetcher) -> Services:
    missing = Unavailable()
    return Services(
        discovery=missing,
        ranker=missing,
        fetcher=fetcher,
        extractor=missing,
        store=MemorySliceStore(),
    )


async def serve(port: int, browser: bool) -> None:
    settings = Settings()
    fetcher = HttpFetcher(
        FetchConfig(large_source_urls=settings.large_source_urls),
        renderer=BrowserRenderer() if browser else None,
    )
    app = create_app(live_services(fetcher), settings)
    try:
        await uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, access_log=False)).serve()
    finally:
        await fetcher.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--browser", action="store_true", help="enable the Playwright fallback")
    options = parser.parse_args()
    asyncio.run(serve(options.port, options.browser))
