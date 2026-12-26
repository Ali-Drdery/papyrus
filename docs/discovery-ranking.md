# Discovery and Ranking Implementation Notes

Branch: `rescue/discovery-ranking`
Owned paths: `papyrus/discovery/`, `papyrus/ranking/`, `tests/unit/test_discovery.py`, `tests/unit/test_ranking.py`, and this document.

All five protocols in [interfaces.py](../papyrus/core/interfaces.py) and all `agent-search/1` schemas in [models.py](../papyrus/core/models.py) are unchanged.

## Production adapter classes

### Discovery (`papyrus/discovery/`)

| Class / helper | Purpose |
| --- | --- |
| `ProductionDiscovery` | Implements `papyrus.core.interfaces.Discovery`. Enforces strict source isolation, account scoping, URL validation, deduplication, and provider timeouts. |
| `ConfiguredSourceSearchAdapter` | Isolates `source.search_url` behind explicit `SourceConvention` configuration. Supports JSON/HTML responses, GET/POST, injected `httpx.AsyncBaseTransport` or `httpx.AsyncClient`, forced `follow_redirects=False`, IP-literal SSRF checks, byte caps, and origin-scoped cookies. |
| `SourceConvention` | Frozen dataclass specifying verified request/response mappings (`method`, `query_param`, optional `role_param`/`freshness_param`, `response_format`, JSON path/key mappings, HTML CSS selector, `send_account_cookie`). |
| `LocalCorpusProvider` | Offline, stemmed token-matching discovery over an explicit in-memory `Sequence[Candidate]`. Supports `preserve_unverified_snippetless=True` for unindexed sole-candidate corpora without breaking multi-doc or empty `no-match` behavior. |
| `TavilyProvider` | Optional Tavily Search API provider (`POST https://api.tavily.com/search`). Reads key strictly from `TAVILY_API_KEY` via `TavilyProvider.from_env()` (stored as `SecretStr`), forces HTTPS and `follow_redirects=False`, never accepts `Account`, and parses ISO + RFC 2822 dates. |
| `SearXNGProvider` | Optional free/self-hosted SearXNG JSON provider (no paid API key required, never accepts `Account`). |
| `DuckDuckGoHTMLProvider` | Optional free public HTML search provider (never accepts `Account`, unwraps `//duckduckgo.com/l/?uddg=...`, and raises `EngineFailure("blocked")` on HTTP 202/401/403/429 or challenge pages). |
| `ConfiguredPublicSearchProvider` | Generic configurable public HTTP search provider (never accepts `Account`). |
| `extract_followup_terms` / `ProductionDiscovery.discover_followup` | Bounded multi-hop follow-up discovery helper extracting distinctive identifiers/proper terms from seed candidates without inventing facts. |
| `deduplicate_candidates`, `deduplication_key`, `account_headers_for_origin`, `normalize_date`, `is_valid_http_url`, `is_unsafe_ip_literal`, `origin_of`, `same_origin` | Shared URL, date, deduplication, IP-literal SSRF guard, and credential-scoping helpers. |

`MockDiscovery` in `papyrus/discovery/mock.py` is preserved untouched for existing fixture tests.

### Ranking (`papyrus/ranking/`)

| Class / helper | Purpose |
| --- | --- |
| `HybridRanker` | Implements `papyrus.core.interfaces.Ranker`. Returns 0–10 contract-compliant `FindResult` items with calibrated `trust` in `[0, 1]` and explainable `why` strings (`<= 300` chars). |
| `RankerConfig` | Frozen dataclass configuring BM25 parameters, signal weights, penalties, `reference_date`, `authority_domains`, `spam_domains`, `require_query_match`, `preserve_unverified_snippetless`, `drop_spam_above`, and `max_results`. |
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
- Near-duplicate mirror penalty (token Jaccard similarity `>= 0.80`, penalty `1.35`) and spam/SEO stuffing penalties (penalty weight `2.4`, always dominating mirror penalties).
- Gentle MMR-style complementary query-term coverage bonus (`1.15`) for multi-hop queries.
- Sole snippet-less candidate preservation (`preserve_unverified_snippetless=True`): when upstream discovery returns exactly one candidate with an empty snippet and zero lexical overlap (and it is not spam), `HybridRanker` preserves it with capped low trust (`<= 0.25`) and explicit `why = "Unverified candidate; no snippet available to confirm lexical match."`. Empty corpora, multi-doc unrelated corpora, and candidates with non-empty snippets proving non-relevance still return `[]`.
- Deterministic tie-breaking independent of input candidate ordering.

