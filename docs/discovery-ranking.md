# Discovery and Ranking Implementation Notes

Branch: `rescue/discovery-ranking`
Owned paths: `papyrus/discovery/`, `papyrus/ranking/`, `tests/unit/test_discovery.py`, `tests/unit/test_ranking.py`, and this document.

All five protocols in [interfaces.py](../papyrus/core/interfaces.py) and all `agent-search/1` schemas in [models.py](../papyrus/core/models.py) are unchanged.

## Production adapter classes

### Discovery (`papyrus/discovery/`)

| Class / helper | Purpose |
| --- | --- |
| `ProductionDiscovery` | Implements `papyrus.core.interfaces.Discovery`. Enforces strict source isolation, account scoping, URL validation, deduplication, and provider timeouts. |
| `ConfiguredSourceSearchAdapter` | Isolates `source.search_url` behind explicit `SourceConvention` configuration. Supports JSON/HTML responses, GET/POST, injected `httpx.AsyncBaseTransport` or `httpx.AsyncClient`, byte caps, and origin-scoped cookies. |
| `SourceConvention` | Frozen dataclass specifying verified request/response mappings (`method`, `query_param`, optional `role_param`/`freshness_param`, `response_format`, JSON path/key mappings, HTML CSS selector, `send_account_cookie`). |
| `LocalCorpusProvider` | Offline, stemmed token-matching discovery over an explicit in-memory `Sequence[Candidate]`. |
| `SearXNGProvider` | Optional free/self-hosted SearXNG JSON provider (no paid API key required, never accepts `Account`). |
| `DuckDuckGoHTMLProvider` | Optional free public HTML search provider (never accepts `Account`, never bypasses CAPTCHAs or bot checks). |
| `ConfiguredPublicSearchProvider` | Generic configurable public HTTP search provider (never accepts `Account`). |
| `extract_followup_terms` / `ProductionDiscovery.discover_followup` | Bounded multi-hop follow-up discovery helper extracting distinctive identifiers/proper terms from seed candidates without inventing facts. |
| `deduplicate_candidates`, `deduplication_key`, `account_headers_for_origin`, `normalize_date`, `is_valid_http_url`, `origin_of`, `same_origin` | Shared URL, date, deduplication, and credential-scoping helpers. |

`MockDiscovery` in `papyrus/discovery/mock.py` is preserved untouched for existing fixture tests.

### Ranking (`papyrus/ranking/`)

| Class / helper | Purpose |
| --- | --- |
| `HybridRanker` | Implements `papyrus.core.interfaces.Ranker`. Returns 0–10 contract-compliant `FindResult` items with calibrated `trust` in `[0, 1]` and explainable `why` strings (`<= 300` chars). |
| `RankerConfig` | Frozen dataclass configuring BM25 parameters, signal weights, penalties, `reference_date`, `authority_domains`, `spam_domains`, `require_query_match`, `drop_spam_above`, and `max_results`. |
| `score_candidates` | Pure deterministic scoring function returning `RankedCandidate` records with full `SignalBreakdown`. |

Signals incorporated in `HybridRanker`:
- Smoothed BM25-style relevance across weighted fields (title ×3, URL path ×2, snippet ×1) with lightweight deterministic stemming.
- Exact full-phrase and salient 2–3 word sub-phrase matching.
- Title and URL path term overlap.
- Source authority (configurable `authority_domains` plus generic `.gov`/`.edu`/`.mil`/`.int`, `docs.*`, standards hosts).
- Primary-source preference vs secondary/blog/forum/aggregator penalties.
- Freshness when relevant (`context.freshness`, explicit `as of YYYY-MM-DD` in query, or temporal cues). **Disabled for non-temporal and historical queries**, so authoritative historical sources are not penalized for age. Future documents relative to an explicit `as of` anchor are penalized.
- Role-aware relevance (`context.role` matching in title, URL path, and snippet with stemming).
- Canonical URL deduplication (stripping tracking parameters only in the comparison key; exact original URL strings are preserved).
- Near-duplicate mirror penalty (token Jaccard similarity) and spam/SEO stuffing penalties (configurable `spam_domains`, clickbait phrases, keyword repetition, shouting caps, excessive punctuation/hyphens).
- Gentle MMR-style complementary query-term coverage bonus for multi-hop queries.
- Deterministic tie-breaking independent of input candidate ordering.

`MockRanker` in `papyrus/ranking/mock.py` is preserved untouched for existing fixture tests.

## `source.search_url` verification status

