"""HybridRanker implementing papyrus.core.interfaces.Ranker."""

from __future__ import annotations

from collections.abc import Sequence

from papyrus.core.interfaces import Candidate, SearchContext
from papyrus.core.models import FindResult
from papyrus.ranking.scoring import RankerConfig, score_candidates


class HybridRanker:
    """Deterministic, explainable hybrid ranker honoring role, freshness, and diversity."""

    def __init__(self, config: RankerConfig | None = None) -> None:
        self._config = config or RankerConfig()

    @property
    def config(self) -> RankerConfig:
        return self._config

    async def rank(
        self, context: SearchContext, candidates: Sequence[Candidate]
    ) -> list[FindResult]:
        return [item.result for item in score_candidates(context, candidates, self._config)]
