# papyrus
Adaptive Evidence Search Engine for AI Agents

**Descendants of the Pharaohs** · Hack the Flame 2.0 · TryProduck, Search for Agents

Papyrus aims to help an agent find a source, inspect a compact outline and open the
exact passage it chose. Correct, attributable evidence comes first. Our target is at
least 70% fewer tokens where the full answer and its qualifications survive.

Choose the [production engine](#production-engine) for live retrieval or the
[mock server](#mock-server) for the synthetic workshop handbook. Both listen on
loopback and keep inspected slices in process memory. Restarting clears the store.

## Run from the repository root

Use Python 3.12 or newer. These commands work in Bash.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints.txt -e ".[dev]"
python -m pip check
python -m pytest -q
ruff check .
ruff format --check .
```

### Production engine

Export `PAPYRUS_SEARXNG_URL` with an authorized SearXNG base URL that supports
JSON search. Omit the `/search` suffix. Start one foreground process.

```bash
python -m papyrus.api.live --port 8787
```

For source-free queries, `--duckduckgo` explicitly opts into the public HTML
provider instead of SearXNG. Use only one provider. DuckDuckGo may block requests.
Without a provider, nonblank `/find` requests return `unsupported`. Direct
`/inspect` and `/open` still work. A supplied `source.search_url` never falls back
to public search. Its [request convention](docs/contracts.md#discovery-uncertainty)
remains unverified.

For JavaScript-only pages, install the optional extra with
`python -m pip install -c constraints.txt -e ".[dev,browser]"`, run
`python -m playwright install chromium` and add `--browser` to the startup command.

For the [reviewed runner](benchmarks/runner.md#local-check), first confirm the
provider works and stop the standalone server. From the repository root, use
the reviewed script path and an exported SearXNG URL.

```bash
env -i PATH="$PWD/.venv/bin:$PATH" MODE=check PORT=8787 \
  PAPYRUS_SEARXNG_URL="${PAPYRUS_SEARXNG_URL:?Set an authorized SearXNG base URL}" \
  ENGINE_CMD='exec .venv/bin/python -m papyrus.api.live --port "$PORT"' \
  QUERY="Python asyncio coroutines and tasks" BENCHMARK_URL=http://127.0.0.1:9 \
  bash "$HOME/Projects/papyrus-benchmark/run-benchmark.sh"
```

To evaluate the same adapters offline, use the local corpus provider and
synthetic HTTP transport. This command makes no external requests.

```bash
python -m benchmarks.evaluate --mode production --factory benchmarks.production:build
```

### Mock server

```bash
python server.py --port 8787
```

The single-process service listens on `http://127.0.0.1:8787`. Leave it running
and use another terminal in this checkout for a complete local exchange.

```bash
.venv/bin/python benchmarks/smoke.py
```

Stop the server with Ctrl+C. For both servers, `--port` overrides
`PORT`. Set `PAPYRUS_EVIDENCE_TOKENS` in the shell to change the local inspection
budget (default 512). See [the shell examples](.env.example). The mock server
and tests make no outbound calls.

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
