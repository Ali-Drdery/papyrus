import json
import socket
import sys
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from benchmarks import evaluate, report
from benchmarks.adapters import Corpus, mock_services
from benchmarks.fixtures.cases import CASES
from benchmarks.metrics import tokenizer

COUNT = tokenizer("estimate")


@pytest.mark.anyio
async def test_approved_mock_baseline_preserves_known_gaps_across_profiles():
    runs = [await evaluate.evaluate(p, COUNT) for p in evaluate.PROFILES]
    efficient, balanced, accuracy = runs
    for run in runs:
        s = report.summarize(run)
        assert run.mode == "mock"
        assert run.pending == ("rendered-board",)
        assert s["passed"] + s["failed"] + s["pending"] == len(CASES)
        assert s["contract_violations"] == {}
        assert s["unexpected_errors"]["hits"] == s["timeouts"]["hits"] == 0
        assert s["http_compliant"]["percent"] == 100
        assert s["valid_schema"]["percent"] == s["within_size_limit"]["percent"] == 100
        assert s["multi_document"]["hits"] == 2
        assert s["stable"]["hits"] == s["concurrent"]["hits"] == 1
        expected_misses = {"crew", "revised-hours", "duplicate-passages"}
        if run.budget == 256:
            expected_misses.add("loan-exception")
            assert s["long_pages"]["exchange_reduction_pct"] is None
        else:
            assert s["long_pages"]["exchange_reduction_pct"] is not None
        assert {t.name for t in run.trials if t.failures} == expected_misses
        assert s["cases"]["duplicate-passages"]["failures"] == ["duplicate_passage"]
        assert s["cases"]["revised-hours"]["supported"] == 0
        assert s["evidence"]["hits"] == (8 if run.budget == 256 else 9)
        assert s["evidence"]["total"] == 11
        assert s["facts"]["hits"] == (15 if run.budget == 256 else 19)
        assert s["latency"]["end_to_end"]["p95_ms"] is None
        assert s["cases"]["no-match"]["exchange_reduction_pct"] is None
    assert report.compare(balanced, efficient)["regressions"] == ["loan-exception"]
    assert report.compare(balanced, accuracy)["regressions"] == []
    assert (
        report.summarize(balanced)["long_pages"]["response_tokens"]
        < report.summarize(accuracy)["long_pages"]["response_tokens"]
    )


@pytest.mark.anyio
async def test_repeats_are_samples_not_extra_cases():
    run = await evaluate.evaluate("balanced", COUNT, repeats=2)
    summary = report.summarize(run)
    assert summary["passed"] == 10
    assert summary["failed"] == 3
    assert summary["evidence"]["hits"] == 18
    assert summary["latency"]["end_to_end"]["n"] == 26
    assert summary["latency"]["end_to_end"]["p95_ms"] is not None
    assert summary["latency"]["/open"]["n"] == 30
    assert summary["all_calls"]["response_bytes"] == sum(
        c.response_bytes for t in run.trials for c in t.calls
    )


@pytest.mark.anyio
async def test_incompatible_or_mislabeled_runs_are_rejected():
    baseline = await evaluate.evaluate("balanced", COUNT)
    for key, changed in {
        "suite": "different",
        "tokenizer": "different",
        "transport": "loopback",
        "pending": (),
        "repeats": 3,
    }.items():
        with pytest.raises(ValueError, match=key):
            report.compare(baseline, baseline.model_copy(update={key: changed}))
    with pytest.raises(ValueError, match="Production"):
        await evaluate.evaluate("balanced", COUNT, mode="production", factory=mock_services)
    with pytest.raises(ValueError, match="factory"):
        await evaluate.evaluate("balanced", COUNT, mode="mixed")
    with pytest.raises(ValueError, match="browser"):
        await evaluate.evaluate("balanced", COUNT, renderer=True)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("slot", "method"),
    [
        ("discovery", "discover"),
        ("ranker", "rank"),
        ("fetcher", "fetch"),
        ("extractor", "extract"),
        ("store", "get"),
    ],
)
async def test_one_adapter_can_be_replaced_without_editing_shared_types(slot, method):
    replacements = []

    def factory(corpus: Corpus):
        services = mock_services(corpus)
        service = getattr(services, slot)
        probe = AsyncMock(spec=service, wraps=service)
        replacements.append(probe)
        return replace(services, **{slot: probe})

    run = await evaluate.evaluate("balanced", COUNT, mode="mixed", factory=factory)
    assert run.mode == "mixed"
    assert len(replacements) == len(run.trials)
    assert getattr(replacements[0], method).await_count >= 1
    assert not run.trials[0].failures


