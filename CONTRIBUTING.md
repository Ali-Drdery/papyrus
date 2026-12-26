# Contributing to Papyrus

Read [AGENTS.md](AGENTS.md), [workstreams](docs/team-workstreams.md) and
[the API and Python contracts](docs/contracts.md). The foundation is shared.
Choose your assigned feature branch before editing.

```bash
git status --short --branch
git remote get-url origin
git fetch origin
git switch feat/ranking
git pull --ff-only
```

The example uses Abdullah’s branch. Substitute your own branch from the
workstream table. On a new clone, `git switch` can create a local tracking
branch from the matching remote name. If your checkout contains someone else’s
work or histories diverge, preserve both histories and coordinate integration.

## Local checks

Follow the [installation instructions](README.md#run-from-the-repository-root).
Activate the virtual environment and run the same checks as CI.

```bash
source .venv/bin/activate
python -m pip check
ruff check .
ruff format --check .
python -m pytest -q
git diff --check
git status --short --branch
```

Keep tests offline. Use HTTPX transports and synthetic inputs. See
[the tested example exchange](docs/contracts.md#example-exchange-against-the-checked-in-fixture).
For changes affecting startup or the endpoint sequence, also run the
[local smoke client](benchmarks/README.md#two-local-checks).

## Pull requests

- Scope each change to one workstream. Add tests for success, empty data and
  failure. Link the issue and identify affected interfaces and consumers.
- Review `git diff --cached` and `git diff --cached --check` before committing.
  Stage specific files. Exclude personal notes, secrets, real sites, runner
  downloads, response dumps, contact data and local settings.
- Push your feature branch normally. Never force push. Open a pull request into
  `main`, include the exact checks run and known limitations, and obtain review.
  Ask affected owners to review any agreed boundary change.
- When a dependency must change, update `pyproject.toml` and the reviewed
  `constraints.txt` together. Check a clean Python 3.12 install. Put optional
  browser dependencies in the `browser` extra. Keep the default setup small.
- No official practice or final submissions, hidden task access or visibility
  changes during foundation work.
