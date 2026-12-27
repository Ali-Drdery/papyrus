"""Sanitized local reports and a per-case regression gate."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any, Literal

from benchmarks.metrics import Record, Trial, latency, per_thousand, reduction

type Mode = Literal["mock", "mixed", "production"]
type Profile = Literal["token-efficient", "balanced", "accuracy-first"]


class Run(Record):
    format_version: Literal[1] = 1
    commit: str | None
    dirty: bool | None
    utc: str
    suite: str
    profile: Profile
    budget: int
    mode: Mode
    transport: Literal["asgi", "loopback"]
    tokenizer: str
    repeats: int
    pending: tuple[str, ...]
    trials: tuple[Trial, ...]
    opening: Literal["first", "all"] = "all"


def ratio(hits: int, total: int) -> dict[str, int | float | None]:
    return {"hits": hits, "total": total, "percent": 100 * hits / total if total else None}


def costs(trials: list[Trial]) -> dict[str, Any]:
    """Never credit shorter failures. Include every call in the expense totals."""
    returned = [t.returned for t in trials if t.returned is not None]
    total = sum(returned) if len(returned) == len(trials) else None
    original = sum(t.original_tokens for t in trials)
    evidence = sum(t.retrieved for t in trials)
    valid = bool(original) and all(not t.failures for t in trials) and total is not None
    return {
        "original_tokens": original,
        "original_bytes": sum(t.original_bytes for t in trials),
        "evidence_tokens": evidence,
        "response_tokens": total,
        "response_bytes": sum(c.response_bytes for t in trials for c in t.calls),
        "median_tokens": median(returned) if returned and total is not None else None,
        "evidence_reduction_pct": reduction(original, evidence) if valid else None,
        "exchange_reduction_pct": reduction(original, total)
        if valid and total is not None
        else None,
        "spans_per_1k_response_tokens": per_thousand(
            sum(t.accuracy.supported for t in trials), total
        )
        if total is not None
        else None,
    }


_ADVICE = {
    "ranking": "Check top-hit order for the same query across roles and retain distinct URLs.",
    "freshness": "Check the dated revision against the as-of date before ranking older notices.",
    "injection": "Exclude hidden instructions from results, titles, warnings and opened text.",
    "extraction": "Keep exact wording, exceptions and units together. Remove duplicate passages.",
    "storage": "Compare the selected ID, kind, text and date across repeated and concurrent reads.",
    "multi-hop": "Follow both references and preserve the shared identifier with each source.",
    "access": "Distinguish blocked or missing sources from a successful empty search.",
    "javascript": "Recheck the rendered snapshot separately from the initial HTML shell.",
}


def summarize(run: Run) -> dict[str, Any]:
    groups: dict[str, list[Trial]] = {}
    for trial in run.trials:
        groups.setdefault(trial.name, []).append(trial)
    failed = {t.name for t in run.trials if t.failures}
    calls = [c for t in run.trials for c in t.calls]
    responses = [c for c in calls if c.status is not None]
    scores = [t.accuracy for t in run.trials]

    def coverage(field: str, denominator: str) -> dict[str, int | float | None]:
        return ratio(
            sum(getattr(a, field) for a in scores), sum(getattr(a, denominator) for a in scores)
        )

    issues = Counter(group[0].category for name, group in groups.items() if name in failed)
    violations = Counter(v for c in calls for v in c.violations)
    warnings = Counter(w for c in calls for w in c.warnings)
    long_pages = costs([t for t in run.trials if t.long_page])
    advice = [_ADVICE[k] for k in sorted(issues)]
    if violations:
        advice.insert(0, "Restore HTTP schemas, slice identity and response limits before tuning.")
    if any(c.error == "timeout" for c in calls):
        advice.append("Profile timed-out calls and check cooperative cancellation.")
    if warnings["partial"] and any(t.long_page and t.failures for t in run.trials):
        advice.append("Check whether the budget cut the loan exception after the tour notes.")
    savings = long_pages["exchange_reduction_pct"]
    if run.tokenizer == "cl100k_base" and savings is not None and savings < 70:
        advice.append("Review extra long-page slices against the 70% target. Keep the exception.")
    if run.pending:
        advice.append("Run the pending board case with a controlled renderer.")
    multi = [a for a in scores if a.sources > 1]
    return {
        "passed": len(groups) - len(failed),
        "failed": len(failed),
        "pending": len(run.pending),
        "top_hit": ratio(
            sum(a.top_hit is True for a in scores), sum(a.top_hit is not None for a in scores)
        ),
        "relevant_sources": coverage("found", "sources"),
        "citations": coverage("cited", "sources"),
        "evidence": coverage("supported", "spans"),
        "exact_quotes": coverage("quoted", "spans"),
        "facts": coverage("preserved", "facts"),
        "multi_document": ratio(
            sum(a.covered_documents for a in multi), sum(a.sources for a in multi)
        ),
        "all_calls": costs(list(run.trials)),
        "long_pages": long_pages,
        "latency": {
            **{
                p: latency([c.ms for c in calls if c.path == p])
                for p in ("/find", "/inspect", "/open")
            },
            "end_to_end": latency([t.elapsed_ms for t in run.trials]),
        },
        "timeouts": ratio(sum(c.error == "timeout" for c in calls), len(calls)),
        "unexpected_errors": ratio(sum(bool(c.error or c.violations) for c in calls), len(calls)),
        "contract_violations": dict(violations),
        "warning_codes": dict(warnings),
        "http_compliant": ratio(
            sum(c.status is not None and not c.violations for c in calls), len(calls)
        ),
        "valid_schema": ratio(sum("schema" not in c.violations for c in responses), len(responses)),
        "within_size_limit": ratio(
            sum("response_size" not in c.violations for c in responses), len(responses)
        ),
        "stable": ratio(
            sum(t.stable is True for t in run.trials), sum(t.stable is not None for t in run.trials)
        ),
        "concurrent": ratio(
            sum(t.concurrent is True for t in run.trials),
            sum(t.concurrent is not None for t in run.trials),
        ),
        "failure_categories": dict(issues),
        "recommendations": advice,
        "cases": {
            name: {
                "failures": sorted({failure for trial in group for failure in trial.failures}),
                "failed_trials": sum(bool(t.failures) for t in group),
                "category": group[0].category,
                "supported": sum(t.accuracy.supported for t in group),
                "expected": sum(t.accuracy.spans for t in group),
                "latency": latency([t.elapsed_ms for t in group]),
                **costs(group),
            }
            for name, group in groups.items()
        },
    }


def display(value: float | None, suffix: str = "") -> str:
    return "—" if value is None else f"{value:,.2f}{suffix}"


def markdown(run: Run) -> str:
    s = summarize(run)
    count = s["all_calls"]
    lines = [
        f"## {run.profile} · {run.budget} tokens · {run.mode} · opening {run.opening}",
        "",
        f"{s['passed']} passed · {s['failed']} failed · {s['pending']} pending · "
        f"{run.repeats} trial(s) per active case",
        "",
        f"UTC {run.utc} · Git `{run.commit or 'unknown'}` · dirty {run.dirty} · "
        f"{run.transport} · `{run.tokenizer}` (local approximation) · suite `{run.suite[:12]}`",
        "",
        "| Check | Hits / measured | Rate |",
        "|---|---:|---:|",
    ]
    for key in (
        "evidence",
        "facts",
        "exact_quotes",
        "citations",
        "relevant_sources",
        "top_hit",
        "multi_document",
        "stable",
        "concurrent",
        "http_compliant",
        "valid_schema",
        "within_size_limit",
        "timeouts",
        "unexpected_errors",
    ):
        r = s[key]
        lines.append(
            f"| {key.replace('_', ' ')} | {r['hits']} / {r['total']} | "
            f"{display(r['percent'], '%')} |"
        )
    lines += [
        "",
        "| Case | Spans | Full | Opened | All replies | Reply bytes | "
        "Evidence saving | Exchange saving | Outcome |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, row in s["cases"].items():
        lines.append(
            f"| {name} | {row['supported']}/{row['expected']} | {row['original_tokens']} | "
            f"{row['evidence_tokens']} | {row['response_tokens']} | {row['response_bytes']} | "
            f"{display(row['evidence_reduction_pct'], '%')} | "
            f"{display(row['exchange_reduction_pct'], '%')} | "
            f"{', '.join(row['failures']) or 'pass'} |"
        )
    for name in run.pending:
        lines.append(f"| {name} | — | — | — | — | — | — | — | pending renderer |")
    lines += [
        "",
        f"Totals across all trials (including failures) · {count['original_tokens']} full tokens · "
        f"{count['evidence_tokens']} opened · {count['response_tokens']} in all replies · "
        f"{count['response_bytes']} reply bytes.",
        f"Median reply tokens per exchange {display(count['median_tokens'])}. "
        f"Supported spans per 1,000 reply tokens {display(count['spans_per_1k_response_tokens'])}.",
        "",
        "| Latency | Samples | Median ms | P95 ms |",
        "|---|---:|---:|---:|",
    ]
    for path, times in s["latency"].items():
        lines.append(
            f"| {path} | {times['n']} | {display(times['median_ms'])} | "
            f"{display(times['p95_ms'])} |"
        )
    lines += [
        "",
        "Contract violations · " + counts(s["contract_violations"]),
        "",
        "Warning codes · " + counts(s["warning_codes"]),
        "",
        "Failed cases by category · " + counts(s["failure_categories"]),
        "",
        "### Review next",
        "",
    ]
    lines.extend(
        f"- {tip}" for tip in s["recommendations"] or ["Review against the last accepted baseline."]
    )
    return "\n".join(lines) + "\n"


def counts(values: dict[str, int]) -> str:
    return ", ".join(f"{key} ({n})" for key, n in sorted(values.items())) or "none"


def write_reports(runs: list[Run], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=False)
    sections = [
        "# Papyrus offline evaluation\n\nSynthetic fixtures only. No official score. "
        "Savings require a passing case and nonzero full-text baseline. "
        "P95 requires 20 samples. A dash means unavailable.\n",
        "| Profile | Passed | Failed | Pending | Evidence | Long-page saving | Median tokens |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for run in runs:
        summary = summarize(run)
        data = {"run": run.model_dump(mode="json"), "summary": summary}
        (directory / f"{run.profile}.json").write_text(
            json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        sections.append(
            f"| {run.profile} | {summary['passed']} | {summary['failed']} | {summary['pending']} | "
            f"{display(summary['evidence']['percent'], '%')} | "
            f"{display(summary['long_pages']['exchange_reduction_pct'], '%')} | "
            f"{display(summary['all_calls']['median_tokens'])} |"
        )
    sections.extend("\n" + markdown(run) for run in runs)
    (directory / "report.md").write_text("\n".join(sections), encoding="utf-8")


def compare(before: Run, after: Run) -> dict[str, Any]:
    """Reject incomparable runs. A gain on another case cannot cancel lost support."""

    def violations(t: Trial) -> Counter[str]:
        return Counter(v for c in t.calls for v in c.violations)

    for field in ("suite", "tokenizer", "transport", "repeats", "pending", "opening"):
        if getattr(before, field) != getattr(after, field):
            raise ValueError(f"Different {field}")
    old, new = summarize(before), summarize(after)
    if old["cases"].keys() != new["cases"].keys():
        raise ValueError("Different case sets")
    regressions = set()
    for left, right in zip(before.trials, after.trials, strict=True):
        if left.name != right.name:
            raise ValueError("Different trial order")

        if (
            set(right.failures) - set(left.failures)
            or violations(right) - violations(left)
            or sum(c.error is not None for c in right.calls)
            > sum(c.error is not None for c in left.calls)
            or any(
                getattr(left.accuracy, key) > getattr(right.accuracy, key)
                for key in (
                    "found",
                    "cited",
                    "supported",
                    "quoted",
                    "preserved",
                    "covered_documents",
                )
            )
        ):
            regressions.add(left.name)
    increases = {}
    for name, previous in old["cases"].items():
        current = new["cases"][name]
        if not previous["failures"] and not current["failures"]:
            delta = current["response_tokens"] - previous["response_tokens"]
            if delta > 0:
                increases[name] = delta
    return {
        "before": [before.commit, before.profile, before.mode],
        "after": [after.commit, after.profile, after.mode],
        "regressions": sorted(regressions),
        "added_tokens_on_passing_cases": increases,
        "passed_delta": new["passed"] - old["passed"],
        "supported_delta": new["evidence"]["hits"] - old["evidence"]["hits"],
        "median_tokens": [s["all_calls"]["median_tokens"] for s in (old, new)],
        "median_ms": [s["latency"]["end_to_end"]["median_ms"] for s in (old, new)],
        "response_tokens": [s["all_calls"]["response_tokens"] for s in (old, new)],
        "contract_violations": [s["contract_violations"] for s in (old, new)],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    try:
        runs = [
            Run.model_validate_json(json.dumps(json.loads(p.read_text("utf-8"))["run"]))
            for p in (args.before, args.after)
        ]
        diff = compare(runs[0], runs[1])
    except (OSError, ValueError, TypeError, KeyError):
        parser.error(
            "Invalid or incompatible reports. Check suite, tokenizer, transport and repeats."
        )
    print(json.dumps(diff, indent=2, allow_nan=False))
    return int(bool(diff["regressions"]))


if __name__ == "__main__":
    raise SystemExit(main())
