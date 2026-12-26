# Local verification and benchmark notes

## Two local checks

With `python server.py` running, invoke `.venv/bin/python benchmarks/smoke.py`
from the repository root. This client contacts only loopback, ignores environment
proxies and inspects the first returned slice. It cannot create a remote run.

To check compatibility with the [official Bash runner](https://hack.produck.dev/flame/run-benchmark.sh),
**stop the server first**. Review the runner in a temporary directory. It requires
Bash and Node.js 22+. The following example explicitly selects the local path,
starts a foreground server and sets the service address to an unused loopback port.
A changed download fails the checksum. Review any new revision before using it.

```bash
runner_dir=$(mktemp -d)
curl -fsSL https://hack.produck.dev/flame/run-benchmark.sh -o "$runner_dir/runner.sh"
cat "$runner_dir/runner.sh"
```

```bash
printf '%s  %s\n' 5bf5f8fd7e2edb127a944a6e6db51afa4cf689e4e47990a61598f1708cea298c "$runner_dir/runner.sh" | sha256sum --check - &&
env -i PATH="$PWD/.venv/bin:$PATH" MODE=check PORT=8787 \
  BENCHMARK_URL=http://127.0.0.1:9 QUERY="Which labels go on reusable crates?" \
  bash "$runner_dir/runner.sh"
```

Expected output includes `Engine smoke check passed.` This verifies basic transport
and ID continuity. It provides no evidence of search quality or benchmark accuracy.
CI uses only the repository fixtures and never downloads or executes this script.

## Public information verified on 26 December 2026, 09:02 UTC

- The [guide](https://hack.produck.dev/flame/benchmark/#quickstart) now lists
  **20 public prompts** and **50 non-void practice runs** per team name and IP,
  plus **one non-void final**. The earlier team review recorded 8 prompts and
  20 practice runs. The [practice board data](https://bench.hack.produck.dev/v1/leaderboard/flame)
  at this check also showed 20 total tasks. Keep the team’s conservative 20-run
  planning limit until Ali reconciles the guidance. No attempts are authorized here.
- The team reports **19 hidden final tasks** from organizer announcements. The
  guide and runner do not confirm that count. Never probe for hidden tasks.
- The [guide’s contract tabs](https://hack.produck.dev/flame/benchmark/#contract)
  and linked runner define the API. The runner matches the embedded starter at
  this check. See [local policy and limits](../docs/contracts.md). Review public
  changes before planning any future run.
- The [leaderboard](https://bench.hack.produck.dev/board/flame) shows solved
  tasks and median tokens. The exact grading rubric, tokenizer and tie-breaks
  remain unverified. The [event page](https://hack.produck.dev/flame/) and
  [submission instructions](https://hack.produck.dev/flame/benchmark/#submission)
  describe a separate eventual public hand-in. Keep this repository private until
  the team explicitly authorizes a visibility change.

## Measurement work still to do

Ali owns the offline comparison. Use original, versioned long pages and review
answer support, dates, qualifications and citations before comparing token counts.
Count all serialized replies, including warnings, repeated calls and metadata.
Compare to a full read of the same sources using the same local tokenizer. Report
misses and unsupported answers. Aim for at least 70% reduction when accuracy holds.
This is a team target from the [challenge brief](https://claude.ai/artifact/6JDoXSzzeT7rAVF1Z91x9h)
and prior review. The foundation makes no claim about the organizer’s scoring formula.

Never put real site URLs, run handles, results links, profiles, accounts or private
logs in the repository, test output or GitHub issues. Keep any run ledger outside Git.
