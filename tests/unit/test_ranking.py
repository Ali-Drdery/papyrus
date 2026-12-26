"""Offline unit tests for papyrus.ranking.HybridRanker."""

from __future__ import annotations

import itertools
import random
from datetime import date

import pytest

from papyrus.core.interfaces import Candidate, SearchContext
from papyrus.core.models import MAX_RESULTS, FindResponse, FindResult, Freshness
from papyrus.ranking import HybridRanker, RankerConfig, score_candidates

pytestmark = pytest.mark.anyio


def _ctx(query: str, role: str | None = None, days: int | None = None) -> SearchContext:
    return SearchContext(
        query=query,
        role=role,
        freshness=Freshness(max_age_days=days) if days is not None else None,
    )


async def test_empty_inputs_and_irrelevant_queries_return_empty():
    ranker = HybridRanker()
    docs = [
        Candidate("https://example.org/bakery", "Sourdough Recipes", "Flour, water, salt."),
        Candidate(
            "https://example.org/trains", "Regional Rail Map", "Timetable for express trains."
        ),
    ]
    assert await ranker.rank(_ctx(""), docs) == []
    assert await ranker.rank(_ctx("   "), docs) == []
    assert await ranker.rank(_ctx("sourdough"), []) == []
    assert await ranker.rank(_ctx("lunar iceboat register"), docs) == []


async def test_relevant_outranks_irrelevant_and_exact_phrase_wins():
    ranker = HybridRanker()
    docs = [
        Candidate(
            "https://example.org/random",
            "Annual Weather Log",
            "Rain measurements for coastal towns.",
        ),
        Candidate(
            "https://example.org/scattered",
            "Notes on Storage",
            "Cold areas may hold sealed crates with assorted stickers and tags.",
        ),
        Candidate(
            "https://example.org/exact",
            "Reusable Crate Labels",
            "Standard blue reusable crate labels for warehouse inventory.",
        ),
    ]
    results = await ranker.rank(_ctx("reusable crate labels"), docs)
    assert len(results) == 2
    assert results[0].url == "https://example.org/exact"
    assert "exact phrase" in results[0].why
    assert 0.0 <= results[0].trust <= 1.0


async def test_shuffled_candidate_order_is_completely_invariant():
    ranker = HybridRanker()
    docs = [
        Candidate(
            "https://docs.example.org/spec",
            "Official Access Policy",
            "Visitor and staff badge procedures.",
            "2025-02-01",
        ),
        Candidate(
            "https://blog.example.org/thoughts",
            "Badge Policy Blog Post",
            "Personal opinion on badge procedures.",
            "2025-02-02",
        ),
        Candidate(
            "https://docs.example.org/spec?utm_source=mirror",
            "Official Access Policy",
            "Visitor and staff badge procedures.",
            "2025-02-01",
        ),
        Candidate(
            "https://example.org/unrelated",
            "Gardening Tips",
            "Watering schedules for tomatoes.",
        ),
    ]
    ctx = _ctx("access badge policy", role="visitor", days=30)
    expected = await ranker.rank(ctx, docs)
    for perm in itertools.permutations(docs):
        actual = await ranker.rank(ctx, perm)
        assert [r.url for r in actual] == [r.url for r in expected]
        assert [r.trust for r in actual] == [r.trust for r in expected]


async def test_role_specific_queries_pick_role_appropriate_top_hit():
    ranker = HybridRanker()
    docs = [
        Candidate(
            "https://site.invalid/visitor-guide",
            "Visitor Guide to the East Wing",
            "Public entry opens at 10:30.",
        ),
        Candidate(
            "https://site.invalid/crew-guide",
            "Rigging Crew Guide to the East Wing",
            "Crew entry opens at 07:15.",
        ),
    ]
    visitor_hits = await ranker.rank(_ctx("When can I enter the east wing?", role="visitor"), docs)
    crew_hits = await ranker.rank(
        _ctx("When can I enter the east wing?", role="rigging crew"), docs
    )
    assert visitor_hits[0].url == "https://site.invalid/visitor-guide"
    assert crew_hits[0].url == "https://site.invalid/crew-guide"
    assert "role match" in visitor_hits[0].why
    assert "role match" in crew_hits[0].why


