# Flame runner review and operator notes

## Local check

Retrieved the [official Bash script](https://hack.produck.dev/flame/run-benchmark.sh)
over HTTPS on 2026-12-26 at 14:04 UTC. Its bytes matched the embedded
[starter](https://hack.produck.dev/flame/benchmark/#starter), confirmed again at
14:20 UTC. Bash 5.3.20 and Node 22.24.0 passed locally. The script requires Bash
and Node 22 or newer. The reviewed SHA-256 is
`5bf5f8fd7e2edb127a944a6e6db51afa4cf689e4e47990a61598f1708cea298c`.

From the checkout root, stop any existing server on 8787. Download outside Git
and review before executing. Check the host, startup command, mode branch,
destinations and cleanup against the current guide. Stop on any changed digest.

```bash
runner_dir=$(mktemp -d)
curl -q -fsS --proto '=https' https://hack.produck.dev/flame/run-benchmark.sh -o "$runner_dir/runner.sh"
cat "$runner_dir/runner.sh"
bash --version
node --version
```

```bash
printf '%s  %s\n' 5bf5f8fd7e2edb127a944a6e6db51afa4cf689e4e47990a61598f1708cea298c "$runner_dir/runner.sh" | sha256sum --check - &&
env -i PATH="$PWD/.venv/bin:$PATH" MODE=check PORT=8787 \
  ENGINE_CMD="python3 server.py --port 8787" BENCHMARK_URL=http://127.0.0.1:9 \
  QUERY="Which labels go on reusable crates?" bash "$runner_dir/runner.sh"
```

Expect `Engine smoke check passed.` The clean environment excludes contact and
resume variables. The service override stays on loopback. Check mode only
calls the local engine. Never pipe a download into a shell.

### Behavior reviewed

- The script validates the port and runtime, refuses an occupied port, runs
  `ENGINE_CMD` via Bash in a new process group and waits up to 30 seconds for
  127.0.0.1. Use a trusted foreground command. Exit traps stop that group.
- Check mode POSTs a query with null role and freshness to `/find`, inspects
  the first URL, then opens the first ID using that URL. No redirects. It
  checks JSON and basic continuity with 20 seconds per call. Use the local
  evaluator for strict [schema validation](../docs/contracts.md).
- Live modes use HTTPS at `bench.hack.produck.dev`. Creating a run sends
  registration data to `POST /v1/runs`. The script polls and posts replies at
  `/v1/runs/{id}/steps`, dispatches concurrent local requests, then polls
  `GET /v1/runs/{id}` for grading. It prints a private resume value and result
  URL. Never capture or share the terminal output.
- Only the supplied body reaches the engine. The runner enforces the smaller
  of the supplied byte ceiling and 64/64/256 KiB for find/inspect/open. It uses
  the supplied timeout. The guide allows 20 seconds, or 60 on designated large
  sources. There is still no published designation rule or search method for
  `source.search_url`. Do not invent either.

## Allowances and discrepancies

| Public information observed on 26 December 2026 (UTC) | Practice prompts | Non-void practices |
|---|---:|---:|
| Earlier team review around 07:50 | 8 | 20 |
| Foundation review at 09:02 | 20 | 50 |
| [Guide](https://hack.produck.dev/flame/benchmark/#practice-tasks) and [public board data](https://bench.hack.produck.dev/v1/leaderboard/flame) at 14:20 | 55 | 50 per [quickstart](https://hack.produck.dev/flame/benchmark/#quickstart) |

The same team name and IP share the allowance, including **one non-void final**.
Keep the team cap at **20 practices** until the organizers confirm otherwise.
The remaining allowance depends on prior activity. Reconcile it
before authorization. Never seek hidden tasks. The
[board](https://bench.hack.produck.dev/board/flame) and guide do not establish an
official tokenizer or grading formula. A scored run and the separate
[project hand-in](https://bench.hack.produck.dev/submit) serve different purposes.
Keep the project private during development.

## Future operator reference

**No live commands are part of local validation or CI.** Only a separately
authorized operator may run them after reviewing the current guide, digest,
allowance, chosen revision and engine settings. Keep private inputs in the
operator's environment, away from Git, logs and shell history. Use the reviewed
foreground command and port. Clear the local-only service override for live use.

| Intent after team approval | Manual procedure |
|---|---|
| New practice | Clear `RESUME`. Supply `NAME`, `TEAM_NAME`, `EMAIL` and `ENGINE_NAME` privately. The name, team and engine appear publicly. Run `MODE=practice bash "$runner_dir/runner.sh"`. |
| New final | Confirm the finals window, signed-off commit and unused allowance. Use the same registration setup and run `MODE=final bash "$runner_dir/runner.sh"` once. |
| Interrupted practice or final | Restore the original revision, settings and mode. Privately export the original printed `RESUME` value. Invoke the script in that same mode. The reviewed script skips creation when resuming. If the handle is unavailable, stop and reconcile with the organizers. Never retry by creating a substitute run. |

The [starter notes](https://hack.produck.dev/flame/benchmark/#starter) list
3 new submission attempts per minute and 10 per hour per IP, plus 2,400 step
requests per minute per run. Wait for the reported interval on a rate-limited
submission. The runner retries rate-limited steps within a 120-second window.

### Private ledger

Keep a header-only copy of [the example](ledger.example.csv) outside the
checkout with owner-only access. The example row illustrates a plan, with no
scores. Use one row per authorized run and update that same row on resume.
Record UTC, commit, profile, change since the previous attempt, outcome, solved
and total tasks, reported median tokens and any reported latency with statistic
and units. Leave unavailable fields blank. Track failure categories without
source data. Never enter contact data, account information, handles or result URLs.

For confirmed non-void practice count P, internal remaining is `max(0, 20 − P)`
and the currently published remaining is `max(0, 50 − P)`. Track the final
separately. Void outcomes do not consume these quotas. Resolve pending outcomes
before spending another attempt. Local checks never create a ledger entry.
