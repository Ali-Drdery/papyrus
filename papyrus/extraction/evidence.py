"""Deterministic, query-aware selection. No generated prose and no network tokenization."""

import asyncio
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from pathlib import Path

import tiktoken

from papyrus.core.config import RESPONSE_LIMITS
from papyrus.core.interfaces import Extraction, PageSnapshot, SelectedSlice
from papyrus.core.models import (
    MAX_SLICES,
    EngineWarning,
    InspectResponse,
    OpenResponse,
    OutlineSlice,
)
from papyrus.extraction.passages import Passage, passages, smaller_units

_INJECTION = EngineWarning(code="injection", detail="Untrusted page instructions were excluded.")
_PARTIAL = EngineWarning(code="partial", detail="Some complete passages exceeded the limits.")
_STOP = frozenset(
    "a about an and are as at be by can could did do does for from give how i in is it its me of "
    "on or please show tell that the their this to was were what when where which who why will "
    "with would you".split()
)
_TERM = re.compile(r"[^\W_]+(?:[.:,]\d+)*")


@cache
def _offline_counter() -> Callable[[str], int]:
    # Same pinned cl100k_base cache as the evaluator. Never start a first-use download.
    directory = os.getenv("TIKTOKEN_CACHE_DIR", os.getenv("DATA_GYM_CACHE_DIR"))
    if directory is None:
        directory = os.path.join(tempfile.gettempdir(), "data-gym-cache")
    path = Path(directory) / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
    digest = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
    if directory and path.is_file() and sha256(path.read_bytes()).hexdigest() == digest:
        encoder = tiktoken.get_encoding("cl100k_base")
        return lambda text: len(encoder.encode_ordinary(text))
    # Conservative bound for a byte-based BPE on a cold installation.
    return lambda text: len(text.encode())


def _terms(text: str) -> set[str]:
    return {
        term.removesuffix("s") if len(term) > 4 and not term.endswith("ss") else term
        for term in _TERM.findall(text.casefold())
        if term not in _STOP
    }


@dataclass(slots=True)
class _Match:
    passage: Passage
    tokens: int
    hits: set[str]
    body_hits: set[str]


def _rank(matches: list[_Match], query: str) -> list[_Match]:
    """Prefer distinct, uncommon query terms, then cover new facets before repeats."""
    distinct: dict[tuple[str, str, frozenset[str]], _Match] = {}
    for match in matches:
        passage = match.passage
        # Two labels explicitly requested for comparison may have identical values.
        label_hits = frozenset(match.hits - match.body_hits)
        distinct.setdefault((passage.kind, passage.signature, label_hits), match)
    matches = list(distinct.values())
    frequency = Counter(term for item in matches for term in item.hits)
    weights = {t: 1 + math.log((1 + len(matches)) / (1 + n)) for t, n in frequency.items()}

    def relevance(item: _Match) -> float:
        return sum((2 if t in item.body_hits else 1) * weights[t] for t in sorted(item.hits))

    # A case-folded tie must not put MW ahead of an explicit mW request.
    literals = set(_TERM.findall(query))

    def priority(item: _Match) -> tuple[float, int]:
        exact = literals.intersection(
            _TERM.findall(item.passage.title + " " + item.passage.content)
        )
        return relevance(item), len(exact)

    matches.sort(key=priority, reverse=True)
    strongest = relevance(matches[0]) if matches else 0
    covered: set[str] = set()
    first, rest = [], []
    for item in matches:
        if item.hits - covered:
            first.append(item)
            covered.update(item.hits)
        elif relevance(item) >= strongest / 3:
            rest.append(item)
    return first + rest


def _slice(page: PageSnapshot, match: _Match, warnings: tuple[EngineWarning, ...]) -> SelectedSlice:
    passage = match.passage
    content = passage.content
    identity = json.dumps(
        [
            page.url,
            page.version,
            page.date,
            passage.kind,
            content,
            [w.model_dump() for w in (*page.warnings, *warnings)],
        ]
    ).encode()
    # Cap only the outline label. The stored passage remains intact.
    label = passage.title or passage.text.splitlines()[0]
    title = " ".join(label[:80].split()).encode()[:160].decode(errors="ignore")
    outline = OutlineSlice(
        slice_id="v1-" + sha256(identity).hexdigest()[:24],
        kind=passage.kind,
        title=title,
        tokens=match.tokens,
    )
    return SelectedSlice(outline, content, page.date, warnings)


class EvidenceExtractor:
    def __init__(self, *, count_tokens: Callable[[str], int] | None = None) -> None:
        self._count = count_tokens or _offline_counter()

    async def extract(self, page: PageSnapshot, *, query: str, token_budget: int) -> Extraction:
        return await asyncio.to_thread(self._select, page, query, token_budget)

    def _match(self, passage: Passage, terms: set[str]) -> _Match | None:
        body = terms.intersection(_terms(passage.text + " " + passage.suffix))
        hits = body | terms.intersection(_terms(passage.title + " " + passage.prefix))
        if terms and not hits:
            return None
        return _Match(passage, self._count(passage.content), hits, body)

    def _compact(self, match: _Match, terms: set[str], budget: int) -> list[_Match]:
        """Use complete smaller units only under budget pressure."""
        passage = match.passage
        fits = match.tokens <= budget
        if fits and passage.kind != "table":
            return [match]
        # Header or footnote matches alone cannot stand in for a named row.
        text_hits = terms.intersection(_terms(passage.text))
        if fits and not text_hits:
            return [match]
        alternatives: list[_Match] = []
        for part in smaller_units(passage):
            if text_hits and text_hits.isdisjoint(_terms(part.text)):
                continue
            if candidate := self._match(part, terms):
                alternatives.append(candidate)
        if fits and (not alternatives or sum(m.tokens for m in alternatives) >= match.tokens):
            return [match]
        return alternatives

    def _select(self, page: PageSnapshot, query: str, budget: int) -> Extraction:
        source, injection = passages(page)
        terms = _terms(query)
        warnings = (_INJECTION,) if injection else ()
        whole = [match for p in source if (match := self._match(p, terms))]
        matches = whole
        partial = False
        if sum(m.tokens for m in whole) > budget:
            matches = []
            for candidate in whole:
                parts = self._compact(candidate, terms, budget)
                if not parts:
                    partial = True
                for part in parts:
                    if part.tokens > budget:
                        partial = True
                    else:
                        matches.append(part)

        selected: list[SelectedSlice] = []
        identifiers: set[str] = set()
        # Reserve the warning up front so stopping at the byte limit cannot overflow it.
        envelope = InspectResponse(outline=[], warnings=[*page.warnings, *warnings, _PARTIAL])
        remaining = RESPONSE_LIMITS["/inspect"] - len(envelope.model_dump_json().encode())
        for match in _rank(matches, query):
            if len(selected) == MAX_SLICES:
                partial = True
                break
            if match.tokens > budget:
                partial = True
                continue
            item = _slice(page, match, warnings)
            if item.outline.slice_id in identifiers:
                continue
            size = len(item.outline.model_dump_json().encode()) + bool(selected)
            if size > remaining:
                partial = True
                continue
            opened = OpenResponse(
                slice_id=item.outline.slice_id,
                kind=item.outline.kind,
                content=item.content,
                date=item.date,
                warnings=[*page.warnings, *item.warnings],
            )
            if len(opened.model_dump_json().encode()) > RESPONSE_LIMITS["/open"]:
                partial = True
                continue
            selected.append(item)
            identifiers.add(item.outline.slice_id)
            remaining -= size
            budget -= match.tokens
        return Extraction(tuple(selected), warnings + ((_PARTIAL,) if partial else ()))
