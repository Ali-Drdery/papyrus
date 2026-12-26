# Papyrus contracts · `agent-search/1`

Use the [organizer’s four contract tabs](https://hack.produck.dev/flame/benchmark/#contract)
and [runner](https://hack.produck.dev/flame/run-benchmark.sh) as the external
reference. The executable schemas live in [models.py](../papyrus/core/models.py).
A running instance serves JSON Schema components at
[`/openapi.json`](http://127.0.0.1:8787/openapi.json). Consult the
[verification notes](../benchmarks/README.md) for changes to the event rules.

## HTTP and limits

Send a JSON object by HTTP `POST` to `http://127.0.0.1:8787` with
`Content-Type: application/json`. The guide also permits `localhost`. Use the
exact paths below, with no redirects or trailing slash.

| Path | Success body | Maximum encoded reply | Runner deadline |
| --- | --- | --- | --- |
| `/find` | `FindResponse` | 65,536 bytes (64 KiB) | 20 s, or 60 s for designated large sources |
| `/inspect` | `InspectResponse` | 65,536 bytes (64 KiB) | 20 s, or 60 s for designated large sources |
| `/open` | `OpenResponse` | 262,144 bytes (256 KiB) | 20 s, or 60 s for designated large sources |

The runner allows 30 seconds for server startup. In check mode every call has
20 seconds. For live calls the runner enforces its `timeoutMs` and the smaller of
`maxBytes` and the path limit. It forwards only the body. Neither field belongs
in a request. The guide supplies no rule for recognizing a designated large
source. Papyrus defaults to 19 seconds of cooperative work, leaving a second for
overhead. Only URLs explicitly configured in `Settings.large_source_urls` receive
59 seconds. That set starts empty. Keep I/O cancellable and bound CPU work.

Papyrus measures the **entire serialized UTF-8 JSON** with all keys, metadata,
escaping and warnings. Inspection also checks each future open reply before
saving. A response that cannot fit becomes a small error. Never cut a JSON
document or truncate a passage in a way that changes its meaning.

## Public schemas

All keys are required unless marked `?`. A nullable key must still be present.
Arrays use `[]`, `|` separates alternatives and quoted literals are exact.
Papyrus rejects unknown keys and type coercion. The only optional objects are
`source` and `account`. Omit them when absent. They cannot be explicit nulls.

| Type | JSON shape and constraints |
| --- | --- |
| Common request fields | `contract: "agent-search/1"` and `account?: Account` on **every** request |
| `Account` | `username`, `password`, `login_url`, `cookie`, all strings. Use only for the supplied test site. Never log them. |
| `Source` | `search_url: string` |
| `Freshness` | `max_age_days: integer` greater than zero |
| `Date` | A calendar date string `YYYY-MM-DD` or JSON `null` for an unknown date |
| `Kind` | `"section"`, `"table"` or `"chart"` |
| `SliceID` | String of 1–200 characters, opaque to clients |
| `Warning` | `code` from the warning list below and `detail: string` of at most 300 characters |
| `ErrorResponse` | A sole `error` object containing `code` from the error list below and `message: string` |

| Endpoint | Additional request fields | Success fields |
| --- | --- | --- |
| `/find` | `query: string`, `role: string or null`, `freshness: Freshness or null`, `source?: Source` | `results: FindResult[]`, 0–10, best first. Empty matches are valid. |
| `/inspect` | `url: string`, `query: string` | `outline: OutlineSlice[]`, 0–200, and `warnings: Warning[]` |
| `/open` | `url: string`, `slice_id: SliceID` from inspection of this URL | `slice_id: SliceID` echoed exactly, `kind: Kind`, `content: string`, `date: Date`, `warnings: Warning[]` |

- `FindResult` has `url` (HTTP or HTTPS URL), `title` (string), `date` (Date),
  `trust` (finite number from 0 to 1 inclusive) and `why` (string of at most
  300 characters).
- `OutlineSlice` has `slice_id` (SliceID), `kind` (Kind), `title` (string) and
  `tokens` (nonnegative integer). Each ID identifies one selected passage.
- Both warning arrays must be present, including when empty. Return `[]` if clear.
  Opening requires **no query or token budget**. Send the exact URL and ID,
  with the same optional account used for inspection.

**Local URL policy.** For page and search URLs the scaffold requires absolute
HTTP(S), a host, no embedded credentials, whitespace or backslashes, and valid
ports. It preserves the original string, including case, opaque host tokens,
escaped path components and repeated query parameters. This is syntax checking.
A live fetcher must separately enforce destination, address and redirect policy.
The mock never resolves a host or uses sign-in details.

## Example exchange against the checked-in fixture

### POST `/find`

```json
{
  "contract": "agent-search/1",
  "query": "Which labels go on reusable crates?",
  "role": null,
  "freshness": null
}
```

```json
{
  "results": [{
    "url": "https://papyrus.invalid/workshop",
    "title": "[MOCK] Workshop handbook",
    "date": null,
    "trust": 0.0,
    "why": "[MOCK] Local fixture in file order. No live search or ranking."
  }]
}
```

### POST `/inspect`

```json
{
  "contract": "agent-search/1",
  "url": "https://papyrus.invalid/workshop",
  "query": "Which labels go on reusable crates?"
}
```

```json
{
  "outline": [
    {"slice_id": "mock-8d8ebf6f0661d3b7-labels", "kind": "section", "title": "[MOCK] Labels", "tokens": 11},
    {"slice_id": "mock-8d8ebf6f0661d3b7-returns", "kind": "section", "title": "[MOCK] Returns", "tokens": 12}
  ],
  "warnings": [{"code": "other", "detail": "[MOCK] Synthetic local fixture."}]
}
```

### POST `/open`

```json
{
  "contract": "agent-search/1",
  "url": "https://papyrus.invalid/workshop",
  "slice_id": "mock-8d8ebf6f0661d3b7-labels"
}
```

```json
{
  "slice_id": "mock-8d8ebf6f0661d3b7-labels",
  "kind": "section",
  "content": "[MOCK] Use blue labels for reusable crates.",
  "date": null,
  "warnings": [{"code": "other", "detail": "[MOCK] Synthetic local fixture."}]
}
```

### Optional fields

A complete synthetic find request can also include the following fields. Never
use real credentials in fixtures or copy accounts into responses.

```json
{
  "contract": "agent-search/1",
  "query": "Crate labels",
  "role": "workshop coordinator",
  "freshness": {"max_age_days": 30},
  "source": {"search_url": "https://papyrus.invalid/search"},
  "account": {"username": "MOCK", "password": "", "login_url": "https://papyrus.invalid/login", "cookie": ""}
}
```

### Errors and warnings

Warning codes are `login_required`, `not_found`, `outdated`, `injection`,
`partial` and `other`. Keep details short, safe and free of account data or
untrusted commands. Page warnings appear on inspection and opening. Selection
warnings describe the outline. Slice-specific warnings accompany that slice.

All three endpoints can return an error object in place of success. For example,
an unknown, evicted or differently scoped slice produces this response.

```json
{"error": {"code": "not_found", "message": "The requested page or slice is unavailable."}}
```

The guide specifies the four error codes. The HTTP statuses below are Papyrus
policy. The runner inspects the JSON body and rejects redirects.

| Code | Local HTTP status | Use |
| --- | --- | --- |
| `unsupported` | 422 | Invalid JSON, schema violation or unsupported source convention |
| `blocked` | 403 | Access policy prevents the operation |
| `not_found` | 404 | Missing page or unknown slice in this scope |
| `internal` | 500 or 504 | Invalid or oversized adapter output, other unexpected failure, or deadline exceeded (504) |

Raise `EngineFailure(code)` for expected failures. The API emits fixed messages
and suppresses raw exceptions and request-validation details. An adapter should
never turn a system failure into an empty success. Runner failures such as
`timeout` and `too_large` are transport outcomes, outside the engine error enum.

## Internal interfaces and ownership

The definitions in [interfaces.py](../papyrus/core/interfaces.py) are structural
Python protocols. Implement the signatures below in the indicated modules.
Each method is asynchronous. `Sequence` means `collections.abc.Sequence`.
`Services` holds the five adapters under the names shown.

```python
# Abdullah · papyrus/discovery · Services.discovery
class Discovery(Protocol):
    async def discover(
        self, context: SearchContext, *, source: Source | None, account: Account | None
    ) -> Sequence[Candidate]: ...


# Abdullah · papyrus/ranking · Services.ranker
class Ranker(Protocol):
    async def rank(
        self, context: SearchContext, candidates: Sequence[Candidate]
    ) -> Sequence[FindResult]: ...


# Rana · papyrus/fetching · Services.fetcher
class Fetcher(Protocol):
    async def fetch(self, url: str, *, account: Account | None) -> PageSnapshot: ...


# Nada · papyrus/extraction · Services.extractor
class Extractor(Protocol):
    async def extract(self, page: PageSnapshot, *, query: str, token_budget: int) -> Extraction: ...


# Nada · papyrus/storage · Services.store
class SliceStore(Protocol):
    async def save(self, url: str, scope: bytes, slices: Sequence[OpenResponse]) -> None: ...
    async def get(self, url: str, scope: bytes, slice_id: str) -> OpenResponse | None: ...
```

| Frozen record | Fields in constructor order |
| --- | --- |
| `SearchContext` | `query: str`, `role: str or None`, `freshness: Freshness or None` |
| `Candidate` | `url: str`, `title: str`, `snippet: str = ""`, `date: str or None = None` |
| `PageSnapshot` | `url: str`, `version: str`, `body: str`, `media_type: str`, `date: str or None = None`, `warnings: tuple[EngineWarning, ...] = ()` |
| `SelectedSlice` | `outline: OutlineSlice`, `content: str`, `date: str or None`, `warnings: tuple[EngineWarning, ...] = ()` |
| `Extraction` | `slices: tuple[SelectedSlice, ...]`, `warnings: tuple[EngineWarning, ...] = ()` |
| `Services` | `discovery: Discovery`, `ranker: Ranker`, `fetcher: Fetcher`, `extractor: Extractor`, `store: SliceStore` |

Ali maintains the shared types, fixture composition, integration tests and
benchmark checks. Rana owns [the transport](../papyrus/api/app.py). Keep
`account` out of the ranking and extraction interfaces. Its fields are Pydantic
`SecretStr` values. Only authorized source adapters should unwrap the fields
they actually need. The API derives a process-local keyed scope from all four
values. Anonymous calls have a separate scope. No credentials enter slice storage.

### Selection and reopening

1. Fetch one snapshot for the exact URL. `version` must change when the document
   changes. `body` is decoded text with its declared media type. Use unknown dates
   as `None`. Do not infer a publication date from fetch time.
2. Choose complete evidence at inspection using the query and local token budget.
   Keep each ID unique within the outline, stable for a given selection, and tied
   to the document version and passage. A different passage needs a different ID.
3. The API builds the outline and validates all open replies before saving them
   together. The in-memory store holds up to 512 slices with least-recently-used
   eviction in one process. Replacing the content of a resident ID is an error.
4. Open does one exact lookup. No refetch, reranking, current query or
   recomputation. Return `None` from `get` on a miss. Never substitute a newer
   document. A server restart loses all entries.

### Discovery uncertainty

The [guide](https://hack.produck.dev/flame/benchmark/#contract) documents
`source.search_url` as an optional search URL. The [starter](https://hack.produck.dev/flame/benchmark/#starter)
requires preserving the supplied URLs. Neither publishes a method, search
parameter, template, pagination scheme, result format or source-free search
provider. The runner passes the body through unchanged. Do not append `?q=` or
invent a request field. Keep future handling inside `Discovery.discover` and use
an advertised interface or verified organizer guidance.

[MockDiscovery](../papyrus/discovery/mock.py) supports an omitted source or
exactly `https://papyrus.invalid/search`. It returns one fixture for any nonblank
query, empty results for blank queries and `unsupported` for other search URLs.
The source-less local check needs no credentials. A live adapter must keep site
credentials and opaque URLs inside their authorized origin.

## Integrate one adapter at a time

Use the fixture composition and replace only your service in an isolated test.
This example runs from the project root. Substitute your implementation for
`MockRanker()` in your own branch.

```python
from dataclasses import replace
from pathlib import Path

from papyrus.api.app import create_app
from papyrus.core.config import Settings
from papyrus.fixtures import fixture_services
from papyrus.ranking.mock import MockRanker

services = fixture_services(Path("tests/fixtures/workshop.html"))
app = create_app(replace(services, ranker=MockRanker()), Settings(evidence_tokens=512))
```

See [integration tests](../tests/integration/test_api.py) for HTTPX calls and
adapter injection. Run `python -m pytest -q tests/integration` before requesting
a review. Coordinate schema changes with Ali and affected owners first.
