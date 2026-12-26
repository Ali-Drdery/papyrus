"""Module boundaries. Adapters may be replaced individually at application setup."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from papyrus.core.models import (
    Account,
    EngineWarning,
    ErrorCode,
    FindResult,
    Freshness,
    OpenResponse,
    OutlineSlice,
    Source,
)


@dataclass(frozen=True, slots=True)
class SearchContext:
    query: str
    role: str | None
    freshness: Freshness | None


@dataclass(frozen=True, slots=True)
class Candidate:
    url: str
    title: str
    snippet: str = ""
    date: str | None = None


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    url: str
    version: str
    body: str
    media_type: str
    date: str | None = None
    warnings: tuple[EngineWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class SelectedSlice:
    outline: OutlineSlice
    content: str
    date: str | None
    warnings: tuple[EngineWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class Extraction:
    slices: tuple[SelectedSlice, ...]
    warnings: tuple[EngineWarning, ...] = ()


class EngineFailure(Exception):
    """Expected failure. Only the code crosses the boundary, never raw exception text."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code)


class Discovery(Protocol):
    async def discover(
        self, context: SearchContext, *, source: Source | None, account: Account | None
    ) -> Sequence[Candidate]: ...


class Ranker(Protocol):
    async def rank(
        self, context: SearchContext, candidates: Sequence[Candidate]
    ) -> Sequence[FindResult]: ...


class Fetcher(Protocol):
    async def fetch(self, url: str, *, account: Account | None) -> PageSnapshot: ...


class Extractor(Protocol):
    async def extract(self, page: PageSnapshot, *, query: str, token_budget: int) -> Extraction: ...


class SliceStore(Protocol):
    async def save(self, url: str, scope: bytes, slices: Sequence[OpenResponse]) -> None:
        """Save one selection atomically. Never rebind an existing ID to new content."""
        ...

    async def get(self, url: str, scope: bytes, slice_id: str) -> OpenResponse | None: ...


@dataclass(frozen=True, slots=True)
class Services:
    discovery: Discovery
    ranker: Ranker
    fetcher: Fetcher
    extractor: Extractor
    store: SliceStore
