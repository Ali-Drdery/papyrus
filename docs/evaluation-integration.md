# Evaluating one adapter at a time

Run the [offline baseline](../benchmarks/README.md) on a clean checkout. Keep
the same fixture digest, tokenizer, transport, profile and trial count when
testing a replacement. Leave [all five protocols](../papyrus/core/interfaces.py)
and the public [contracts](contracts.md) unchanged. Use a reviewed branch PR
if an interface needs coordination.

## Inject a service

A trusted local Python factory receives a fresh
[`Corpus`](../benchmarks/adapters.py) for each trial. It contains synthetic
candidates, snapshots and expected HTTP access conditions. The scoring labels
stay with the evaluator. Return a `Services` record. No live providers or
accounts belong in this harness.

For example, create an untracked module in `benchmarks/private/` on the branch
that provides the adapter. Replace the example import with the actual class.

```python
from dataclasses import replace

from benchmarks.adapters import Corpus, mock_services
from papyrus.core.interfaces import Services
from your_module import YourRanker


def build(corpus: Corpus) -> Services:
    return replace(mock_services(corpus), ranker=YourRanker())
```

```bash
python -m benchmarks.evaluate --profile balanced --output benchmarks/runs/reference
python -m benchmarks.evaluate --profile balanced --mode mixed \
  --factory benchmarks.private.adapter:build --output benchmarks/runs/adapter
python -m benchmarks.report benchmarks/runs/reference/balanced.json benchmarks/runs/adapter/balanced.json
```

Name the example module `benchmarks/private/adapter.py`. Importing it executes
local code. Review it first. Use `discovery=`, `fetcher=`, `extractor=` or
`store=` for other replacements. A discovery adapter can consume
`corpus.candidates`. A fetcher can use `corpus.transport()` as its HTTPX
transport, which supplies only synthetic GET/HEAD responses. Unknown paths
return 404. Redirect, delay and login scenarios require separate transport
fixtures. Block external requests in any browser or custom adapter.

Use `--mode mixed` while any fixture service remains. Mocks use pre-counted
`data-tokens` attributes. Ignore those hints when evaluating a real extractor.
For a complete stack, use `--mode production --factory module:build` and keep
the same offline source injection. This strips the hints and rejects the
known mock adapters. Review the factory to confirm other replacements are real.
Add `--renderer` only with an isolated rendering fixture. Production mode here
describes the adapters under test. The input corpus is still synthetic.

## Review gates

### Discovery and ranking · Abdullah

- [ ] Match `Discovery.discover` and `Ranker.rank` with asynchronous calls.
  Keep the account in discovery only. Confirm empty vs unsupported behavior.
- [ ] Check the top hit and source recall for `visitor` and `crew`. The same
  query and source order need different first hits. Repeated orders must match.
- [ ] In `revised-hours` retain the effective date and the revised closing time.
  Freeze any adapter clock to the as-of date in the query. Also test unknown
  dates, shuffled duplicate candidates, ties and the ten-result maximum.
- [ ] Keep the supplied URLs unchanged. Leave the live search convention open
  until supported by published evidence.

### API and fetching · Rana

- [ ] Inject HTTPX transport and verify exact URL, text, version and date.
  Exercise `restricted`, `unavailable`, empty responses and a sign-in shell.
- [ ] Run the [failure tests](../tests/integration/test_failures.py) for
  deadlines, cancellation, byte limits, malformed inputs and fixed errors.
  Test bounded redirects, access control and invalid destinations offline.
- [ ] Recheck [account isolation](../tests/integration/test_api.py) across
  two synthetic accounts, anonymity, session boundaries and redacted failures.
- [ ] With a renderer, verify `rendered-board` fails on the shell and succeeds
  on its final visible text. Verify a static page never invokes the browser.
  Keep this gate pending until the implementation and isolation are reviewed.

### Extraction and storage · Nada

- [ ] Confirm `Extractor.extract` receives each budget. Inspect the
  `loan-exception` case at 256, 512 and 1,024. Retain the complete exception,
  units, negation, no-renewal clause and date in one supporting passage.
- [ ] Preserve inscription punctuation and the correct row, unit and qualifier
  in `packing-table`. Exclude the hidden directive and redundant passages.
  Both `seal-to-drawer` citations must carry the linking ID.
- [ ] Check concurrent and repeated open against the original selection.
  Verify version changes produce distinct IDs, no refetch or recomputation,
  exact URL and account scoping, atomic saves, eviction and safe misses.
  See the [storage tests](../tests/unit/test_storage.py).

### Integration and release · Ali

- [ ] Review every newly failing case and any drop in supported spans before
  considering bytes or timings. Check short-source expansion separately from
  the long-page 70% target. Review the labels with a second reader.
- [ ] Run all checks below. Run the [clean-start checks](../benchmarks/README.md#two-local-checks)
  separately. Keep practice and final disabled. Record remaining gaps in the PR.

```bash
source .venv/bin/activate
python -m pip check
ruff check .
ruff format --check .
python -m pytest -q
python -m benchmarks.evaluate --profile all --repeats 3
git diff --check
git diff --cached --check
```

The foundation has no configured static checker. For the new evaluation code
use the following targeted check with mypy available in an isolated tool
environment. It was exercised with mypy 2.5.0, without changing project dependencies.

```bash
python -m mypy --python-version 3.12 --check-untyped-defs \
  benchmarks tests/unit/test_benchmark_metrics.py \
  tests/integration/test_benchmark_exchange.py tests/integration/test_evaluation_reports.py
```
