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


def _rank(matches: list[_Match]) -> list[_Match]:
    """Prefer distinct, uncommon query terms, then cover new facets before repeats."""
    distinct: dict[str, _Match] = {}
    for match in matches:
        passage = match.passage
        # Identical reminders under different headings should not change term weights.
        key = passage.content
        if passage.kind == "section" and not re.search(r"[\d(°%/\[]", passage.title):
            key = passage.text + "\n" + passage.suffix
        # Units such as mW and MW are case sensitive.
        signature = " ".join(key.split())
        if signature not in distinct or len(match.hits) > len(distinct[signature].hits):
            distinct[signature] = match
    matches = list(distinct.values())
    frequency = Counter(term for item in matches for term in item.hits)
    weights = {t: 1 + math.log((1 + len(matches)) / (1 + n)) for t, n in frequency.items()}

    def relevance(item: _Match) -> float:
        return sum((2 if t in item.body_hits else 1) * weights[t] for t in sorted(item.hits))

    matches.sort(key=relevance, reverse=True)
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

    def _select(self, page: PageSnapshot, query: str, budget: int) -> Extraction:
        source, injection = passages(page)
        terms = _terms(query)
        warnings = (_INJECTION,) if injection else ()
        matches: list[_Match] = []
        partial = False
        for passage in source:
            if terms and not terms.intersection(_terms(passage.title + " " + passage.content)):
                continue
            tokens = self._count(passage.content)
            if tokens <= budget:
                parts = [passage]
            else:
                parts = list(smaller_units(passage))
                if not parts:
                    partial = True
            for part in parts:
                body_hits = terms.intersection(_terms(part.text + " " + part.suffix))
                hits = body_hits | terms.intersection(_terms(part.title + " " + part.prefix))
                if terms and not hits:
                    continue
                cost = tokens if part is passage else self._count(part.content)
                if cost > budget:
                    partial = True
                    continue
                matches.append(_Match(part, cost, hits, body_hits))

        selected: list[SelectedSlice] = []
        identifiers: set[str] = set()
        # Reserve the warning up front so stopping at the byte limit cannot overflow it.
        envelope = InspectResponse(outline=[], warnings=[*page.warnings, *warnings, _PARTIAL])
        remaining = RESPONSE_LIMITS["/inspect"] - len(envelope.model_dump_json().encode())
        for match in _rank(matches):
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
