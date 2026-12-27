# Papyrus offline evaluation

Run from the [installed checkout](../README.md#run-from-the-repository-root).
The default command starts no server, uses no accounts and makes no web requests.

```bash
source .venv/bin/activate
python -m benchmarks.evaluate
```

Read `report.md` and `balanced.json` in the printed directory under ignored
`benchmarks/runs/`. Each invocation creates a new directory. A report records
the UTC time, Git revision and dirty flag, fixture digest, adapter mode,
transport, tokenizer, budget, trials and aggregate metrics. It omits page text,
request bodies, URLs and slice IDs. These are local measurements on synthetic
data. They cannot predict an official score.

## Compare budgets and detect regressions

| Profile | Evidence budget per inspection |
|---|---:|
| `token-efficient` | 256 |
| `balanced` (default) | 512 |
| `accuracy-first` | 1,024 |

Only `Settings.evidence_tokens` changes. The engine's public requests stay
identical across profiles. Use a fresh output name each time.

```bash
python -m benchmarks.evaluate --profile all --repeats 3 --output benchmarks/runs/baseline
python -m benchmarks.evaluate --profile balanced --repeats 3 --output benchmarks/runs/candidate
python -m benchmarks.report benchmarks/runs/baseline/balanced.json benchmarks/runs/candidate/balanced.json
```

The report command prints JSON and returns 1 for a new failure, lost source,
citation, quote, fact or supporting span, or more contract or request errors on
a case. It returns 2 for invalid or incompatible reports. Compare the same
fixtures, tokenizer, transport, repeat count and pending set. Profile, revision
and adapter mode may differ. The comparison flags added reply tokens on cases
that passed both runs. Review these and the timing deltas after accuracy.

The evaluator normally exits 0 when it produces the report, including measured
misses. Use `--strict` to exit 1 for any failed active case. Pending work stays
separate. The [mock regression test](../tests/integration/test_evaluation_reports.py)
records the reviewed failure set for each budget. Revisit each change to that
baseline before accepting it.

### Tokenizer

The mock's section hints use `cl100k_base`. For reproducible token measurements,
warm the pinned tiktoken vocabulary once during **online installation**, then
require it offline. Use the same cache directory for both commands.

```bash
export TIKTOKEN_CACHE_DIR="$PWD/benchmarks/.cache/tiktoken"
python -c 'import tiktoken; tiktoken.get_encoding("cl100k_base")'
python -m benchmarks.evaluate --profile all --tokenizer cl100k_base
```

Without that environment variable tiktoken's normal cache is used. A missing or
corrupt vocabulary makes the explicit mode fail offline. The default `auto`
mode then uses a clearly labeled word/punctuation estimate so a fresh checkout
and CI can still exercise the harness. Use `--tokenizer estimate` to force that
path. Do not use estimates for savings claims. Even cl100k_base is a local proxy
until the organizers specify their tokenizer.

## What the measurements mean

The [Reedbank inputs](fixtures/pages.py) and [reviewed labels](fixtures/cases.py)
are original. Expected sources and supporting phrases are fixed before running
the engine. The evaluator follows result order and inspects the first hit (two for the
linked seal and drawer). By default it opens every advertised slice to measure
complete evidence coverage; pass `--opening first` to open only each document's
first advertised slice and measure first-slice/selective opening and its token
and latency cost separately. It never chooses a slice using an answer key. Role cases repeat find to check ordering.
The storage case inspects again, then reopens the original ID twice concurrently.
Every call counts. Each trial gets a fresh service set and store.

- **Accuracy.** Source recall counts distinct expected URLs anywhere in find.
  Top hit checks the first URL. A citation needs grounded content opened from
  the right URL with the reference date in both find and open. A quote is a
  literal, case-sensitive substring. Individual facts count once each. A fully
  supported span needs the quote and all its facts together in one cited
  passage. Extra ungrounded content fails the case. Only source containment
  normalizes whitespace. Multi-document coverage counts independently supported
  sources. Empty and barrier checks contribute no fictional evidence.
- **Cost.** The full-read baseline counts each distinct labeled reference once
  per trial using its full visible text, including irrelevant material. Ignore
  markup, script, style, templates and hidden elements. Count opened content
  independently of outline hints. Separately count the UTF-8 bytes and tokens
  of every serialized response including metadata, warnings, errors and repeats.
  Compare each cost to the same reference with
  `100 × (original − retrieved) / original`. A negative value means expansion.
  Suppress savings on failures and zero baselines. All-call totals still include
  those expenses. Coverage per 1,000 response tokens uses supported spans as
  the numerator. Measure the team's 70% target on supported long pages only.
- **Reliability.** Check success and error schemas, status, content type,
  [byte limits](../docs/contracts.md#http-and-limits), slice IDs, kinds and
  repeat consistency. Expected blocked and missing responses are valid control
  cases. Unexpected errors include timeouts and protocol violations. Rates use
  attempts, except schema and size checks which require a received response.
- **Latency.** A monotonic clock measures each HTTP call and the entire exchange
  including client validation, excluding server setup and offline scoring.
  P95 uses nearest rank with at least 20 samples per group. Counts and costs
  sum across repeats. The median is per trial. A case fails if any trial fails.
  ASGI runs the actual FastAPI routes in process. Add `--loopback` for HTTP over
  temporary 127.0.0.1 ports, without a separately running server.

### What the mocks demonstrate

The pre-labeled fixture extractor reads in document order. The 256-token budget
can fit 248 tokens of tour notes but misses the 35-token rule immediately after
them. The exception limits silver proofs to 48 hours including weekends and
forbids renewal. Losing this qualification or citing a mirror fails even if the
response is smaller. Short sources can cost more in JSON than a full read.

Measured on 26 December 2026 with cl100k_base, fixture digest `e70086a2b546`
(prefix). The full visible loan handbook costs 2,452 tokens. The following
counts cover one exchange per budget, including all warnings and metadata.

| Budget | Loan terms preserved | Opened tokens | All reply tokens | Reply bytes | Exchange reduction |
|---|---|---:|---:|---:|---:|
| 256 | No | 248 | 400 | 1,485 | Ineligible |
| 512 | Yes | 283 | 503 | 1,843 | 79.49% |
| 1,024 | Yes | 573 | 846 | 3,264 | 65.50% |

At 512, the entire suite returned 2,563 tokens over 44 calls and supported
9 of 11 labeled spans. The median was 204 tokens per active case. The
long-page percentage applies only to that page.

The mock ranker ignores roles and freshness. Expect misses on `crew` and
`revised-hours`, plus a duplicate passage failure. The JS shell stays pending
until explicitly enabled. The injection, table, barrier and multi-hop cases use
controlled inputs. They test evidence handling without proving live filtering,
login, rendering, table interpretation or agent reasoning. See the
[adapter checklist](../docs/evaluation-integration.md) before replacing mocks.

## Two local checks

For a clean startup, run `python server.py --port 8787` from the activated
environment. In a second terminal run `.venv/bin/python benchmarks/smoke.py`.
Stop the first server before running the [reviewed official check](runner.md#local-check).
Both should pass on the shared foundation. Neither tests retrieval quality.

See [runner review and run tracking](runner.md) for the source digest, updated
public counts, future operator procedures and the private ledger. Live runs are
outside this development phase.


## Sanitized production diagnostic

When `TAVILY_API_KEY` is available, run the same production adapter path over
`/find -> /inspect -> /open` without printing the key, query, page text, cookies
or full URLs:

```bash
python -m benchmarks.diagnose --query "your public query" --depth 1
```

Use `--url` for direct inspection or `--source` for an explicit site search URL.
The output reports stage status, candidate/slice counts, warnings and per-call
milliseconds only. Never pass secrets as command-line arguments.