`MockRanker` in `papyrus/ranking/mock.py` is preserved untouched for existing fixture tests.

## `source.search_url` verification status

Re-verified directly against `https://hack.produck.dev/flame/benchmark/` on 2026-12-26:
The official contract documents `source?` solely as:

> Optional `{ search_url: string }` for benchmark test-site search.

No HTTP method, query parameter name, pagination scheme, or response schema is published.
Consequently, `ConfiguredSourceSearchAdapter` **refuses unconfigured URLs with `EngineFailure("unsupported")`** and never guesses `?q=` or invents a protocol.

### Suggested organizer question

> For `agent-search/1` `/find` requests that include `source.search_url`, what HTTP method, query/body parameter names, optional `role`/`freshness` parameter names, authentication/cookie convention, and response format (JSON schema or HTML link structure, plus pagination if any) should engines use? The benchmark contract docs currently specify only `{ search_url: string }`.

## Public search provider status (2026-12-26)

| Provider | Status | Notes |
| --- | --- | --- |
| `LocalCorpusProvider` | Verified offline | Deterministic stemmed lexical search over caller-supplied `Candidate` records; preserves sole snippet-less candidate (scored low-trust by `HybridRanker`) while keeping empty/multi-doc/snippet-mismatch queries returning `[]`. |
| `TavilyProvider` | **Pending live** (awaiting `TAVILY_API_KEY`) | Official `POST https://api.tavily.com/search` implementation verified offline via `httpx.MockTransport` (auth header, payload shape, RFC 2822 dates, dedup, timeouts, 400/401/403/404/422/429/500/302 mapping, failover). `TAVILY_API_KEY` is not set in this environment. |
| `DuckDuckGoHTMLProvider` | Blocked live | `https://html.duckduckgo.com/html/` returned HTTP `202` with `anomaly-modal` anti-bot challenge from this environment. Updated to raise `EngineFailure("blocked")` instead of returning `[]`, and to unwrap `//duckduckgo.com/l/?uddg=...` URLs safely offline. We do not evade or solve bot checks. |
| `SearXNGProvider` | Untested live | Requires a caller-supplied self-hosted/public instance URL (`base_url`); public instances are volatile/rate-limited. Verified offline via `httpx.MockTransport`. |
| `ConfiguredPublicSearchProvider` | Untested live | Generic configurable adapter for any authorized public HTTP search endpoint. Verified offline via `httpx.MockTransport`. |

## Minimal production initialization example

```python
from dataclasses import replace

from papyrus.api.app import create_app
from papyrus.core.config import Settings
from papyrus.discovery import (
    ConfiguredSourceSearchAdapter,
    ProductionDiscovery,
    SourceConvention,
    TavilyProvider,
)
from papyrus.ranking import HybridRanker, RankerConfig

# Configure ONLY organizer-verified source.search_url conventions:
source_adapter = ConfiguredSourceSearchAdapter(
    by_origin={
        # ("https", "example.invalid", 443): SourceConvention(method="GET", query_param="q"),
    },
    allow_private_hosts=False,  # Set True only for an authorized local/private test site.
)
# Optional live web provider (enabled ONLY when TAVILY_API_KEY is exported in environment):
tavily = TavilyProvider.from_env()
providers = (tavily,) if tavily is not None else ()
discovery = ProductionDiscovery(source_adapter=source_adapter, providers=providers)
ranker = HybridRanker(RankerConfig())

# Wire alongside production fetching, extraction, and storage adapters:
# app = create_app(replace(base_services, discovery=discovery, ranker=ranker), Settings())
```

## Security, SSRF, redirects, and account isolation

