"""Return fixture order without claiming real relevance or trust."""

from collections.abc import Sequence

from papyrus.core.interfaces import Candidate, SearchContext
from papyrus.core.models import MAX_RESULTS, FindResult


class MockRanker:
    async def rank(
        self, context: SearchContext, candidates: Sequence[Candidate]
    ) -> list[FindResult]:
        return [
            FindResult(
                url=item.url,
                title=item.title,
                date=item.date,
                trust=0,
                why="[MOCK] Local fixture in file order. No live search or ranking.",
            )
            for item in candidates[:MAX_RESULTS]
        ]
