# papyrus
Adaptive Evidence Search Engine for AI Agents

**Descendants of the Pharaohs** · Hack the Flame 2.0 · TryProduck, Search for Agents

Papyrus aims to help an agent find a source, inspect a compact outline and open the
exact passage it chose. Correct, attributable evidence comes first. Our target is at
least 70% fewer tokens where the full answer and its qualifications survive.

**Phase 1 runs locally with synthetic data.** A nonblank query returns the same
`[MOCK]` workshop handbook, in fixture order, with trust zero. Inspection reads two
pre-labeled sections. Opening uses a bounded, account-scoped memory store. There
is no web search, learned ranking, remote fetching, login, browser rendering or
production evidence selection. No benchmark score or token saving is claimed.

## Run from the repository root

Use Python 3.12 or newer. The optional browser dependency is unnecessary for the
fixture server. These commands work in Bash.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints.txt -e ".[dev]"
python -m pip check
python -m pytest -q
ruff check .
ruff format --check .
python server.py --port 8787
```

The single-process service listens on `http://127.0.0.1:8787`. Leave it running
and use another terminal in this checkout for a complete local exchange.

```bash
.venv/bin/python benchmarks/smoke.py
```

Stop the server with Ctrl+C. Restarting clears all slices. `--port` overrides
`PORT`. Set `PAPYRUS_EVIDENCE_TOKENS` in the shell to change the local inspection
budget (default 512). See [the shell examples](.env.example). No dotenv loader or
API key is needed. The project and tests make no outbound calls after installation.

## Integration map

| Call | Service boundary | Starting point |
| --- | --- | --- |
| `POST /find` | Discovery → ranking | Abdullah · `feat/ranking` |
| `POST /inspect` | Fetch → select → save | Rana · `feat/api-fetching` and Nada · `feat/evidence` |
| `POST /open` | Look up the exact URL, access scope and slice ID | Rana and Nada |
| Contract, tests and measurement | Wire schemas, fixture assembly and local checks | Ali · `feat/integration` |

Read [the contracts and JSON exchanges](docs/contracts.md), then
[each workstream’s first task](docs/team-workstreams.md). See
[contributing](CONTRIBUTING.md) and [agent instructions](AGENTS.md) before editing.
[Local benchmark checks](benchmarks/README.md) explain the organizer’s smoke
test, revised practice counts and remaining unknowns.

Keep the [repository](https://github.com/Ali-Drdery/papyrus) private during
development. Do not create a practice or final run from this scaffold.
