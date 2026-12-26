"""Fixture-only discovery. No external request or inferred search parameters."""

from dataclasses import dataclass

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.core.models import Account, Source

MOCK_SEARCH_URL = "https://papyrus.invalid/search"


@dataclass(frozen=True)
class MockDiscovery:
    candidate: Candidate

    async def discover(
        self, context: SearchContext, *, source: Source | None, account: Account | None
    ) -> tuple[Candidate, ...]:
        if source is not None and source.search_url != MOCK_SEARCH_URL:
            raise EngineFailure("unsupported")
        return (self.candidate,) if context.query.strip() else ()
