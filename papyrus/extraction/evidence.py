"""Deterministic, query-aware selection. No generated prose and no network tokenization."""

import asyncio
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from itertools import groupby, pairwise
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
from papyrus.extraction.tables import YEAR, first_column

_INJECTION = EngineWarning(code="injection", detail="Untrusted page instructions were excluded.")
_PARTIAL = EngineWarning(code="partial", detail="Some complete passages exceeded the limits.")
_STOP = frozenset(
    "a about above according after again against all also am an and any are as at be because been "
    "before being below between both but by can could did do does doing done down during each few "
    "find for found from further generally get gets give got had has have having here how however "
    "i if in include included includes including into is it its just know least long made make "
    "makes many may me might more most much must need needs no not of off often on once one only "
    "or other our out over own per please same show should since so some such tell than that the "
    "their them then there these they thing things this those through to too typically under "
    "unless until up us use used uses using via want was way ways we were what when where whether "
    "which while who why will with within without would yes you your".split()
)
_TERM = re.compile(r"[^\W_]+(?:[.:,]\d+)*")
_IDENTIFIER = re.compile(r"\b\w+(?:(?:::|[.\-/])\w+)+\b")
_PROPERTY = re.compile(r"([\w.]+)\.(\w+)¶?")
_CODE_NAME = re.compile(r"\b(?:[A-Z][A-Z0-9]+|[a-z]\w*[A-Z]\w*|[A-Za-z]\w*_\w+)\b")
_RELEASE = re.compile(r"\b[vV]?\d+\.\d+(?:\.\d+)*\b")
_NEGATION = frozenset({"no", "not", "without", "never"})
_FOOTNOTE = re.compile(r"\s+(?:\(\d{1,2}\)|\[\d{1,2}\])$")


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


def _stem(term: str) -> str:
    """Deterministic light stemmer shared by query and passage terms."""
    if len(term) < 4 or any(ch.isdigit() for ch in term):
        return term
    if term.endswith("ies") and len(term) > 4:
        return term[:-3] + "y"
    if term.endswith("sses"):
        return term[:-2]
    for suffix in ("ations", "ation", "tion", "ments", "ment", "ness", "ities", "ity", "al"):
        if len(term) > len(suffix) + 2 and term.endswith(suffix):
            term = term[: -len(suffix)]
            break
    if term.endswith("ing") and len(term) > 5:
        term = term[:-3]
    elif term.endswith("ed") and len(term) > 4:
        term = term[:-2]
    elif term.endswith("ly") and len(term) > 5:
        term = term[:-2]
    elif term.endswith("es") and len(term) > 4 and term[-3] in "sxzho":
        term = term[:-2]
    elif term.endswith("s") and not term.endswith("ss"):
        term = term[:-1]
    if term.endswith("e") and len(term) > 4:
        term = term[:-1]
    return term


def _terms(text: str) -> set[str]:
    return {
        _stem(term)
        for term in _TERM.findall(text.casefold())
        if term not in _STOP and _stem(term) not in _STOP
    }


def _sequence(text: str) -> list[str]:
    return [
        _stem(term)
        for term in _TERM.findall(text.casefold())
        if term not in _STOP or term in _NEGATION
    ]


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

    # A named method or directive in a heading is stronger than the same words
    # scattered through an example. Keep versions and punctuation intact.
    identifiers = set(_IDENTIFIER.findall(query.casefold()))
    symbols = set(_CODE_NAME.findall(query))
    definition_bonus = math.fsum(weights.values()) / 2
    literals = set(_TERM.findall(query))
    words = _sequence(query)
    pairs = set(pairwise(words))

    def priority(item: _Match) -> tuple[float, int]:
        passage = item.passage
        score = sum((2 if t in item.body_hits else 1) * weights[t] for t in sorted(item.hits))
        title_terms = item.hits.intersection(_terms(passage.title + " " + passage.prefix))
        score += 1.25 * math.fsum(weights[t] for t in title_terms)
        score += 6 * len(identifiers.intersection(_IDENTIFIER.findall(passage.title.casefold())))
        # A short, exactly named definition with matching explanatory text is
        # more useful than an index, example or changelog mentioning the name.
        if symbols and item.body_hits:
            if passage.title.strip(" ¶§") in symbols:
                score += definition_bonus
            mentioned = symbols.intersection(_CODE_NAME.findall(passage.text))
            # An explicit release and the requested feature must occur in the
            # same text. A page-wide version banner is weak evidence of a change.
            if mentioned and "version" in item.body_hits and _RELEASE.search(passage.text):
                score += weights["version"] + math.fsum(
                    weights[t] for t in _terms(" ".join(mentioned)) & item.body_hits
                )
        # Cover adjacent words such as period + end date, without combining
        # unrelated cells into one phrase.
        text = passage.prefix + "\n" + passage.text
        if pairs:
            phrases = set()
            for field in re.split(r"[\t\n]", text.casefold()):
                phrases.update(pairwise(_sequence(field)))
            score += 2.5 * len(pairs & phrases)
        if passage.kind == "table":
            # Prefer the requested row over an incidental mention in a footnote.
            labels = (
                _terms(_FOOTNOTE.sub("", first_column(line))) for line in passage.text.splitlines()
            )
            score += max((len(label) for label in labels if label <= item.hits), default=0)
        # A case-folded tie must not put MW ahead of an explicit mW request.
        exact = literals.intersection(_TERM.findall(passage.title + " " + passage.content))
        return score, len(exact)

    ordered = sorted(((priority(m), m) for m in matches), key=lambda row: row[0], reverse=True)
    strongest = ordered[0][0][0] if ordered else 0
    covered: set[str] = set()
    first, rest = [], []
    for (score, _), item in ordered:
        if item.hits - covered:
            first.append(item)
            covered.update(item.hits)
        elif score >= strongest / 3:
            rest.append(item)
    return first + rest


