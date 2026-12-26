# Parallel workstreams

Start from the published foundation on your own branch. Each workstream can
replace one [service](contracts.md#internal-interfaces-and-ownership) in tests
while the others still use fixtures. Submit small pull requests against `main`.
No one needs a live benchmark run to start.

| Owner | Branch | Owned paths |
| --- | --- | --- |
| Ali Mostafa | `feat/integration` | `papyrus/core/`, `papyrus/fixtures.py`, `server.py`, integration tests, benchmarks, docs, packaging and CI |
| Rana | `feat/api-fetching` | `papyrus/api/`, `papyrus/fetching/` |
| Abdullah | `feat/ranking` | `papyrus/discovery/`, `papyrus/ranking/` |
| Nada | `feat/evidence` | `papyrus/extraction/`, `papyrus/storage/` |

Each owner adds module tests under `tests/unit/` and original fixtures under a
distinct subdirectory of `tests/fixtures/`. Coordinate any shared fixture or
contract change with Ali. Avoid changing another owner’s modules in your PR.

## Ali · Integration and benchmark

**First task** — Add an offline end-to-end case using an original long document
with a necessary exception. Record the exact supporting span and expected source
before measuring cost.

- **Inputs** — The current fixture services, public schemas, branch PRs and
  the [local verification procedure](../benchmarks/README.md).
- **Work** — Build reusable checks for answer support, source and date, timing,
  encoded bytes and token use across the full response sequence. Include empty,
  conflicting and stale evidence. Keep baselines versioned and private logs out
  of Git. Coordinate interface changes, PR order and a clean-start rehearsal.
- **Deliverables** — A deterministic local benchmark command, original evaluation
  cases with reviewed labels, a reproducible comparison and integrated app wiring.
- **Acceptance** — A clean checkout passes tests and the local smoke check.
  A missing exception or wrong citation fails the case even with a smaller
  response. Report accuracy first, then token savings and latency. The 70%
  target cannot override correctness. No real submissions.

## Rana · Backend and fetching

**First task** — Implement `Fetcher.fetch` with an injected HTTPX transport.
Start with a synthetic static HTML page and a 200 response containing only a
sign-in form. Exercise both without making a network call.

- **Inputs** — `Account`, `PageSnapshot`, `EngineFailure`, runner deadlines,
  URL rules and the `create_app` composition point. Nada can use the same
  snapshot format while the fetcher is under development.
- **Work** — Validate destinations and resolved addresses before live access,
  revalidate redirects, limit bytes and time, isolate accounts by site, detect
  access barriers and preserve the requested URL. Return decoded text, media
  type, stable version, reliable date if known and safe warnings. Keep routes
  compatible. Reserve Playwright for a later proven JavaScript-only case.
- **Deliverables** — An injectable HTTP fetcher and offline tests for static,
  gated, blocked, missing, redirected, oversized and timed-out responses.
- **Acceptance** — Static content needs no browser. A sign-in shell never
  becomes evidence. Private addresses and unsafe redirects are refused in live
  mode. Credentials never reach another origin, logs or responses. Two accounts
  cannot share a session. Existing deadline and size tests stay green.

## Abdullah · Discovery and ranking

**First task** — Implement `Ranker.rank` on shuffled synthetic `Candidate`
records. Use one query with two roles, dated primary sources and duplicates.
Write down the desired first hit for each role before tuning.

- **Inputs** — `SearchContext`, `Source`, `Candidate`, `FindResult`, the
  optional account and the [unresolved search convention](contracts.md#discovery-uncertainty).
  Start with local candidates while Rana works on transport.
- **Work** — Build separate discovery and ranking adapters. Preserve supplied
  URLs. Parse only verified search interfaces. Support an explicit source-free
  local corpus, distinguish no matches from unsupported sources, deduplicate
  results and rank by relevance, role, freshness and evidence quality.
- **Deliverables** — A fixture-based discovery adapter, deterministic ranker,
  labeled original examples and tests for ordering, ambiguity and missing dates.
- **Acceptance** — Correct primary sources stay first when input order changes.
  Role and date changes affect the right results. Return 0–10 distinct links,
  valid trust values and concise supported reasons. No guessed parameter names,
  invented links, task-specific answers or credential forwarding.

## Nada · Evidence extraction and storage

**First task** — Implement `Extractor.extract` on a local `PageSnapshot`
containing a heading, a table with units and an exception. Open the chosen
row twice and compare both replies with the original source.

- **Inputs** — `PageSnapshot`, query, local budget, `SelectedSlice`,
  `Extraction`, `SliceStore` and the existing `MemorySliceStore`. Use local
  decoded pages until Rana’s fetcher is available.
- **Work** — Select complete passages, retain headings, units, negation, table
  headers and attribution. Separate valid quotations from instructions addressed
  to the agent. Track dates, count tokens and bind IDs to version and passage.
  Exercise cache isolation, eviction and concurrent selections.
- **Deliverables** — A query-aware extractor, scoped storage tests and
  original section, table, chart and conflicting-version fixtures.
- **Acceptance** — No more than 200 unique outline IDs. Open reproduces the
  correct selected text, kind, date and warnings without refetch or selection.
  Stale or mismatched IDs fail safely. Required qualifications survive. If a
  complete passage cannot fit, report partial coverage instead of inventing text.

## Integration order

1. Agree on example records and expected outcomes in the relevant issue.
   Use `dataclasses.replace` with `fixture_services` to test each adapter alone.
2. Request review from Ali and any owner consuming a changed boundary. Update
   shared types, examples and contract tests together in a coordinated PR.
3. Ali integrates reviewed implementations, reruns all checks, then repeats the
   local rehearsal with fresh inputs. Keep explicit fixture wiring available for tests.
4. Resolve the search convention and large-source designation with organizers
   before relying on them. Only a separate, explicit team decision can authorize
   practice or final submissions or a change in repository visibility.
