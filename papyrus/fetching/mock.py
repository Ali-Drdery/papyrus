"""Exact local fixture lookup. Never dereference a URL or sign in."""

from dataclasses import dataclass

from papyrus.core.interfaces import EngineFailure, PageSnapshot
from papyrus.core.models import Account


@dataclass(frozen=True)
class MockFetcher:
    page: PageSnapshot

    async def fetch(self, url: str, *, account: Account | None) -> PageSnapshot:
        if url != self.page.url:
            raise EngineFailure("not_found")
        return self.page