async def test_freshness_prefers_current_and_respects_as_of_date():
    ranker = HybridRanker()
    docs = [
        Candidate(
            "https://site.invalid/hours-2024",
            "Superseded Library Hours Circular",
            "Former Friday closing hours.",
            "2024-12-10",
        ),
        Candidate(
            "https://site.invalid/hours-2025-mar",
            "Current Library Hours Circular",
            "Revised Friday closing hours.",
            "2025-03-05",
        ),
        Candidate(
            "https://site.invalid/hours-2025-jun",
            "Updated Library Hours Circular",
            "Future revision to Friday closing hours.",
            "2025-06-01",
        ),
    ]
    ctx = _ctx("As of 2025-03-07, what are the library closing hours on Fridays?", days=7)
    results = await ranker.rank(ctx, docs)
    assert results[0].url == "https://site.invalid/hours-2025-mar"
    assert results[0].date == "2025-03-05"
    assert "fresh (2025-03-05)" in results[0].why
    # Future post-cutoff document must NOT beat the valid revision as of 2025-03-07.
    future = next(r for r in results if r.url == "https://site.invalid/hours-2025-jun")
    assert "after anchor date" in future.why
    assert results[0].trust > future.trust


async def test_historical_sources_are_not_penalized_for_being_old():
    ranker = HybridRanker(RankerConfig(reference_date=date(2026, 12, 26)))
    old_primary = Candidate(
        "https://ietf.org/rfc/rfc2616",
        "Official HTTP/1.1 Specification History",
        "Original protocol specification archive from 1999.",
        "1999-06-01",
    )
    new_blog = Candidate(
        "https://blog.example.org/http-take",
        "HTTP/1.1 Thoughts",
        "A casual blog post about HTTP/1.1.",
        "2026-12-20",
    )
    ctx = _ctx("history of the original HTTP/1.1 specification")
    ranked = score_candidates(ctx, [new_blog, old_primary], ranker.config)
    assert ranked[0].candidate.url == old_primary.url
    assert ranked[0].breakdown.freshness == 0.0
    assert ranked[0].breakdown.superseded_penalty == 0.0
    assert "historical query" in ranked[0].result.why


async def test_primary_and_authoritative_sources_beat_secondary_blogs():
    ranker = HybridRanker()
    docs = [
        Candidate(
            "https://casual-blog.example.org/tls-summary",
            "TLS Handshake Review Blog",
            "Opinion and roundup about TLS handshake basics.",
            "2025-04-01",
        ),
        Candidate(
            "https://standards.example.gov/tls-handbook",
            "Official TLS Handshake Specification Manual",
            "Authoritative TLS handshake reference guideline.",
            "2025-04-01",
        ),
    ]
    results = await ranker.rank(_ctx("TLS handshake"), docs)
    assert results[0].url == "https://standards.example.gov/tls-handbook"
    assert results[0].trust > results[1].trust
    assert "primary source signal" in results[0].why
    assert "authoritative domain" in results[0].why


async def test_duplicate_and_spam_filtering():
    ranker = HybridRanker(RankerConfig(spam_domains=frozenset({"seo-junk.invalid"})))
    docs = [
        Candidate(
            "https://seo-junk.invalid/crate-labels",
            "BUY NOW!!! CRATE LABELS CRATE LABELS CRATE LABELS",
            "Click here! You won't believe these top 10 promo code coupon code deals!",
        ),
        Candidate(
            "https://official.example.org/crates",
            "Crate Labeling Guide",
            "Blue labels designate reusable crates for return shipping.",
        ),
        Candidate(
            "https://official.example.org/crates?utm_medium=social",
            "Crate Labeling Guide",
            "Blue labels designate reusable crates for return shipping.",
        ),
        Candidate(
            "https://mirror.example.org/crates-copy",
            "Crate Labeling Guide",
            "Blue labels designate reusable crates for return shipping.",
        ),
    ]
    ranked = score_candidates(_ctx("crate labels"), docs, ranker.config)
    urls = [item.candidate.url for item in ranked]
    assert len(urls) == 3  # exact canonical URL duplicate removed
    assert urls[0] == "https://official.example.org/crates"
    assert urls[-1] == "https://seo-junk.invalid/crate-labels"
    mirror = next(item for item in ranked if "mirror.example.org" in item.candidate.url)
    assert mirror.breakdown.duplicate_penalty > 0
    spam = next(item for item in ranked if "seo-junk.invalid" in item.candidate.url)
    assert spam.breakdown.spam_penalty > 0