def test_report_cli_is_offline_private_and_refuses_overwrite(monkeypatch, tmp_path, capsys):
    def offline(*args):
        pytest.fail("An offline trial opened a connection")

    monkeypatch.setattr(socket.socket, "connect", offline)
    directory = tmp_path / "check"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evaluate",
            "--profile",
            "all",
            "--output",
            str(directory),
            "--tokenizer",
            "estimate",
            "--strict",
        ],
    )
    assert evaluate.main() == 1
    capsys.readouterr()
    text = (directory / "report.md").read_text()
    assert "No official score" in text and "pending renderer" in text
    assert all(profile in text for profile in evaluate.PROFILES)
    for filename in directory.iterdir():
        data = filename.read_text()
        for excluded in ("https://", "COPPER-OVERRIDE", "silver proofs", "slice_id", "cookie"):
            assert excluded not in data
    saved = (directory / "balanced.json").read_text()
    parsed = json.loads(saved)
    assert parsed["summary"]["passed"] == 10
    assert parsed["run"]["profile"] == "balanced"
    assert "estimate" in parsed["run"]["tokenizer"]
    with pytest.raises(SystemExit) as stop:
        evaluate.main()
    assert stop.value.code == 2
    assert (directory / "balanced.json").read_text() == saved
    for profile, expected in [("balanced", 0), ("token-efficient", 1)]:
        monkeypatch.setattr(
            sys,
            "argv",
            ["report", str(directory / "balanced.json"), str(directory / f"{profile}.json")],
        )
        assert report.main() == expected
        diff = json.loads(capsys.readouterr().out)
        assert diff["supported_delta"] == -expected


@pytest.mark.anyio
async def test_same_quality_but_higher_context_cost_is_visible():
    balanced = await evaluate.evaluate("balanced", COUNT)
    high = await evaluate.evaluate("accuracy-first", COUNT)
    delta = report.compare(balanced, high)
    assert not delta["regressions"]
    assert list(delta["added_tokens_on_passing_cases"]) == ["loan-exception"]
    assert report.summarize(balanced)["warning_codes"].get("partial") == 1
    assert "partial" not in report.summarize(high)["warning_codes"]


@pytest.mark.anyio
async def test_a_static_shell_is_not_a_rendering_success():
    run = await evaluate.evaluate(
        "balanced", COUNT, mode="mixed", factory=mock_services, renderer=True
    )
    assert not run.pending
    assert "empty_outline" in report.summarize(run)["cases"]["rendered-board"]["failures"]


def test_cli_reports_factory_error_without_raw_details(monkeypatch, tmp_path, capsys):
    def faulty(corpus):
        raise LookupError("synthetic-private-adapter-detail")

    monkeypatch.setattr(evaluate, "load_factory", lambda _: faulty)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evaluate",
            "--mode",
            "mixed",
            "--factory",
            "mock:build",
            "--tokenizer",
            "estimate",
            "--output",
            str(tmp_path / "report"),
        ],
    )
    with pytest.raises(SystemExit) as stop:
        evaluate.main()
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert "factory" in err and "synthetic-private-adapter-detail" not in err
    assert not (tmp_path / "report").exists()
