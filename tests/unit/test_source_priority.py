"""Synthetic lookalikes, rival editions and duplicate coverage. No network."""

from datetime import date

import pytest

from papyrus.core.interfaces import Candidate, SearchContext
from papyrus.core.models import Freshness
from papyrus.discovery.intent import Targets
from papyrus.ranking import RankerConfig, score_candidates


@pytest.mark.parametrize(
    ("query", "primary", "other"),
    [
        (
            "How does Willow 2.9 handle batch timeouts?",
            Candidate(
                "https://docs.willow.invalid/2.9/batches",
                "Batch operations",
                "Timeouts for grouped work.",
            ),
            Candidate(
                "https://docs.willow.invalid/2.19/batches",
                "How does Willow 2.19 handle batch timeouts?",
                "Includes changes since 2.9.",
            ),
        ),
        (
            "Juniper Marine 2024 annual report cash flow",
            Candidate(
                "https://investors.junipermarine.invalid/reports/2024.pdf",
                "Annual report 2024",
                "Consolidated statements of cash flows.",
            ),
            Candidate(
                "https://roundup.invalid/juniper-marine",
                "Juniper Marine 2024 annual report cash flow",
                "Annual report review and commentary.",
            ),
        ),
        (
            "Mallow 2023 operating margin annual report",
            Candidate(
                "https://mallow.invalid/annual/2023",
                "2023 annual report",
                "Mallow segment results.",
            ),
            Candidate(
                "https://mallow.invalid/annual/2024",
                "Mallow 2024 operating margin annual report",
                "Includes 2023 operating margin tables.",
            ),
        ),
        (
            'Technical specification for "Opal Mini" standby power',
            Candidate(
                "https://opal.invalid/products/mini", "Opal Mini", "Electrical specification."
            ),
            Candidate(
                "https://opal.invalid/products/pro",
                "Opal Pro technical specification for standby power",
                "Comparison with Opal Mini.",
            ),
        ),
        (
            "Field manual BX-7 rated flow rate",
            Candidate(
                "https://docs.velvet.invalid/bx-7", "BX-7 manual", "Water flow specifications."
            ),
            Candidate(
                "https://docs.velvet.invalid/bx-72",
                "Field manual BX-72 rated flow rate",
                "Replaces BX-7.",
            ),
        ),
        (
            "Quarry Kite output in kW",
            Candidate(
                "https://quarry.invalid/kite", "Kite performance data", "Maximum output in kW."
            ),
            Candidate(
                "https://coupon.invalid/deals",
                "Quarry Kite output in kW!!!",
                "Buy now, limited time offer. Sponsored post.",
            ),
        ),
    ],
)
def test_target_document_ahead_of_lookalike_in_either_order(query, primary, other):
    for candidates in ((other, primary), (primary, other)):
        hits = score_candidates(SearchContext(query, None, None), candidates)
        assert hits[0].candidate == primary
        assert 0 <= hits[0].result.trust <= 1


def test_distinct_followup_outranks_repeated_article_with_different_snippets():
    context = SearchContext(
        "Where is the amber relay and which connector is compatible?", None, None
    )
    guide = Candidate(
        "https://docs.quartz.invalid/relay",
        "Amber relay guide",
        "Relay location in the back panel.",
    )
    copy = Candidate(
        "https://docs.quartz.invalid/relay/print",
        "Amber relay guide",
        "Printable edition of our amber relay installation instructions.",
    )
    connector = Candidate(
        "https://parts.quartz.invalid/list", "Compatible connector list", "Amber cable assemblies."
    )
    results = score_candidates(context, [copy, guide, connector])
    assert connector in [r.candidate for r in results[:2]]
    assert results[-1].breakdown.duplicate_penalty > 0


def test_freshness_and_role_still_apply_with_first_party_host_signal():
    current = Candidate(
        "https://docs.forge.invalid/dispatch",
        "Crew dispatch schedule",
        "Northern depot",
        "2026-04-06",
    )
    stale = Candidate(
        "https://forge.invalid/crew",
        "Forge northern depot crew dispatch schedule",
        "Superseded",
        "2025-04-06",
    )
    other = Candidate(
        "https://forge.invalid/public",
        "Forge northern depot dispatch schedule",
        "Visitor times",
        "2026-04-07",
    )
    ctx = SearchContext("Forge northern depot dispatch schedule", "crew", Freshness(max_age_days=7))
    results = score_candidates(
        ctx, [other, stale, current], RankerConfig(reference_date=date(2026, 4, 8))
    )
    assert results[0].candidate == current


def test_decimal_measurements_are_not_treated_as_document_versions():
    for query in (
        "What is the capacity at 3.5 kg?",
        "Which timeout applies to 2.75 ms packets?",
        "What share is 10.5% of the total?",
    ):
        assert Targets.parse(query).versions == frozenset()
    assert Targets.parse("Willow v2.9 manual").versions == frozenset({"2.9"})


