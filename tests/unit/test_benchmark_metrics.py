"""Local metric definitions, including the no-network path on a clean installation."""

import pytest
from bs4 import BeautifulSoup

from benchmarks.fixtures.cases import CASES
from benchmarks.metrics import latency, per_thousand, reduction, tokenizer


def test_reduction_is_signed_and_zero_is_undefined():
    assert reduction(100, 30) == 70
    assert reduction(20, 40) == -100
    assert reduction(20, 0) == 100
    assert reduction(0, 40) is None
    assert reduction(0, 0) is None
    assert per_thousand(3, 500) == 6
    assert per_thousand(0, 0) is None


@pytest.mark.parametrize("bad", [-1, 1.2, True, "7", None, float("nan"), float("inf")])
def test_invalid_counts_rejected(bad):
    for metric in (reduction, per_thousand):
        with pytest.raises(ValueError):
            metric(1, bad)
        with pytest.raises(ValueError):
            metric(bad, 1)


def test_latency_uses_actual_sample_size_and_nearest_rank():
    assert latency([]) == {"n": 0, "median_ms": None, "p95_ms": None}
    assert latency([3.0] * 19)["p95_ms"] is None
    assert latency(list(range(20, 0, -1))) == {"n": 20, "median_ms": 10.5, "p95_ms": 19}
    assert latency(list(range(1, 22)))["p95_ms"] == 20


def test_empty_or_corrupt_cache_never_triggers_download(tmp_path, monkeypatch):
    def forbidden(*args):
        pytest.fail("Cold cache attempted to load a remote encoding")

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr("tiktoken.get_encoding", forbidden)
    assert "estimate" in tokenizer().name
    (tmp_path / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="cache"):
        tokenizer("cl100k_base")
    assert tokenizer().count("A title.") == 3
    with pytest.raises(ValueError):
        tokenizer("unknown")


def test_original_labels_and_fixture_token_hints():
    counter = tokenizer()
    assert len({case.name for case in CASES}) == len(CASES)
    assert {case.category for case in CASES} >= {
        "ranking",
        "freshness",
        "extraction",
        "injection",
        "multi-hop",
        "javascript",
    }
    for case in CASES:
        documents = {d.slug: d for d in case.documents}
        for support in case.expected:
            doc = documents[support.source]
            assert doc.date == support.date
            assert support.quote in doc.visible_text()
            assert all(fact in support.quote for fact in support.facts)
        for doc in case.documents:
            assert doc.url.startswith("https://reedbank.invalid/")
            for section in BeautifulSoup(doc.body, "html.parser").select("section[data-tokens]"):
                hint = int(str(section["data-tokens"]))
                assert hint > 0
                if counter.name == "cl100k_base":
                    paragraph = section.find("p")
                    assert paragraph is not None
                    assert hint == counter.count(paragraph.get_text())
