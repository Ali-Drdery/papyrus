"""Explainable, deterministic scoring signals for Papyrus ranking."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import unquote, urlsplit

from papyrus.core.interfaces import Candidate, SearchContext
from papyrus.core.models import MAX_RESULTS, FindResult
from papyrus.discovery.intent import Targets
from papyrus.discovery.urls import deduplication_key, is_valid_http_url, normalize_date

_TOKEN_RE = re.compile(r"[\w]+")
_AS_OF_RE = re.compile(r"\bas\s+of\s+([0-9]{4}-[0-9]{2}-[0-9]{2})\b", re.IGNORECASE)
_URL_SPLIT_RE = re.compile(r"[^a-zA-Z0-9]+")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
    }
)

_TEMPORAL_CUES = frozenset(
    {
        "latest",
        "current",
        "currently",
        "recent",
        "recently",
        "today",
        "now",
        "updated",
        "revised",
        "newest",
        "effective",
        "modern",
    }
)

_HISTORICAL_CUES = frozenset(
    {
        "history",
        "historical",
        "archive",
        "archival",
        "archived",
        "ancient",
        "origin",
        "origins",
        "original",
        "classical",
        "classic",
        "century",
        "era",
        "legacy",
        "founded",
    }
)

_PRIMARY_TERMS = frozenset(
    {
        "official",
        "specification",
        "spec",
        "standard",
        "standards",
        "manual",
        "handbook",
        "policy",
        "policies",
        "register",
        "circular",
        "documentation",
        "docs",
        "reference",
        "guide",
        "protocol",
        "statute",
        "law",
        "rfc",
        "report",
        "reports",
        "filing",
        "earnings",
        "statements",
        "charter",
        "bulletin",
        "notice",
        "schedule",
        "index",
        "catalogue",
        "catalog",
        "paper",
        "journal",
        "study",
        "guideline",
        "guidelines",
    }
)

_SECONDARY_TERMS = frozenset(
    {
        "blog",
        "forum",
        "opinion",
        "commentary",
        "mirror",
        "repost",
        "aggregator",
        "roundup",
        "listicle",
        "thread",
        "discussion",
        "rumor",
        "gossip",
        "review",
        "explainer",
        "reviews",
    }
)

_SUPERSEDED_TERMS = frozenset(
    {
        "superseded",
        "deprecated",
        "obsolete",
        "former",
        "outdated",
        "replaced",
        "withdrawn",
        "expired",
        "previous",
        "archived",
        "old",
    }
)

_CURRENT_TERMS = frozenset(
    {
        "current",
        "revised",
        "updated",
        "latest",
        "effective",
        "active",
        "amended",
    }
)

_SPAM_PHRASES = (
    "click here",
    "you won't believe",
    "you wont believe",
    "top 10",
    "buy now",
    "promo code",
    "coupon code",
    "discount code",
    "free download",
    "limited time offer",
    "act now",
    "sponsored post",
    "affiliate link",
    "shocking secret",
    "make money fast",
)

_HIGH_AUTHORITY_SUFFIXES = (".gov", ".edu", ".mil", ".int")
_AUTHORITY_SUBDOMAIN_PREFIXES = (
    "doc.",
    "docs.",
    "developer.",
    "developers.",
    "spec.",
    "standards.",
    "investors.",
    "investor.",
    "pkg.",
)
_PAGE_EXTENSION = re.compile(r"\.(?:x?html?|aspx?|php|pdf|md|txt)$")
_REFERENCE = frozenset({"doc", "docs", "documentation", "manual", "reference", "specification"})
_PREVIEW = frozenset({"preview", "nightly", "beta", "prerelease", "draft"})
_VERSION_SEGMENT = re.compile(r"(?:^|/)v?([1-9]\d{0,2})(?=/|$)", re.I)


@dataclass(frozen=True, slots=True)
class RankerConfig:
    """Tunable, explainable weights and policies for HybridRanker."""

    max_results: int = MAX_RESULTS
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    weight_bm25: float = 1.0
    weight_phrase: float = 1.4
    weight_title: float = 0.9
    weight_authority: float = 0.45
    weight_primary: float = 0.55
    weight_freshness: float = 1.35
    weight_role: float = 2.0
    penalty_superseded: float = 1.1
    penalty_outdated: float = 0.9
    penalty_future_date: float = 2.0
    penalty_missing_date: float = 0.25
    penalty_spam: float = 2.4
    penalty_secondary: float = 0.45
    penalty_near_duplicate: float = 1.35
    bonus_complementary_coverage: float = 1.15
    near_duplicate_jaccard: float = 0.80
    require_query_match: bool = True
    preserve_unverified_snippetless: bool = True
    drop_spam_above: float | None = None
    reference_date: date | None = None
    authority_domains: Mapping[str, float] = field(default_factory=dict)
    spam_domains: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class SignalBreakdown:
    bm25: float
    phrase: float
    title_overlap: float
    authority: float
    primary: float
    freshness: float
    role: float
    coverage_bonus: float
    spam_penalty: float
    duplicate_penalty: float
    superseded_penalty: float
    total: float
    trust: float
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    candidate: Candidate
    norm_url_key: str
    breakdown: SignalBreakdown
    result: FindResult


def _stem(token: str) -> str:
    """Deterministic light English stemmer preserving short tokens and codes."""
    if len(token) < 4 or any(ch.isdigit() for ch in token):
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    for suffix in ("ations", "ation", "tion", "ments", "ment", "ness", "ities", "ity", "al"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    if token.endswith("ing") and len(token) > 5:
        token = token[:-3]
    elif token.endswith("ed") and len(token) > 4:
        token = token[:-2]
    elif token.endswith("ly") and len(token) > 5:
        token = token[:-2]
    elif token.endswith("es") and len(token) > 4 and token[-3] in "sxzho":
        token = token[:-2]
    elif token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    if token.endswith("e") and len(token) > 4:
        token = token[:-1]
    return token


def tokenize(text: str, *, remove_stopwords: bool = False, stem: bool = False) -> list[str]:
    """Tokenize text consistently across query, title, snippet, and URL path."""
    tokens = _TOKEN_RE.findall(text.casefold())
    out: list[str] = []
    for tok in tokens:
        if remove_stopwords and tok in _STOPWORDS:
            continue
        out.append(_stem(tok) if stem else tok)
    return out


def _url_tokens(url: str) -> list[str]:
    parts = urlsplit(url)
    path_and_query = f"{unquote(parts.path)} {parts.query}"
    return [tok.casefold() for tok in _URL_SPLIT_RE.split(path_and_query) if len(tok) >= 2]


def _normalize_phrase(text: str) -> str:
    return " ".join(tokenize(text, remove_stopwords=False, stem=False))


def _extract_as_of_date(query: str) -> date | None:
    match = _AS_OF_RE.search(query)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _is_historical_query(query_tokens: Sequence[str], context: SearchContext) -> bool:
    if context.freshness is not None:
        return False
    token_set = set(query_tokens)
    if token_set & _HISTORICAL_CUES:
        return True
    for tok in query_tokens:
        if len(tok) == 4 and tok.isdigit() and 1500 <= int(tok) <= 2010:
            return True
    return False


def _freshness_is_relevant(query_tokens: Sequence[str], context: SearchContext) -> bool:
    if context.freshness is not None:
        return True
    if _extract_as_of_date(context.query) is not None:
        return True
    if _is_historical_query(query_tokens, context):
        return False
    return bool(set(query_tokens) & _TEMPORAL_CUES)


def _authority_score(host: str, config: RankerConfig) -> float:
    low = host.lower()
    if low in config.authority_domains:
        return max(0.0, min(1.0, config.authority_domains[low]))
    for domain, score in config.authority_domains.items():
        d = domain.lower()
        if low.endswith(f".{d}"):
            return max(0.0, min(1.0, score))
    if any(low.endswith(suffix) for suffix in _HIGH_AUTHORITY_SUFFIXES):
        return 0.85
    if any(low.startswith(prefix) for prefix in _AUTHORITY_SUBDOMAIN_PREFIXES):
        return 0.72
    return 0.35


def _publisher(host: str) -> str:
    # Use the publisher label, never an arbitrary subdomain or query parameter.
    labels = host.rstrip(".").casefold().split(".")
    if (
        len(labels) >= 3
        and len(labels[-1]) == 2
        and labels[-2] in {"com", "org", "co", "gov", "ac"}
    ):
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else ""


def _document_focus(
    path: str,
    publisher: str,
    names: set[str],
    query_terms: set[str],
    title_terms: set[str],
) -> tuple[bool, bool]:
    """Look for the requested subject in the actual page name, not a referrer or snippet."""
    leaf = unquote(path.rstrip("/").rsplit("/", 1)[-1]).casefold()
    stem = _PAGE_EXTENSION.sub("", leaf)
    words = [word for word in _URL_SPLIT_RE.split(stem) if word]
    compact = "".join(words)
    if not 3 <= len(compact) <= 90 or compact.isdigit() or compact == publisher:
        return False, False
    terms = {_stem(word) for word in words if word not in _STOPWORDS}
    subject = terms - _PRIMARY_TERMS - _TEMPORAL_CUES - _SECONDARY_TERMS
    exact = compact in names or stem in names
    agreement = bool(subject and terms <= query_terms and terms <= title_terms) or (
        exact and _stem(stem) in title_terms
    )
    return exact or agreement, agreement


def _spam_score(
    candidate: Candidate, host: str, raw_title_tokens: list[str], config: RankerConfig
) -> float:
    penalty = 0.0
    low_host = host.lower()
    if low_host in config.spam_domains or any(
        low_host.endswith(f".{d.lower()}") for d in config.spam_domains
    ):
        return 1.5
    combined_lower = f"{candidate.title} {candidate.snippet}".casefold()
    phrase_hits = sum(1 for phrase in _SPAM_PHRASES if phrase in combined_lower)
    if phrase_hits:
        penalty += min(1.2, 0.55 * phrase_hits)
    # Keyword stuffing check on title/snippet token diversity.
    all_tokens = tokenize(combined_lower)
    if len(all_tokens) >= 8:
        unique_ratio = len(set(all_tokens)) / len(all_tokens)
        if unique_ratio < 0.42:
            penalty += 0.65
    # Excessive punctuation or shouting caps.
    if candidate.title.count("!") >= 2 or candidate.title.count("?") >= 3:
        penalty += 0.35
    alpha_chars = [c for c in candidate.title if c.isalpha()]
    if len(alpha_chars) >= 12 and sum(c.isupper() for c in alpha_chars) / len(alpha_chars) > 0.8:
        penalty += 0.35
    # Excessively hyphenated hostname often indicates SEO spam domains.
    if low_host.count("-") >= 4:
        penalty += 0.35
    # Very long query strings on spammy SEO landing pages.
    if len(urlsplit(candidate.url).query) > 220:
        penalty += 0.25
    # Repeated identical token dominating title.
    if len(raw_title_tokens) >= 5:
        _, top_count = Counter(raw_title_tokens).most_common(1)[0]
        if top_count / len(raw_title_tokens) >= 0.5:
            penalty += 0.45
    return min(1.5, penalty)


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    union = len(left | right)
    return len(left & right) / union if union else 0.0


def _build_why(reasons: Sequence[str]) -> str:
    if not reasons:
        return "Matched candidate signals."
    text = "; ".join(reasons) + "."
    if len(text) <= 300:
        return text
    # Safely trim on separator boundaries without breaking text.
    clipped: list[str] = []
    total = 1  # trailing period
    for part in reasons:
        extra = len(part) + (2 if clipped else 0)
        if total + extra > 300:
            break
        clipped.append(part)
        total += extra
    return ("; ".join(clipped) + ".") if clipped else text[:297] + "..."


def _compute_trust(
    *,
    relevance_signal: float,
    authority: float,
    primary: float,
    freshness: float,
    role_match: float,
    spam_penalty: float,
    superseded_penalty: float,
    freshness_active: bool,
) -> float:
    """Map signals deterministically into a calibrated confidence value in [0.0, 1.0]."""
    rel_norm = 1.0 - math.exp(-max(0.0, relevance_signal) / 2.2)
    base = 0.42 * rel_norm + 0.20 * authority + 0.16 * max(0.0, primary)
    if freshness_active:
        base += 0.14 * max(0.0, min(1.0, (freshness + 0.5) / 1.5))
    else:
        base += 0.08 * 0.5
    if role_match > 0:
        base += 0.12 * min(1.0, role_match)
    base -= 0.30 * spam_penalty
    base -= 0.22 * superseded_penalty
    return round(max(0.0, min(1.0, base)), 4)


def score_candidates(
    context: SearchContext,
    candidates: Sequence[Candidate],
    config: RankerConfig | None = None,
) -> list[RankedCandidate]:
    """Score, deduplicate, diversify, and deterministically order candidates."""
    cfg = config or RankerConfig()
    raw_query = context.query.strip()
    if not raw_query or not candidates:
        return []

    query_raw_tokens = tokenize(raw_query, remove_stopwords=False, stem=False)
    query_terms = tokenize(raw_query, remove_stopwords=True, stem=True)
    if not query_terms:
        query_terms = [_stem(t) for t in query_raw_tokens]
    query_term_set = set(query_terms)
    wants_reference = bool(_REFERENCE.intersection(query_raw_tokens)) and not (
        _SECONDARY_TERMS.intersection(query_raw_tokens)
    )
    reference_terms = {_stem(word) for word in _REFERENCE}
    query_phrase = _normalize_phrase(raw_query)
    targets = Targets.parse(raw_query)
    names = {
        "".join(query_raw_tokens[i : i + width])
        for width in (1, 2, 3)
        for i in range(len(query_raw_tokens) - width + 1)
        if query_raw_tokens[i] not in _STOPWORDS
    }
    names -= _PRIMARY_TERMS | _SECONDARY_TERMS | _TEMPORAL_CUES

    # Extract 2- and 3-word salient phrases for partial exact-phrase boosts.
    sub_phrases: list[str] = []
    if len(query_raw_tokens) >= 2:
        for size in (3, 2):
            for idx in range(len(query_raw_tokens) - size + 1):
                chunk = query_raw_tokens[idx : idx + size]
                if any(t not in _STOPWORDS for t in chunk):
                    sub_phrases.append(" ".join(chunk))

    role_raw = context.role.strip() if context.role else ""
    role_terms = set(tokenize(role_raw, remove_stopwords=True, stem=True)) if role_raw else set()
    role_phrase = _normalize_phrase(role_raw) if role_raw else ""

    historical = _is_historical_query(query_raw_tokens, context)
    freshness_active = _freshness_is_relevant(query_raw_tokens, context)
    explicit_anchor = _extract_as_of_date(raw_query) or cfg.reference_date

    # Filter valid URLs and prepare parsed candidate records.
    valid_records: list[
        tuple[Candidate, str, str, str | None, list[str], list[str], list[str]]
    ] = []
    parsed_dates: list[date] = []
    for item in candidates:
        if not is_valid_http_url(item.url):
            continue
        cleaned_date_str = normalize_date(item.date)
        cleaned_item = (
            item
            if cleaned_date_str == item.date
            else Candidate(
                url=item.url,
                title=item.title,
                snippet=item.snippet,
                date=cleaned_date_str,
            )
        )
        host = (urlsplit(cleaned_item.url).hostname or "").lower()
        key = deduplication_key(cleaned_item.url)
        title_toks = tokenize(cleaned_item.title, remove_stopwords=False, stem=True)
        snippet_toks = tokenize(cleaned_item.snippet, remove_stopwords=False, stem=True)
        url_toks = [_stem(t) for t in _url_tokens(cleaned_item.url)]
        publisher = _publisher(host)
        if publisher in names:
            url_toks.append(_stem(publisher))
        if cleaned_date_str is not None:
            parsed_dates.append(date.fromisoformat(cleaned_date_str))
        valid_records.append(
            (cleaned_item, key, host, cleaned_date_str, title_toks, snippet_toks, url_toks)
        )

    if not valid_records:
        return []
    paths = {(host, urlsplit(item.url).path) for item, _, host, *_ in valid_records}
    english = {host for host, path in paths if path.startswith("/en/")}
    stable_pages = {
        (_publisher(host), _normalize_phrase(item.title))
        for item, _, host, *_ in valid_records
        if not _PREVIEW.intersection(urlsplit(item.url).path.casefold().split("/"))
    }
    requested_numbers = set(re.findall(r"(?<![\w.])v?([1-9]\d{0,2})(?!\w|\.\d)", raw_query, re.I))

    # Determine anchor date for freshness without wall-clock drift.
    anchor_date: date | None = explicit_anchor
    anchor_is_explicit = explicit_anchor is not None
    if freshness_active and anchor_date is None and parsed_dates:
        anchor_date = max(parsed_dates)

    # Compute document frequencies for smoothed BM25 over the candidate pool.
    doc_count = len(valid_records)
    doc_fields: list[Counter[str]] = []
    doc_lengths: list[float] = []
    df: Counter[str] = Counter()
    for _, _, _, _, title_toks, snippet_toks, url_toks in valid_records:
        counts: Counter[str] = Counter()
        for tok in title_toks:
            counts[tok] += 3
        for tok in url_toks:
            counts[tok] += 2
        for tok in snippet_toks:
            counts[tok] += 1
        doc_fields.append(counts)
        doc_lengths.append(float(sum(counts.values())))
        for term in set(counts.keys()) & query_term_set:
            df[term] += 1

    avg_dl = (sum(doc_lengths) / doc_count) if doc_count and sum(doc_lengths) > 0 else 1.0

    # Score each candidate record; keep the highest-scoring copy per canonical URL key.
    best_by_key: dict[
        str, tuple[tuple[float, float, str, str], RankedCandidate, set[str], set[str]]
    ] = {}
    for idx, (item, key, host, date_str, title_toks, snippet_toks, url_toks) in enumerate(
        valid_records
    ):
        counts = doc_fields[idx]
        dl = doc_lengths[idx]

        # 1. BM25-style relevance
        bm25 = 0.0
        matched_query_terms: set[str] = set()
        for term in query_term_set:
            tf = counts.get(term, 0)
            if tf <= 0:
                continue
            matched_query_terms.add(term)
            idf = math.log(1.0 + (doc_count - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf + cfg.bm25_k1 * (1.0 - cfg.bm25_b + cfg.bm25_b * (dl / avg_dl))
            bm25 += idf * ((tf * (cfg.bm25_k1 + 1.0)) / denom)

        # Normalize BM25 roughly by sqrt(len(query_terms)) for stable weight calibration.
        bm25_scaled = bm25 / math.sqrt(max(1, len(query_term_set)))

        # 2. Exact phrase match
        title_norm = _normalize_phrase(item.title)
        snippet_norm = _normalize_phrase(item.snippet)
        phrase = 0.0
        if len(query_raw_tokens) >= 2 and query_phrase:
            if f" {query_phrase} " in f" {title_norm} ":
                phrase = 1.0
            elif f" {query_phrase} " in f" {snippet_norm} ":
                phrase = 0.75
        if phrase == 0.0 and sub_phrases:
            best_sub = 0.0
            for sp in sub_phrases:
                if f" {sp} " in f" {title_norm} ":
                    best_sub = max(best_sub, 0.45)
                elif f" {sp} " in f" {snippet_norm} ":
                    best_sub = max(best_sub, 0.30)
            phrase = best_sub

        # 3. Title & URL heading overlap
        title_set = set(title_toks)
        url_set = set(url_toks)
        title_hits = len(query_term_set & title_set)
        url_hits = len(query_term_set & url_set)
        title_overlap = (title_hits / len(query_term_set)) if query_term_set else 0.0
        if title_overlap == 0.0 and url_hits:
            title_overlap = 0.35 * (url_hits / len(query_term_set))
        path = urlsplit(item.url).path
        focused_page, corroborated = _document_focus(
            path, _publisher(host), names, query_term_set, title_set
        )
        # For English queries, prefer a matching language or the default route
        # when the provider actually returned alternatives on this host.
        locale = re.fullmatch(r"/([a-z]{2}(?:-[A-Za-z]{2})?)(/.*)", path)
        localized = (
            locale
            and raw_query.isascii()
            and locale[1] not in query_raw_tokens
            and locale[1] != "en"
            and (
                (host, locale[2]) in paths
                or (host in english and set(query_raw_tokens) & (_PRIMARY_TERMS | _STOPWORDS))
            )
        )

        # 4. Source authority
        authority = _authority_score(host, cfg)
        publisher = _publisher(host)
        named = (
            (len(publisher) >= 3 or (len(publisher) == 2 and bool(targets.versions)))
            and not publisher.isdigit()
            and publisher.replace("-", "") in names
        )
        target, target_reason = targets.score(item)

        # 5. Primary vs secondary source preference
        raw_title_tokens = tokenize(item.title, remove_stopwords=False, stem=False)
        raw_url_tokens = _url_tokens(item.url)
        raw_snippet_tokens = tokenize(item.snippet, remove_stopwords=False, stem=False)
        source_vocab = set(raw_title_tokens) | set(raw_url_tokens) | set(host.split("."))
        primary_hits = source_vocab & _PRIMARY_TERMS
        secondary_hits = source_vocab & _SECONDARY_TERMS
        if wants_reference and not named and "questions" in raw_url_tokens:
            secondary_hits.add("questions")
        primary_score = 0.0
        if primary_hits:
            primary_score = min(1.0, 0.55 + 0.2 * (len(primary_hits) - 1))
        elif set(raw_snippet_tokens) & _PRIMARY_TERMS:
            primary_score = 0.15
        if secondary_hits:
            primary_score = -cfg.penalty_secondary
        if named and not secondary_hits:
            primary_score = max(primary_score, 0.65)

        # 6. Freshness & superseded signals (disabled for non-temporal / historical queries)
        freshness_score = 0.0
        superseded_penalty = 0.0
        freshness_note: str | None = None
        if freshness_active:
            superseded_hits = (set(raw_title_tokens) | set(raw_snippet_tokens)) & _SUPERSEDED_TERMS
            current_hits = (set(raw_title_tokens) | set(raw_snippet_tokens)) & _CURRENT_TERMS
            if superseded_hits and not historical:
                superseded_penalty = cfg.penalty_superseded
            if current_hits:
                freshness_score += 0.35
            if date_str is None:
                freshness_score -= cfg.penalty_missing_date
            elif anchor_date is not None:
                cand_date = date.fromisoformat(date_str)
                age_days = (anchor_date - cand_date).days
                if age_days < 0 and anchor_is_explicit:
                    freshness_score -= cfg.penalty_future_date
                    freshness_note = f"after anchor date ({date_str})"
                elif age_days >= 0:
                    max_age = (
                        context.freshness.max_age_days if context.freshness is not None else 365
                    )
                    if age_days <= max_age:
                        decay = max(0.0, 1.0 - (age_days / max(1, max_age)))
                        freshness_score += 0.55 + 0.45 * decay
                        freshness_note = f"fresh ({date_str})"
                    else:
                        freshness_score -= cfg.penalty_outdated
                        freshness_note = f"older ({date_str})"

        # 7. Role-aware relevance
        role_score = 0.0
        if role_terms:
            role_title_hits = len(role_terms & title_set)
            role_url_hits = len(role_terms & url_set)
            role_snippet_hits = len(role_terms & set(snippet_toks))
            if role_phrase and f" {role_phrase} " in f" {title_norm} ":
                role_score = 1.0
            elif role_phrase and f" {role_phrase} " in f" {snippet_norm} ":
                role_score = 0.78
            elif role_title_hits:
                role_score = 0.65 * (role_title_hits / len(role_terms))
            elif role_url_hits:
                role_score = 0.50 * (role_url_hits / len(role_terms))
            elif role_snippet_hits:
                role_score = 0.40 * (role_snippet_hits / len(role_terms))

        # 8. Spam penalty
        spam_penalty = _spam_score(item, host, raw_title_tokens, cfg)

        # An unrelated site can copy an entire title into an SEO slug. Only
        # strengthen a path match if its source and edition also fit.
        if secondary_hits or spam_penalty >= 0.55 or target < 0:
            focused_page = False
        aligned_source = focused_page and corroborated and (named or authority >= 0.72)
        focus = (0.65 if focused_page else 0.0) + (0.75 if aligned_source else 0.0)
        # A reference often documents many options on a single page. Its
        # title may name the module, while a discussion quotes the exact query.
        publisher_manual = bool(
            wants_reference
            and named
            and (source_vocab & _REFERENCE or authority >= 0.72)
            and matched_query_terms - reference_terms - {_stem(publisher)}
            and not secondary_hits
            and spam_penalty < 0.55
            and target >= 0
            and targets.matches_subject(item.title, path)
        )
        if publisher_manual:
            focus += 1.25
            if publisher in raw_title_tokens and _REFERENCE.intersection(raw_title_tokens):
                focus += 1.0
                if _REFERENCE.intersection(raw_url_tokens):
                    focus += 0.5
        # A bare integer is weak evidence of a version. Require independent
        # agreement in both the title and a complete path segment of a manual.
        edition = bool(
            primary_hits
            and not secondary_hits
            and target >= 0
            and requested_numbers.intersection(_VERSION_SEGMENT.findall(path), title_set)
        )
        preview = bool(
            _PREVIEW.intersection(path.casefold().split("/"))
            and not _PREVIEW.intersection(query_raw_tokens)
            and (publisher, title_norm) in stable_pages
        )
        focus += (0.9 if edition else 0) - (0.8 if preview else 0)

        # Skip completely irrelevant candidates when requested.
        if (
            cfg.require_query_match
            and not matched_query_terms
            and role_score == 0.0
            and target <= 0
        ):
            continue
        if cfg.drop_spam_above is not None and spam_penalty >= cfg.drop_spam_above:
            continue

        total = (
            cfg.weight_bm25 * bm25_scaled
            + cfg.weight_phrase * phrase
            + cfg.weight_title * title_overlap
            + cfg.weight_authority * authority
            + cfg.weight_primary * primary_score
            + target
            + focus
            - (1.0 if localized else 0)
            + (1.2 if named and not secondary_hits else 0)
            - (cfg.penalty_secondary if secondary_hits else 0)
            + cfg.weight_freshness * freshness_score
            + cfg.weight_role * role_score
            - cfg.penalty_spam * spam_penalty
            - superseded_penalty
        )

        reasons: list[str] = []
        if bm25_scaled > 0:
            reasons.append("keyword match")
        if phrase >= 0.75:
            reasons.append("exact phrase")
        elif phrase > 0:
            reasons.append("phrase match")
        if title_hits > 0:
            reasons.append("title match")
        elif url_hits > 0:
            reasons.append("URL match")
        if target_reason:
            reasons.append(target_reason)
        if focused_page:
            reasons.append("dedicated page")
        if aligned_source:
            reasons.append("title and document path agree")
        if publisher_manual:
            reasons.append("requested publisher reference")
        if edition:
            reasons.append("number in manual title and path")
        if preview:
            reasons.append("preview has a published alternative")
        if named and not secondary_hits:
            reasons.append("publisher name match")
        if role_score > 0:
            reasons.append("role match")
        if primary_score > 0:
            reasons.append("primary source signal")
        elif primary_score < 0:
            reasons.append("secondary source")
        if authority >= 0.72:
            reasons.append("authoritative domain")
        if historical:
            reasons.append("historical query (no age penalty)")
        elif freshness_note:
            reasons.append(freshness_note)
        elif freshness_active and date_str is None:
            reasons.append("date unknown")
        if superseded_penalty > 0:
            reasons.append("superseded signal")
        if spam_penalty >= 0.35:
            reasons.append("spam penalty")

        relevance_signal = (
            cfg.weight_bm25 * bm25_scaled
            + cfg.weight_phrase * phrase
            + cfg.weight_title * title_overlap
            + target
            + focus
        )
        trust = _compute_trust(
            relevance_signal=relevance_signal,
            authority=authority,
            primary=primary_score,
            freshness=freshness_score,
            role_match=role_score,
            spam_penalty=spam_penalty,
            superseded_penalty=superseded_penalty,
            freshness_active=freshness_active,
        )

        breakdown = SignalBreakdown(
            bm25=round(bm25_scaled, 6),
            phrase=round(phrase, 6),
            title_overlap=round(title_overlap, 6),
            authority=round(authority, 6),
            primary=round(primary_score, 6),
            freshness=round(freshness_score, 6),
            role=round(role_score, 6),
            coverage_bonus=0.0,
            spam_penalty=round(spam_penalty, 6),
            duplicate_penalty=0.0,
            superseded_penalty=round(superseded_penalty, 6),
            total=round(total, 6),
            trust=trust,
            reasons=tuple(reasons),
        )
        result = FindResult(
            url=item.url,
            title=item.title,
            date=date_str,
            trust=trust,
            why=_build_why(reasons),
        )
        ranked = RankedCandidate(
            candidate=item,
            norm_url_key=key,
            breakdown=breakdown,
            result=result,
        )
        # Signature tokens for near-duplicate detection.
        sig_tokens = set(title_toks) | set(snippet_toks)
        order_key = (-round(total, 6), -round(trust, 4), key, item.url)
        existing = best_by_key.get(key)
        if existing is None or order_key < existing[0]:
            best_by_key[key] = (order_key, ranked, matched_query_terms, sig_tokens)

    if not best_by_key:
        if (
            cfg.preserve_unverified_snippetless
            and len(valid_records) == 1
            and not valid_records[0][0].snippet.strip()
        ):
            sole_item, sole_key, sole_host, sole_date, _, _, _ = valid_records[0]
            raw_title_tokens = tokenize(sole_item.title, remove_stopwords=False, stem=False)
            spam_penalty = _spam_score(sole_item, sole_host, raw_title_tokens, cfg)
            if spam_penalty < 0.8 and (
                cfg.drop_spam_above is None or spam_penalty < cfg.drop_spam_above
            ):
                authority = _authority_score(sole_host, cfg)
                trust = round(min(0.25, max(0.0, 0.25 * authority + 0.05)), 4)
                why = "Unverified candidate; no snippet available to confirm lexical match."
                breakdown = SignalBreakdown(
                    bm25=0.0,
                    phrase=0.0,
                    title_overlap=0.0,
                    authority=round(authority, 6),
                    primary=0.0,
                    freshness=0.0,
                    role=0.0,
                    coverage_bonus=0.0,
                    spam_penalty=round(spam_penalty, 6),
                    duplicate_penalty=0.0,
                    superseded_penalty=0.0,
                    total=0.0,
                    trust=trust,
                    reasons=("unverified snippet-less candidate",),
                )
                return [
                    RankedCandidate(
                        candidate=sole_item,
                        norm_url_key=sole_key,
                        breakdown=breakdown,
                        result=FindResult(
                            url=sole_item.url,
                            title=sole_item.title,
                            date=sole_date,
                            trust=trust,
                            why=why,
                        ),
                    )
                ]
        return []

    # Greedy deterministic MMR-style selection for diversity & multi-hop coverage.
    remaining = sorted(best_by_key.values(), key=lambda entry: entry[0])
    limit = max(0, min(cfg.max_results, MAX_RESULTS))
    selected: list[RankedCandidate] = []
    selected_sigs: list[set[str]] = []
    covered_terms: set[str] = set()

    while remaining and len(selected) < limit:
        if not selected:
            _, best, best_terms, best_sig = remaining.pop(0)
            selected.append(best)
            selected_sigs.append(best_sig)
            covered_terms |= best_terms
            continue

        best_idx = 0
        best_adj_key: tuple[float, float, str, str] | None = None
        best_adjusted_candidate: RankedCandidate | None = None
        best_terms_out: set[str] = set()
        best_sig_out: set[str] = set()

        for i, (_, cand, cand_terms, cand_sig) in enumerate(remaining):
            uncovered = cand_terms - covered_terms
            coverage_bonus = (
                cfg.bonus_complementary_coverage * (len(uncovered) / len(query_term_set))
                if query_term_set and uncovered
                else 0.0
            )
            max_sim = max((_jaccard(cand_sig, prev) for prev in selected_sigs), default=0.0)
            same_title = any(
                _normalize_phrase(cand.candidate.title) == _normalize_phrase(prev.candidate.title)
                and urlsplit(cand.candidate.url).hostname == urlsplit(prev.candidate.url).hostname
                for prev in selected
            )
            duplicate = max_sim >= cfg.near_duplicate_jaccard or (same_title and not uncovered)
            dup_penalty = cfg.penalty_near_duplicate if duplicate else 0.0
            adj_total = cand.breakdown.total + coverage_bonus - dup_penalty
            adj_key = (
                -round(adj_total, 6),
                -cand.breakdown.trust,
                cand.norm_url_key,
                cand.candidate.url,
            )
            if best_adj_key is None or adj_key < best_adj_key:
                best_adj_key = adj_key
                best_idx = i
                best_terms_out = cand_terms
                best_sig_out = cand_sig
                extra_reasons = list(cand.breakdown.reasons)
                if coverage_bonus > 0:
                    extra_reasons.append("complementary coverage")
                if dup_penalty > 0:
                    extra_reasons.append("near-duplicate penalty")
                updated_bd = SignalBreakdown(
                    bm25=cand.breakdown.bm25,
                    phrase=cand.breakdown.phrase,
                    title_overlap=cand.breakdown.title_overlap,
                    authority=cand.breakdown.authority,
                    primary=cand.breakdown.primary,
                    freshness=cand.breakdown.freshness,
                    role=cand.breakdown.role,
                    coverage_bonus=round(coverage_bonus, 6),
                    spam_penalty=cand.breakdown.spam_penalty,
                    duplicate_penalty=round(dup_penalty, 6),
                    superseded_penalty=cand.breakdown.superseded_penalty,
                    total=round(adj_total, 6),
                    trust=cand.breakdown.trust,
                    reasons=tuple(extra_reasons),
                )
                updated_res = FindResult(
                    url=cand.candidate.url,
                    title=cand.candidate.title,
                    date=cand.result.date,
                    trust=cand.result.trust,
                    why=_build_why(extra_reasons),
                )
                best_adjusted_candidate = RankedCandidate(
                    candidate=cand.candidate,
                    norm_url_key=cand.norm_url_key,
                    breakdown=updated_bd,
                    result=updated_res,
                )

        remaining.pop(best_idx)
        assert best_adjusted_candidate is not None
        selected.append(best_adjusted_candidate)
        selected_sigs.append(best_sig_out)
        covered_terms |= best_terms_out

    return selected
