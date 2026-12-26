"""Offline counters and source-bound checks. No answer model or official scoring rules."""

import math
import os
import re
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from statistics import median
from typing import Literal

import tiktoken
from pydantic import BaseModel, ConfigDict

from benchmarks.fixtures.cases import Case
from papyrus.core.models import FindResult, OpenResponse

# Cache key and content hash for the cl100k_base vocabulary pinned by tiktoken.
_CACHE_KEY = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
_VOCAB_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
_ESTIMATE = re.compile(r"\w+|[^\w\s]")


@dataclass(frozen=True)
class Counter:
    name: str
    count: Callable[[str], int]


def tokenizer(choice: str = "auto") -> Counter:
    """Avoid tiktoken's first-use download on a cold or corrupt cache."""
    if choice not in {"auto", "cl100k_base", "estimate"}:
        raise ValueError("Unknown tokenizer")
    if choice != "estimate":
        directory = os.getenv("TIKTOKEN_CACHE_DIR", os.getenv("DATA_GYM_CACHE_DIR"))
        if directory is None:
            directory = os.path.join(tempfile.gettempdir(), "data-gym-cache")
        cache = Path(directory) / _CACHE_KEY
        if (
            directory
            and cache.is_file()
            and sha256(cache.read_bytes()).hexdigest() == _VOCAB_SHA256
        ):
            encoding = tiktoken.get_encoding("cl100k_base")
            return Counter("cl100k_base", lambda text: len(encoding.encode_ordinary(text)))
        if choice == "cl100k_base":
            raise ValueError("Missing or invalid cl100k_base cache. See benchmarks/README.md")
    return Counter("word-punctuation-estimate-v1", lambda text: len(_ESTIMATE.findall(text)))


def reduction(original: int, retrieved: int) -> float | None:
    """Negative values are legitimate. Zero-length references have no defined saving."""
    if any(type(n) is not int or n < 0 for n in (original, retrieved)):
        raise ValueError("Expected nonnegative integer token counts")
    return 100 * ((original - retrieved) / original) if original else None


def per_thousand(supported: int, response_tokens: int) -> float | None:
    if any(type(n) is not int or n < 0 for n in (supported, response_tokens)):
        raise ValueError("Expected nonnegative integer counts")
    return (1000 * supported / response_tokens) if response_tokens else None


def latency(samples: Sequence[float]) -> dict[str, int | float | None]:
    """Nearest-rank P95 is only reported with at least 20 observations."""
    n = len(samples)
    return {
        "n": n,
        "median_ms": median(samples) if n else None,
        "p95_ms": sorted(samples)[math.ceil(0.95 * n) - 1] if n >= 20 else None,
    }


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Measurement(Record):
    path: Literal["/find", "/inspect", "/open"]
    status: int | None
    ms: float
    response_bytes: int
    response_tokens: int | None
    evidence_tokens: int
    error: str | None
    violations: tuple[str, ...]
    warnings: tuple[str, ...]


class Accuracy(Record):
    sources: int
    top_hit: bool | None
    found: int
    cited: int
    spans: int
    quoted: int
    supported: int
    facts: int
    preserved: int
    covered_documents: int


class Trial(Record):
    name: str
    category: str
    long_page: bool
    failures: tuple[str, ...]
    accuracy: Accuracy
    original_tokens: int
    original_bytes: int
    elapsed_ms: float
    calls: tuple[Measurement, ...]
    stable: bool | None
    concurrent: bool | None

    @property
    def returned(self) -> int | None:
        if any(c.response_tokens is None for c in self.calls):
            return None
        return sum(c.response_tokens or 0 for c in self.calls)

    @property
    def retrieved(self) -> int:
        return sum(c.evidence_tokens for c in self.calls)


def _contains(text: str, fact: str) -> bool:
    # Avoid credit for e.g. "12.5 kg" inside "112.5 kg".
    return re.search(r"(?<!\w)" + re.escape(fact) + r"(?!\w)", text) is not None


def assess(
    case: Case, results: Sequence[FindResult], opened: Sequence[tuple[str, OpenResponse]]
) -> tuple[Accuracy, set[str]]:
    """Evaluate labels only after the HTTP trace is complete. Never steer the trace."""
    documents = {d.slug: d for d in case.documents}
    sources = {support.source for support in case.expected}
    urls = [item.url for item in results]
    visible = {d.url: " ".join(d.visible_text().split()) for d in case.documents}
    failures: set[str] = set()
    if len(set(urls)) != len(urls):
        failures.add("duplicate_result")
    if case.expected:
        if not results or results[0].url != documents[case.expected[0].source].url:
            failures.add("ranking")
        if any(url not in visible for url in urls):
            failures.add("unknown_source")
    elif case.barrier:
        if urls != [case.documents[0].url] or opened:
            failures.add("barrier")
    elif results:
        failures.add("expected_empty")

    # Require a visible, contiguous source span. Whitespace normalization applies
    # only to provenance; the quotation itself must match character for character.
    grounded: list[tuple[str, OpenResponse]] = []
    for url, item in opened:
        content = " ".join(item.content.split())
        if not content or content not in visible.get(url, ""):
            failures.add("unsupported_content")
        else:
            grounded.append((url, item))

    found = {slug for slug in sources if documents[slug].url in urls}
    if found != sources:
        failures.add("missing_source")
    cited: set[str] = set()
    covered: set[str] = set()
    quoted = supported = preserved = 0
    for label in case.expected:
        url = documents[label.source].url
        candidates = [result for result in results if result.url == url]
        slices = [item for origin, item in grounded if origin == url]
        correct_date = bool(candidates) and all(row.date == label.date for row in candidates)
        if any(row.date != label.date for row in candidates) or any(
            item.date != label.date for item in slices
        ):
            failures.add("date")
        valid = [s.content for s in slices if s.date == label.date and correct_date]
        if valid:
            cited.add(label.source)
        quoted += any(label.quote in text for text in valid)
        preserved += sum(any(_contains(text, fact) for text in valid) for fact in label.facts)
        # Fragments split across incompatible slices cannot reconstitute a qualification.
        if any(
            label.quote in text and all(_contains(text, fact) for fact in label.facts)
            for text in valid
        ):
            covered.add(label.source)
            supported += 1

    spans = len(case.expected)
    facts = sum(len(label.facts) for label in case.expected)
    if cited != sources:
        failures.add("citation")
    if quoted < spans:
        failures.add("quotation")
    if preserved < facts:
        failures.add("facts")
    if supported < spans:
        failures.add("evidence")
    if len(sources) > 1 and covered != sources:
        failures.add("multi_hop")
    return Accuracy(
        sources=len(sources),
        top_hit="ranking" not in failures if sources else None,
        found=len(found),
        cited=len(cited),
        spans=spans,
        quoted=quoted,
        supported=supported,
        facts=facts,
        preserved=preserved,
        covered_documents=len(covered),
    ), failures
