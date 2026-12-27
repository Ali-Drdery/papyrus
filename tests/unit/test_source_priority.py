"""Synthetic lookalikes, rival editions and duplicate coverage. No network."""

from datetime import date

import pytest

from papyrus.core.interfaces import Candidate, SearchContext
from papyrus.core.models import Freshness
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
    from papyrus.discovery.intent import Targets

    for query in (
        "What is the capacity at 3.5 kg?",
        "Which timeout applies to 2.75 ms packets?",
        "What share is 10.5% of the total?",
    ):
        assert Targets.parse(query).versions == frozenset()
    assert Targets.parse("Willow v2.9 manual").versions == frozenset({"2.9"})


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
