"""Controlled source inputs and one replaceable Services factory per trial."""

import asyncio
import re
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

import httpx
import uvicorn
from fastapi import FastAPI

from benchmarks.fixtures.pages import Document
from papyrus.core.config import CALL_TIMEOUT_SECONDS, HOST
from papyrus.core.interfaces import Candidate, EngineFailure, PageSnapshot, SearchContext, Services
from papyrus.core.models import Account, ErrorCode, Source
from papyrus.discovery.mock import MockDiscovery
from papyrus.extraction.mock import MockExtractor
from papyrus.fetching.mock import MockFetcher
from papyrus.ranking.mock import MockRanker
from papyrus.storage.memory import MemorySliceStore


@dataclass(frozen=True)
class Corpus:
    """Only input data. Fact labels, rendered references and evaluation queries are excluded."""

    candidates: tuple[Candidate, ...]
    pages: dict[str, PageSnapshot]
    failures: dict[str, ErrorCode]

    @classmethod
    def build(cls, docs: tuple[Document, ...], *, hints: bool) -> "Corpus":
        pages: dict[str, PageSnapshot] = {}
        failures: dict[str, ErrorCode] = {}
        for doc in docs:
            if doc.failure:
                failures[doc.url] = doc.failure
            else:
                if not hints:
                    doc = replace(doc, body=re.sub(r' data-tokens="[0-9]+"', "", doc.body))
                pages[doc.url] = doc.snapshot()
        return cls(tuple(doc.candidate() for doc in docs), pages, failures)

    async def discover(
        self, context: SearchContext, *, source: Source | None, account: Account | None
    ) -> tuple[Candidate, ...]:
        return self.candidates

    async def fetch(self, url: str, *, account: Account | None) -> PageSnapshot:
        if url not in self.pages:
            raise EngineFailure(self.failures.get(url, "not_found"))
        return self.pages[url]

    def transport(self) -> httpx.MockTransport:
        """Closed HTTPX source. Unknown destinations never leave the process."""

        def respond(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if request.method not in {"GET", "HEAD"}:
                return httpx.Response(405)
            if url not in self.pages:
                return httpx.Response(403 if self.failures.get(url) == "blocked" else 404)
            page = self.pages[url]
            return httpx.Response(
                200,
                headers={"Content-Type": page.media_type},
                text=page.body if request.method == "GET" else "",
            )

        return httpx.MockTransport(respond)


Factory = Callable[[Corpus], Services]


def mock_services(corpus: Corpus) -> Services:
    """Use foundation mocks where possible. Only multi-page and fault routing are scripted."""
    return Services(
        discovery=MockDiscovery(corpus.candidates[0]) if len(corpus.candidates) == 1 else corpus,
        ranker=MockRanker(),
        fetcher=MockFetcher(next(iter(corpus.pages.values())))
        if len(corpus.pages) == 1
        else corpus,
        extractor=MockExtractor(),
        store=MemorySliceStore(),
    )


def has_mocks(services: Services) -> bool:
    return any(
        isinstance(adapter, Corpus | MockDiscovery | MockRanker | MockFetcher | MockExtractor)
        for adapter in (services.discovery, services.ranker, services.fetcher, services.extractor)
    )


@asynccontextmanager
async def client_for(app: FastAPI, loopback: bool) -> AsyncIterator[httpx.AsyncClient]:
    """Use the actual application routes over ASGI or an ephemeral loopback-only socket."""
    if not loopback:
        async with httpx.AsyncClient(
            base_url=f"http://{HOST}",
            transport=httpx.ASGITransport(app=app),
            timeout=CALL_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            yield client
        return
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_config=None,
                log_level="critical",
                access_log=False,
                lifespan="off",
                ws="none",
            )
        )
        worker = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if worker.done():
                        raise RuntimeError("Loopback server failed to start")
                    await asyncio.sleep(0.005)
            async with httpx.AsyncClient(
                base_url=f"http://{HOST}:{listener.getsockname()[1]}",
                timeout=CALL_TIMEOUT_SECONDS,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await worker
