"""Production Discovery adapter and bounded multi-hop follow-up helper."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import replace

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.core.models import Account, Source
from papyrus.discovery.intent import focused_query
from papyrus.discovery.providers import DiscoveryProvider, LocalCorpusProvider, TavilyProvider
from papyrus.discovery.source import SourceSearchAdapter
from papyrus.discovery.urls import deduplicate_candidates, is_valid_http_url, origin_of
from papyrus.extraction.passages import contains_directive

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_]{1,}")
_CODE_TOKEN_RE = re.compile(r"^[A-Z]{1,4}\-?\d+[A-Z0-9]*$|^\d+[A-Z]{1,3}$")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "when",
        "where",
        "which",
        "what",
        "who",
        "how",
        "why",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "can",
        "may",
        "will",
        "your",
        "our",
        "about",
        "after",
        "before",
        "under",
        "over",
        "between",
    }
)


def extract_followup_terms(
    context: SearchContext, candidates: Sequence[Candidate], *, max_terms: int = 4
) -> tuple[str, ...]:
    """Identify distinctive bridge identifiers/terms from candidates without inventing facts."""
    if max_terms <= 0 or not candidates:
        return ()
    query_terms = {t.casefold() for t in _TOKEN_RE.findall(context.query)}
    scores: dict[str, tuple[int, int, str]] = {}
    for rank_idx, item in enumerate(candidates[:5]):
        text = f"{item.title} {item.snippet}"
        seen_in_doc: set[str] = set()
        for raw in _TOKEN_RE.findall(text):
            low = raw.casefold()
            if low in query_terms or low in _STOPWORDS or low in seen_in_doc:
                continue
            seen_in_doc.add(low)
            is_code = 1 if _CODE_TOKEN_RE.match(raw) else 0
            is_proper = 1 if raw[0].isupper() and not raw.isupper() and len(raw) >= 3 else 0
            if not (is_code or is_proper):
                continue
            prev_score, prev_rank, surface = scores.get(low, (0, rank_idx, raw))
            boost = 3 if is_code else 1
            scores[low] = (prev_score + boost, min(prev_rank, rank_idx), surface)

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[1][1], kv[0]))
    return tuple(surface for _, (_, _, surface) in ordered[:max_terms])


class ProductionDiscovery:
    """Implements papyrus.core.interfaces.Discovery with source and credential isolation."""

    def __init__(
        self,
        *,
        source_adapter: SourceSearchAdapter | None = None,
        providers: Sequence[DiscoveryProvider] = (),
        local_corpus: Sequence[Candidate] | None = None,
        allowed_origins: frozenset[tuple[str, str, int]] | None = None,
        restrict_source_to_origin: bool = False,
        refine_public: bool = False,
        max_candidates: int = 50,
        provider_timeout_seconds: float = 8.0,
    ) -> None:
        self._source_adapter = source_adapter
        self._providers: tuple[DiscoveryProvider, ...] = tuple(providers)
        self._local_provider = (
            LocalCorpusProvider(local_corpus, max_candidates=max_candidates)
            if local_corpus is not None
            else None
        )
        self._allowed_origins = allowed_origins
        self._restrict_source_to_origin = restrict_source_to_origin
        self._refine_public = refine_public
        self._max_candidates = max_candidates
        self._provider_timeout_seconds = provider_timeout_seconds

    def _filter_candidates(
        self,
        candidates: Sequence[Candidate],
        *,
        required_origin: tuple[str, str, int] | None = None,
    ) -> list[Candidate]:
        filtered: list[Candidate] = []
        for item in deduplicate_candidates(candidates):
            if not is_valid_http_url(item.url) or contains_directive(item.title):
                continue
            if contains_directive(item.snippet):
                item = replace(item, snippet="")
            origin = origin_of(item.url)
            if required_origin is not None and origin != required_origin:
                continue
            if self._allowed_origins is not None and origin not in self._allowed_origins:
                continue
            filtered.append(item)
            if len(filtered) >= self._max_candidates:
                break
        return filtered

    async def _run_provider(
        self, provider: DiscoveryProvider, context: SearchContext
    ) -> tuple[bool, list[Candidate]]:
        items: list[Candidate] | None = None
        try:
            async with asyncio.timeout(self._provider_timeout_seconds):
                items = list(await provider.search(context))
                if self._refine_public and isinstance(provider, TavilyProvider):
                    if query := focused_query(context.query, items):
                        extra = await provider.search(replace(context, query=query))
                        items.extend(extra)
        except Exception:
            # A failed optional retry must not discard the first successful response.
            if items is None:
                return False, []
        return True, items

    async def discover(
        self, context: SearchContext, *, source: Source | None, account: Account | None
    ) -> list[Candidate]:
        if not context.query.strip():
            return []

        if source is not None:
            if self._source_adapter is None:
                raise EngineFailure("unsupported")
            raw = await self._source_adapter.search(source.search_url, context, account=account)
            required = (
                origin_of(source.search_url)
                if self._restrict_source_to_origin and is_valid_http_url(source.search_url)
                else None
            )
            return self._filter_candidates(raw, required_origin=required)

        active_providers: list[DiscoveryProvider] = []
        if self._local_provider is not None:
            active_providers.append(self._local_provider)
        # Treat an account without an explicit search endpoint as private too.
        # Never disclose its query, including in a reformulation, to a public provider.
        active_providers.extend(
            provider
            for provider in self._providers
            if account is None or isinstance(provider, LocalCorpusProvider)
        )

        if not active_providers:
            raise EngineFailure("unsupported")

        outcomes = await asyncio.gather(
            *(self._run_provider(provider, context) for provider in active_providers)
        )
        succeeded = 0
        collected: list[Candidate] = []
        for ok, items in outcomes:
            if ok:
                succeeded += 1
                collected.extend(items)

        if succeeded == 0:
            raise EngineFailure("internal")
        return self._filter_candidates(collected)

    async def discover_followup(
        self,
        context: SearchContext,
        seed_candidates: Sequence[Candidate],
        *,
        source: Source | None,
        account: Account | None,
        max_followup_terms: int = 3,
    ) -> list[Candidate]:
        """Run one bounded follow-up discovery pass using bridge terms from seed candidates."""
        bridge_terms = extract_followup_terms(
            context, seed_candidates, max_terms=max_followup_terms
        )
        if not bridge_terms:
            return self._filter_candidates(seed_candidates)
        followup_query = f"{context.query} {' '.join(bridge_terms)}"
        followup_context = replace(context, query=followup_query)
        extra = await self.discover(followup_context, source=source, account=account)
        return self._filter_candidates([*seed_candidates, *extra])