@pytest.mark.parametrize("period", ["fiscal year 2025", "FY 2025", "FY25", "FY '25"])
def test_requested_fiscal_period_beats_comparative_year_and_upload_path(period):
    query = f"Larch {period} earnings 2024 comparisons"
    requested = Candidate("https://investors.larch.invalid/2026/results", "Larch Q4FY25 earnings")
    later = Candidate(
        "https://investors.larch.invalid/2025/comparisons",
        "Larch Q4FY26 earnings",
        "Includes 2025 and 2024 comparisons.",
    )
    assert not Targets.parse(query).codes
    for options in ([later, requested], [requested, later]):
        assert score_candidates(SearchContext(query, None, None), options)[0].candidate == requested


def test_fiscal_matching_keeps_explicit_centuries_and_model_identifiers():
    targets = Targets.parse("Holly TX-81 FY2025")
    assert targets.codes == {"tx81"}
    assert targets.score(Candidate("https://holly.invalid/archive", "FY1925"))[0] < 0
    assert targets.score(Candidate("https://holly.invalid/annual_FY25_Q4", "Holly"))[0] > 0
    assert not Targets.parse("As of 2025-01-01 which fiscal year is current?").fiscal_years


def test_publisher_reference_needs_requested_format_and_topic_beyond_the_name():
    module = Candidate(
        "https://briar.invalid/docs/buffer",
        "Briar buffer reference",
        "Pending writes are subject to a per-stream maximum.",
    )
    thread = Candidate(
        "https://help.invalid/questions/21",
        "Briar pending writes maximum buffer size",
        "Answers by readers",
    )
    unrelated = Candidate("https://briar.invalid/docs/photos", "Briar photo reference")
    query = "Briar pending writes maximum buffer size documentation"
    results = score_candidates(SearchContext(query, None, None), [thread, unrelated, module])
    assert results[0].candidate == module
    assert "requested publisher reference" in results[0].breakdown.reasons
    assert "requested publisher reference" not in results[-1].breakdown.reasons
    forum = score_candidates(SearchContext(query + " forum", None, None), [thread, module])
    assert all("requested publisher reference" not in r.breakdown.reasons for r in forum)


def test_decimal_measurement_query_does_not_prefer_version_number():
    query = "What does the manual say about 3.5 kg capacity?"
    good = Candidate(
        "https://docs.gear.invalid/capacity",
        "Capacity guide",
        "Capacity is 3.5 kg for the standard case.",
    )
    bad = Candidate(
        "https://docs.gear.invalid/3.5-release",
        "Version 3.5 release notes",
        "Capacity changes in this release.",
    )
    for candidates in ((bad, good), (good, bad)):
        results = score_candidates(SearchContext(query, None, None), candidates)
        assert results[0].candidate == good


@pytest.mark.parametrize(
    ("query", "primary", "rival"),
    [
        (
            "Drift 2025 annual cash flows property investments and capital expenditure",
            Candidate(
                "https://investors.drift.invalid/2025/cash-flows",
                "2025 annual cash flows",
                "Consolidated results",
            ),
            Candidate(
                "https://investors.drift.invalid/2025/balance-sheets",
                "2025 annual balance sheets",
                "2025 property investments and capital expenditure. Cash reconciliation.",
            ),
        ),
        (
            "Waterfall minimum version relay timeout options reference",
            Candidate(
                "https://docs.river.invalid/reference/waterfall/",
                "Waterfall reference",
                "Relay options and control panel.",
            ),
            Candidate(
                "https://replica.invalid/records/1042",
                "Waterfall reference",
                "Minimum version for relay timeout options.",
            ),
        ),
        (
            "Copper api::time::Timer from_ticks_u32 panic overflow",
            Candidate(
                "https://doc.copper.invalid/api/time/class.Timer.html",
                "Timer in api::time",
                "Timer creation with from_ticks_u32.",
            ),
            Candidate(
                "https://doc.copper.invalid/api/io/class.Timer.html",
                "Timer in api::io",
                "Copper from_ticks_u32 panic overflow errors.",
            ),
        ),
        (
            "Linen 17 timer precision reference",
            Candidate("https://linen.invalid/docs/17/timer", "Linen 17 timer reference"),
            Candidate(
                "https://linen.invalid/docs/current/timer",
                "Linen 20 timer reference",
                "Timer precision in current releases and changes since 17.",
            ),
        ),
    ],
)
def test_manual_path_and_publisher_beat_mentions_in_snippets(query, primary, rival):
    for records in ((rival, primary), (primary, rival)):
        results = score_candidates(SearchContext(query, None, None), records)
        assert results[0].candidate == primary
        assert all(0 <= r.result.trust <= 1 and len(r.result.why) <= 300 for r in results)


def test_preview_is_demoted_only_with_a_peer_and_without_an_explicit_request():
    title = "Mica control panel output levels"
    stable = Candidate("https://docs.mica.invalid/stable/output-levels", title, "Control output.")
    preview = Candidate(
        "https://docs.mica.invalid/preview/output-levels", title, "Control panel output."
    )
    for query, expected in ((title, stable), ("preview " + title, preview)):
        results = score_candidates(SearchContext(query, None, None), [preview, stable])
        assert results[0].candidate == expected
    only = score_candidates(SearchContext(title, None, None), [preview])
    assert only[0].candidate == preview and "alternative" not in only[0].result.why