async def test_complementary_multi_source_retrieval_surfaces_both_hops():
    ranker = HybridRanker()
    docs = [
        Candidate(
            "https://archive.invalid/seal-index",
            "Seal Index",
            "The otter seal identifies bundle Q7.",
        ),
        Candidate(
            "https://archive.invalid/seal-copy",
            "Seal Index Notes",
            "The otter seal identifies bundle Q7.",
        ),
        Candidate(
            "https://archive.invalid/store-map",
            "Store Location Map",
            "Bundle storage drawer locations.",
        ),
    ]
    ctx = _ctx("Which bundle bears the otter seal and where is it stored?")
    results = await ranker.rank(ctx, docs)
    top_two = {r.url for r in results[:2]}
    assert "https://archive.invalid/seal-index" in top_two
    assert "https://archive.invalid/store-map" in top_two


async def test_max_results_limit_and_wire_schema_compliance():
    ranker = HybridRanker()
    docs = [
        Candidate(
            f"https://docs.example.org/page-{i}",
            f"Manual Section {i} on Widget Calibration",
            f"Detailed widget calibration reference procedure number {i}.",
            f"2025-01-{(i % 28) + 1:02d}",
        )
        for i in range(25)
    ]
    rng = random.Random(42)
    rng.shuffle(docs)
    results = await ranker.rank(_ctx("widget calibration manual"), docs)
    assert len(results) == MAX_RESULTS
    assert len({r.url for r in results}) == MAX_RESULTS
    response = FindResponse(results=results)
    assert len(response.results) == MAX_RESULTS
    for item in response.results:
        assert isinstance(item, FindResult)
        assert len(item.why) <= 300
        assert 0.0 <= item.trust <= 1.0


async def test_sole_snippetless_candidate_preserved_without_breaking_no_match():
    ranker = HybridRanker()
    sole_no_snippet = [Candidate("https://archive.invalid/imprint", "Binding guild imprint")]
    query = "Read the inscription again after a second inspection."

    kept = await ranker.rank(_ctx(query), sole_no_snippet)
    assert len(kept) == 1
    assert kept[0].url == "https://archive.invalid/imprint"
    assert kept[0].trust <= 0.25
    assert "no snippet" in kept[0].why.lower()

    # Explicitly disabling the fallback filters it out again.
    strict = HybridRanker(RankerConfig(preserve_unverified_snippetless=False))
    assert await strict.rank(_ctx(query), sole_no_snippet) == []

    # Sole candidate WITH a snippet proving it is unrelated must still return [].
    sole_with_snippet = [
        Candidate("https://archive.invalid/menu", "Cafeteria Menu", "Soup and bread served daily.")
    ]
    assert await ranker.rank(_ctx("lunar iceboat register"), sole_with_snippet) == []

    # Multiple snippet-less unrelated candidates must still return [].
    multi_no_snippet = [
        Candidate("https://archive.invalid/a", "Cafeteria Menu"),
        Candidate("https://archive.invalid/b", "Parking Passes"),
    ]
    assert await ranker.rank(_ctx("lunar iceboat register"), multi_no_snippet) == []

    # Empty corpus always returns [].
    assert await ranker.rank(_ctx("lunar iceboat register"), []) == []
