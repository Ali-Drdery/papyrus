"""Evaluate the offline synthetic corpus. Run from the root with python -m benchmarks.evaluate."""

import argparse
import asyncio
import importlib
import json
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal

from benchmarks.adapters import Corpus, Factory, client_for, has_mocks, mock_services
from benchmarks.exchange import Exchange
from benchmarks.fixtures.cases import CASES
from benchmarks.metrics import Counter, Trial, tokenizer
from benchmarks.report import Mode, Profile, Run, summarize, write_reports
from papyrus.api.app import create_app
from papyrus.core.config import Settings

PROFILES: dict[Profile, int] = {"token-efficient": 256, "balanced": 512, "accuracy-first": 1024}
ROOT = Path(__file__).resolve().parents[1]


def revision() -> tuple[str | None, bool | None]:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args], cwd=ROOT, stderr=subprocess.DEVNULL, text=True
        ).strip()

    try:
        return git("rev-parse", "HEAD"), bool(git("status", "--porcelain"))
    except (OSError, subprocess.CalledProcessError):
        return None, None


async def evaluate(
    profile: Profile,
    counter: Counter,
    *,
    mode: Mode = "mock",
    factory: Factory | None = None,
    repeats: int = 1,
    loopback: bool = False,
    renderer: bool = False,
    opening: Literal["first", "all"] = "all",
) -> Run:
    """Pass a trusted offline factory to test replacements, one fresh service set per case."""
    if (mode == "mock") != (factory is None):
        raise ValueError("Use an offline factory for mixed or production mode only")
    if renderer and factory is None:
        raise ValueError("The mock suite has no browser renderer")
    if repeats < 1:
        raise ValueError("At least one trial is required")
    commit, dirty = revision()
    utc = datetime.now(UTC).isoformat(timespec="seconds")
    settings = Settings(evidence_tokens=PROFILES[profile])
    pending = tuple(c.name for c in CASES if c.needs_browser and not renderer)
    trials: list[Trial] = []
    for case in CASES:
        if case.name in pending:
            continue
        for _ in range(repeats):
            corpus = Corpus.build(case.documents, hints=mode != "production")
            services = (factory or mock_services)(corpus)
            if mode == "production" and has_mocks(services):
                raise ValueError("Production mode cannot use the fixture services")
            try:
                async with client_for(create_app(services, settings), loopback) as client:
                    trials.append(await Exchange(client, opening=opening).run(case, counter))
            finally:
                if close := getattr(services.fetcher, "aclose", None):
                    await close()
    suite = json.dumps([asdict(c) for c in CASES], sort_keys=True).encode()
    return Run(
        commit=commit,
        dirty=dirty,
        utc=utc,
        suite=sha256(suite).hexdigest(),
        profile=profile,
        budget=settings.evidence_tokens,
        mode=mode,
        transport="loopback" if loopback else "asgi",
        tokenizer=counter.name,
        repeats=repeats,
        pending=pending,
        trials=tuple(trials),
        opening=opening,
    )


def load_factory(name: str) -> Factory:
    module, _, attribute = name.partition(":")
    if not module or not attribute.isidentifier():
        raise ValueError("Expected module:function")
    factory = getattr(importlib.import_module(module), attribute)
    if not callable(factory):
        raise TypeError("Expected a callable factory")
    return factory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=[*PROFILES, "all"], default="balanced")
    parser.add_argument("--tokenizer", choices=["auto", "estimate", "cl100k_base"], default="auto")
    parser.add_argument("--output", type=Path, help="A new directory for the reports")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--loopback", action="store_true", help="Use a temporary local HTTP server")
    parser.add_argument("--mode", choices=["mock", "mixed", "production"], default="mock")
    parser.add_argument("--factory", help="Trusted offline service factory as module:function")
    parser.add_argument("--renderer", action="store_true", help="Enable the pending browser case")
    parser.add_argument(
        "--opening",
        choices=["first", "all"],
        default="all",
        help="open every advertised slice (default full coverage) or only the first slice",
    )
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any active case fails")
    args = parser.parse_args()
    directory = args.output or ROOT / "benchmarks/runs" / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )
    if directory.exists():
        parser.error("Output already exists. Choose a new directory.")
    if args.repeats < 1:
        parser.error("--repeats must be positive.")
    if (args.mode == "mock") == bool(args.factory):
        parser.error("Supply --factory for mixed or production mode only.")
    if args.renderer and not args.factory:
        parser.error("--renderer needs a factory with an offline renderer.")
    profiles = list(PROFILES) if args.profile == "all" else [args.profile]
    try:
        counter = tokenizer(args.tokenizer)
    except (ValueError, OSError):
        parser.error("Check the local cl100k_base vocabulary cache. See benchmarks/README.md.")
    try:
        factory = load_factory(args.factory) if args.factory else None
    except Exception:
        parser.error("Cannot load the trusted offline service factory. Use module:function.")
    try:
        runs = [
            asyncio.run(
                evaluate(
                    profile,
                    counter,
                    mode=args.mode,
                    factory=factory,
                    repeats=args.repeats,
                    loopback=args.loopback,
                    renderer=args.renderer,
                    opening=args.opening,
                )
            )
            for profile in profiles
        ]
    except Exception:
        # Third-party service errors can contain request data or account information.
        parser.error("Evaluation failed. Check local transport and adapter mode or factory.")
    try:
        write_reports(runs, directory)
    except OSError:
        parser.error("Cannot create the reports. Choose a new writable output directory.")
    failed = False
    for run in runs:
        summary = summarize(run)
        failed |= bool(summary["failed"])
        print(
            f"{run.mode} {run.profile} ({run.budget}) | {summary['passed']} passed | "
            f"{summary['failed']} failed | {summary['pending']} pending | "
            f"{summary['evidence']['hits']}/{summary['evidence']['total']} supported spans"
        )
    print(f"Local only · {counter.name} · {directory / 'report.md'}")
    return int(args.strict and failed)


if __name__ == "__main__":
    raise SystemExit(main())
