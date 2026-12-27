"""Recognize explicit document constraints without expanding from untrusted search text."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from papyrus.core.interfaces import Candidate

_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_FISCAL = re.compile(
    r"(?<![^\W_])(?:q[1-4][ _-]*)?(?:fy|fiscal[ _-]+year)[ _-]*['\u2019]?"
    r"((?:19|20)?\d{2})(?:q[1-4])?(?![^\W_])",
    re.I,
)
_VERSION = re.compile(r"(?<![\w.])v?(\d{1,3}(?:\.\d{1,4}){1,3})(?!\w|\.\d)", re.I)
_DATE_DOTTED = re.compile(
    r"^(?:\d{1,2}\.\d{1,2}\.(?:19|20)\d{2}|(?:19|20)\d{2}\.\d{1,2}\.\d{1,2})$"
)
_AFTER_VERSION = re.compile(
    r"^\s*(?:%|‰|°[CFK]?|(?:kg|g|mg|µg|ug|lb|lbs|oz|km|cm|mm|nm|m|ft|in|mi|s|sec|ms|us|ns|"
    r"min|h|hr|hrs|hours?|days?|weeks?|months?|years?|million|billion|trillion|thousand|"
    r"hz|khz|mhz|ghz|w|kw|mw|gw|v|mv|kv|a|ma|j|kj|pa|kpa|mpa|bar|psi|gb|mb|kb|tb|dpi|fps|"
    r"rpm|mph|kph)(?![a-z]))",
    re.I,
)


def _versions(text: str) -> frozenset[str]:
    found: set[str] = set()
    for match in _VERSION.finditer(text):
        value = match.group(1)
        if _DATE_DOTTED.fullmatch(value):
            continue
        if not match.group(0).casefold().startswith("v"):
            if _AFTER_VERSION.match(text[match.end() : match.end() + 24]):
                continue
        found.add(value)
    return frozenset(found)


_CODE = re.compile(r"\b(?:[a-zA-Z]{1,10}[-_]?\d{1,7}[a-zA-Z]?|[A-Z]{2,8} \d{2,7})\b")
_QUOTED = re.compile(r'["“]([^"”\n]{2,100})["”]')
_SYMBOL = re.compile(r"\b[^\W\d_][^\W_]*(?:(?:::|[._/])[^\W\d_][^\W_]*)+\b")
_CUTOFF = re.compile(r"\bas of \d{4}-\d{2}-\d{2}\b", re.I)


def _codes(text: str) -> frozenset[str]:
    return frozenset(
        re.sub(r"[-_ ]", "", code.casefold())
        for code in _CODE.findall(_FISCAL.sub(" ", text))
        if not _YEAR.search(code) and not re.fullmatch(r"v\d+", code, re.I)
    )


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[^\W_]+", text.casefold())) + " "


@dataclass(frozen=True, slots=True)
class Targets:
    years: frozenset[str]
    versions: frozenset[str]
    codes: frozenset[str]
    quotes: tuple[str, ...]
    scopes: tuple[tuple[str, str], ...] = ()
    fiscal_years: frozenset[str] = frozenset()
    literals: tuple[str, ...] = ()

    @classmethod
    def parse(cls, query: str) -> "Targets":
        # A cutoff constrains publication, not the edition of the document.
        subject = _CUTOFF.sub("", query)
        symbols = _SYMBOL.findall(subject)
        literals = tuple(_words(s) for s in _QUOTED.findall(subject) if _words(s).strip())
        scopes = []
        for symbol in symbols:
            if "::" in symbol:
                namespace, name = symbol.rsplit("::", 1)
                scopes.append((_words(namespace), _words(name)))
        return cls(
            frozenset(_YEAR.findall(subject)),
            _versions(subject),
            _codes(subject),
            (*literals, *(_words(s) for s in symbols)),
            tuple(scopes),
            frozenset(_FISCAL.findall(subject)),
            literals,
        )

    def matches_subject(self, title: str, path: str) -> bool:
        """An explicit model or quoted subject must identify the document itself."""
        head = title + " " + unquote(path)
        if self.codes and not self.codes.intersection(_codes(head)):
            return False
        return not self.literals or any(term in _words(head) for term in self.literals)

    def score(self, item: Candidate) -> tuple[float, str]:
        """Prefer an identified document over a comparison that only mentions it."""
        if not (self.years or self.fiscal_years or self.versions or self.codes or self.quotes):
            return 0.0, ""
        parts = urlsplit(item.url)
        path = unquote(parts.path)
        head = item.title + " " + path
        score = 0.0
        # The upload path may name the publication year or a comparative
        # period. Prefer the reporting period explicitly named in the title.
        periods = self.fiscal_years and (_FISCAL.findall(item.title) or _FISCAL.findall(path))
        if periods:
            matched = sum(
                any(year.endswith(period) or period.endswith(year) for period in periods)
                for year in self.fiscal_years
            )
            score += 1.7 * matched / len(self.fiscal_years) if matched else -1.6
        elif self.years:
            dates = set(_YEAR.findall(head))
            fraction = len(self.years & dates) / len(self.years)
            score += 1.2 * fraction if fraction else (-1.0 if dates else 0.0)
        if self.versions:
            editions = _versions(head)
            hit = any(
                v == target or v.startswith(target + ".")
                for target in self.versions
                for v in editions
            )
            score += 1.7 if hit else (-1.6 if editions else 0.0)
        if self.codes:
            codes = _codes(head)
            score += 1.5 if self.codes & codes else (-1.0 if codes else 0.0)
            # A document series may be named in both the publisher and the file.
            series = set(re.findall(r"[a-z]{3,}", parts.hostname or ""))
            if any(re.sub(r"\d.*", "", code) in series for code in self.codes & _codes(path)):
                score += 0.9
        if self.quotes:
            normalized = _words(head)
            route = _words(path)
            score += 2 * sum(q in normalized for q in self.quotes) / len(self.quotes)
            score += 0.5 * sum(q in route for q in self.quotes) / len(self.quotes)
            if route in self.quotes:
                score += 1
            # Reference pages often label a type as "Item in package::module"
            # while the URL places the namespace before the type name.
            if any(ns in route and name in _words(item.title) for ns, name in self.scopes):
                score += 1.5
        if score > 0:
            return score, "requested document match"
        return score, "different edition or identifier" if score < 0 else ""


def focused_query(query: str, items: Sequence[Candidate]) -> str | None:
    """Only retry empty searches or absent document identifiers. Never use page text."""
    if len(query) > 400 or _CUTOFF.search(query):
        return None
    target = Targets.parse(query)
    if items and (
        not (
            target.codes or target.quotes or target.versions or target.years or target.fiscal_years
        )
        or any(target.score(item)[0] > 0 for item in items)
    ):
        return None
    framing = {
        "please",
        "where",
        "what",
        "which",
        "when",
        "how",
        "can",
        "could",
        "find",
        "give",
        "show",
        "tell",
        "me",
        "is",
        "are",
        "was",
        "were",
        "does",
        "did",
        "the",
    }
    terms = [
        token
        for token in re.findall(r'"[^"]+"|\S+', query.rstrip(" ?"))
        if token.casefold() not in framing
    ]
    if len(terms) < 2:
        return None
    if any(
        t.casefold() in {"report", "manual", "docs", "documentation", "specification"}
        for t in terms
    ):
        if "official" not in query.casefold():
            terms.append("official")
    proposal = " ".join(terms)
    return proposal if proposal.casefold() != query.strip().rstrip("?").casefold() else None