- **Forced no-redirect**: Both `ConfiguredSourceSearchAdapter` and `_fetch_bytes` pass `follow_redirects=False` on every `client.stream(...)` call, overriding even an injected `httpx.AsyncClient` configured with `follow_redirects=True`. Redirect responses (`3xx`) raise `EngineFailure("internal")`.
- **IP-literal SSRF guard**: `is_unsafe_ip_literal` unconditionally blocks link-local/cloud-metadata (`169.254.0.0/16`, `fe80::/10`), multicast, unspecified, and reserved IP literals. Private/loopback IP literals are blocked whenever `allow_private_hosts=False` (default on `DuckDuckGoHTMLProvider` and `ConfiguredPublicSearchProvider`).
- **Account isolation & CRLF protection**: `account_headers_for_origin` attaches `Cookie` only when `target_url` matches the exact `(scheme, hostname, effective_port)` of `account.login_url` and the cookie contains no `\r`/`\n`. `username`, `password`, and `login_url` are never transmitted. Public `DiscoveryProvider` implementations structurally do not accept `Account`.
- **No secret logging / raw exception leakage**: Exceptions inside `ConfiguredSourceSearchAdapter` are sanitized to `EngineFailure("internal") from None` (timeouts propagate as `TimeoutError`/`httpx.TimeoutException` for API `504` handling).
- **Requirements for the integration agent**:
  1. Add **DNS-resolution IP validation** (blocking resolved private/loopback/metadata IPs, defending against DNS rebinding) in the live outbound fetcher/transport layer shared across discovery and fetching — `is_unsafe_ip_literal` performs no DNS I/O.
  2. Set `allow_private_hosts=False` on `ConfiguredSourceSearchAdapter` in public deployments (keep `True` only for authorized loopback/private benchmark harnesses).
  3. Supply an explicit `SourceConvention` for `source.search_url` only after organizer confirmation.
  4. Never share authenticated `httpx.AsyncClient` cookie jars across different `Account` scopes.
  5. Keep `follow_redirects=False` or re-validate destination IP + origin and strip `Cookie` on cross-origin redirects if redirect following is ever added in `papyrus/fetching/`.

## Dependencies

No new dependencies were added. Uses only the Python standard library and existing project dependencies (`httpx`, `beautifulsoup4`, `pydantic`). No paid API service is required.

## Verification (synthetic / offline only)

- `ruff check .` — passed.
- `ruff format --check .` — passed (`56 files already formatted`).
- `python -m pytest -q` — `200 passed in 5.32s`.
- Offline evaluation harness (`benchmarks.evaluate`, `--profile balanced`, `--mode mixed`, synthetic Reedbank corpus, `estimate` tokenizer — **NOT an official benchmark score**):
  - Mock baseline: `10 passed, 3 failed` (`crew`, `revised-hours`, `duplicate-passages`); evidence `9/11`; facts `19/22`.
  - `HybridRanker` alone (`replace(mock_services(corpus), ranker=HybridRanker())`): **`12 passed, 1 failed`** (`duplicate-passages` only); evidence **`11/11`**; facts **`22/22`**; **0 regressions**.
  - `ProductionDiscovery(local_corpus=corpus.candidates)` + `HybridRanker()`: **`12 passed, 1 failed`** (`duplicate-passages` only); evidence **`11/11`**; facts **`22/22`**; **0 regressions**.

## Remaining blockers

1. **Undocumented `source.search_url` protocol** — awaiting organizer confirmation before enabling live benchmark test-site search.
2. **Live public web search smoke test pending** — `TavilyProvider` is implemented and tested offline, awaiting an authorized `TAVILY_API_KEY` (and confirmation that external providers are permitted by event rules). `DuckDuckGoHTMLProvider` is blocked by HTTP `202` `anomaly-modal`; `SearXNGProvider` requires a self-hosted or authorized reachable instance.
3. **DNS-level SSRF protection** must live in the shared live HTTP transport/fetcher layer owned by the fetching workstream.
4. **`duplicate-passages` failure** is in `papyrus/extraction/` (outside this PR's ownership).
5. **Production integration** with the Codex agent's live fetcher, extractor, and storage modules has not yet been wired or end-to-end tested.