def _label(match: _Match, repeated: bool) -> str:
    passage = match.passage
    label = passage.title
    if passage.kind == "table" and (repeated or "\t" in label or "\n" not in passage.text):
        rows = passage.text.splitlines()
        row = max(rows, key=lambda s: len(_terms(s) & match.hits))
        name = first_column(row)
        groups = [s.strip() for s in passage.prefix.splitlines() if s.endswith(":")]
        periods = [first_column(s) for s in passage.prefix.splitlines() if "ended" in s.lower()]
        years = " ".join(dict.fromkeys(YEAR.findall(passage.prefix)))
        parts = (name, *groups[-1:], *periods[-1:], years, label)
        label = " — ".join(dict.fromkeys(filter(None, parts)))
    elif repeated or not label:
        excerpt = passage.text.splitlines()[0]
        label = " — ".join(dict.fromkeys(filter(None, (label[:40], excerpt))))
    # Cap only the label, never the saved passage.
    return " ".join(label[:120].split()).encode()[:180].decode(errors="ignore")


def _slice(
    page: PageSnapshot, match: _Match, warnings: tuple[EngineWarning, ...], repeated: bool
) -> SelectedSlice:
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
    outline = OutlineSlice(
        slice_id="v1-" + sha256(identity).hexdigest()[:24],
        kind=passage.kind,
        title=_label(match, repeated),
        tokens=match.tokens,
    )
    return SelectedSlice(outline, content, page.date, warnings)


class EvidenceExtractor:
    def __init__(self, *, count_tokens: Callable[[str], int] | None = None) -> None:
        self._count = count_tokens or _offline_counter()

    async def extract(self, page: PageSnapshot, *, query: str, token_budget: int) -> Extraction:
        return await asyncio.to_thread(self._select, page, query, token_budget)

    def _sections(self, source: list[Passage], query: str, budget: int) -> Iterator[Passage]:
        """Keep a requested definition and its conditions in a self-contained passage."""
        named = set(_IDENTIFIER.findall(query.casefold()))
        terms = _terms(query)
        for (_, title), group in groupby(source, key=lambda p: (p.section, p.title)):
            parts = list(group)
            label = _terms(title)
            specific = len(label) >= 2 or bool(_CODE_NAME.search(title))
            requested = named.intersection(_IDENTIFIER.findall(title.casefold())) or (
                specific and label and label <= terms
            )
            if (
                len(parts) > 1
                and requested
                and all(p.kind == "section" and p.prefix in {"", title} for p in parts)
            ):
                text = "\n".join(s for p in parts for s in (p.text, p.suffix) if s)
                section = Passage(title, text, prefix=title, splittable=False)
                if self._count(section.content) <= budget:
                    yield section
                    continue
            if specific and label & terms:
                for p in parts:
                    if p.kind == "section" and not p.prefix:
                        p.prefix = title
            yield from parts

    def _properties(
        self, sections: Iterator[Passage], terms: set[str], budget: int
    ) -> Iterator[Passage]:
        """Keep adjacent, explicitly requested properties of the same object together."""

        def owner(p: Passage) -> str | None:
            if p.kind != "section" or not (match := _PROPERTY.fullmatch(p.title)):
                return None
            field = match[2].casefold()
            expanded = {"min": "minimum", "max": "maximum"}.get(field, field)
            if {_stem(field), _stem(expanded)} & terms and _terms(match[1]) & terms:
                return match[1]
            return None

        for key, group in groupby(sections, key=owner):
            if not key:
                yield from group
                continue
            parts = list(group)
            if len(parts) > 1 and len({p.title for p in parts}) == len(parts):
                content = "\n".join(p.content for p in parts)
                if self._count(content) <= budget:
                    yield Passage("\n".join(p.title for p in parts), content, splittable=False)
                    continue
            yield from parts

    def _match(self, passage: Passage, terms: set[str]) -> _Match | None:
        body = terms.intersection(_terms(passage.text))
        notes = terms.intersection(_terms(passage.suffix))
        if passage.kind != "table" or passage.definition:
            body |= notes
        hits = body | notes | terms.intersection(_terms(passage.title + " " + passage.prefix))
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
        if fits and (
            not alternatives
            or (match.tokens <= budget // 2 and sum(m.tokens for m in alternatives) >= match.tokens)
        ):
            return [match]
        return alternatives

    def _select(self, page: PageSnapshot, query: str, budget: int) -> Extraction:
        source, injection = passages(page)
        terms = _terms(query)
        warnings = (_INJECTION,) if injection else ()
        sections = self._properties(self._sections(source, query, budget), terms, budget)
        whole = [match for p in sections if (match := self._match(p, terms))]
        fallback = False
        if not whole and terms and len(source) > 1:
            known = sum(self._count(passage.content) for passage in source[:64])
            if known > 64:
                # Never return an empty outline for a substantial page solely because
                # the question paraphrases the text. Expose structural passages instead.
                fallback = True
                whole = [
                    _Match(passage, self._count(passage.content), set(), set())
                    for passage in source
                ]
        matches = whole
        partial = False
        if sum(m.tokens for m in whole) > budget:
            matches = []
            compact_terms = set() if fallback else terms
            for candidate in whole:
                parts = self._compact(candidate, compact_terms, budget)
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
        ranked = _rank(matches, query)
        titles = Counter(m.passage.title for m in ranked)
        for match in ranked:
            if len(selected) == MAX_SLICES:
                partial = True
                break
            if match.tokens > budget:
                partial = True
                continue
            item = _slice(page, match, warnings, titles[match.passage.title] > 1)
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