Verified directly against `https://hack.produck.dev/flame/benchmark/` on 2026-12-26:
The official contract documents `source?` solely as:

> Optional `{ search_url: string }` for benchmark test-site search.

No HTTP method, query parameter name, pagination scheme, or response schema is published.
Consequently, `ConfiguredSourceSearchAdapter` **refuses unconfigured URLs with `EngineFailure("unsupported")`** and never guesses `?q=` or invents a protocol. Once organizers publish a convention, register a `SourceConvention` via `by_url` or `by_origin` without modifying callers or contracts.

## Initialization example

```python
from dataclasses import replace

from papyrus.api.app import create_app
from papyrus.core.config import Settings
from papyrus.discovery import (
    ConfiguredSourceSearchAdapter,
    ProductionDiscovery,
    SearXNGProvider,
    SourceConvention,
)
from papyrus.ranking import HybridRanker, RankerConfig

source_adapter = ConfiguredSourceSearchAdapter(
    by_origin={
        # Register ONLY verified conventions:
        # ("https", "example.invalid", 443): SourceConvention(method="GET", query_param="q"),
    }
)
discovery = ProductionDiscovery(
    source_adapter=source_adapter,
    providers=(),  # Optionally pass SearXNGProvider("http://127.0.0.1:8080") etc.
)
ranker = HybridRanker(RankerConfig())

# Wire into Services alongside the fetching, extraction, and storage adapters:
# services = replace(base_services, discovery=discovery, ranker=ranker)
# app = create_app(services, Settings(evidence_tokens=512))
```

## Dependencies

No new dependencies were added. Everything uses the Python standard library plus existing project dependencies (`httpx`, `beautifulsoup4`, `pydantic`). No paid API service is required.

## Verification (synthetic / offline only)

- `ruff format --check papyrus/discovery papyrus/ranking tests/unit/test_discovery.py tests/unit/test_ranking.py` — passed (12 files formatted).
- `ruff check .` — passed.
- `python -m pytest -q` — `183 passed` (synthetic/offline tests including FastAPI `/find` round-trip).
- Offline evaluation harness (`benchmarks.evaluate`, `--profile balanced`, `--mode mixed`, synthetic Reedbank corpus, `estimate` tokenizer — **NOT an official benchmark score**):
  - Mock baseline: `10 passed, 3 failed` (`crew`, `revised-hours`, `duplicate-passages`).
  - With `ProductionDiscovery(local_corpus=corpus.candidates)` + `HybridRanker()`: `11 passed, 2 failed` (`duplicate-passages`, `concurrent-reopen`); evidence hits `10/11` (up from `9/11`), facts `20/22` (up from `19/22`).
  - Fixed from mock baseline: `crew` (role-aware), `revised-hours` (freshness + `as of` date).
  - `seal-to-drawer` (multi-hop), `visitor`, `no-match`, `loan-exception`, `packing-table`, `restricted`, `unavailable`: all passed.

## Known limitations and integration notes

1. **`source.search_url` remains unconfigured by default** until the official convention is published.
2. **External public providers** (`SearXNGProvider`, `DuckDuckGoHTMLProvider`, `ConfiguredPublicSearchProvider`) are opt-in and never enabled implicitly. No external network calls occur unless explicitly configured.
3. **Snippet-less single-doc corpora**: With `require_query_match=True` (the default), `HybridRanker` filters out zero-overlap documents. In the synthetic `concurrent-reopen` storage case, the query (`"Read the inscription again after a second inspection."`) shares no content tokens with the snippet-less title (`"[MOCK] Binding guild imprint"`), so `HybridRanker` intentionally returns `[]`. Integration callers that want fallback passthrough on empty-overlap corpora can set `RankerConfig(require_query_match=False)`.
4. **Duplicate passages inside one page** (`duplicate-passages`) belong to `papyrus/extraction/` and are unaffected by discovery/ranking.
5. **Credential safety**: `Account` cookies are only attached by `ConfiguredSourceSearchAdapter` when `send_account_cookie=True` and `target_url` shares exact `(scheme, hostname, effective_port)` with `account.login_url`. Public `DiscoveryProvider` implementations structurally do not accept `Account`.
6. **Live HTTP fetcher / SSRF**: `ConfiguredSourceSearchAdapter` disables redirects (`follow_redirects=False`) and environment proxies (`trust_env=False`), validates HTTP(S) syntax, and caps response bytes, but live DNS/IP destination validation should be shared with the fetcher module once Rana's/Codex's production fetcher lands.
