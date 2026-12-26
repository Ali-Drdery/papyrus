import pytest
from pydantic import ValidationError

from papyrus.core.models import (
    Account,
    EngineWarning,
    ErrorResponse,
    FindRequest,
    FindResponse,
    FindResult,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    OutlineSlice,
    Source,
)

COMMON = {"contract": "agent-search/1"}
URL = "https://docs.example.org/notes"
FIND = {**COMMON, "query": "notes", "role": None, "freshness": None}
RESULT = {"url": URL, "title": "Guide", "date": None, "trust": 0.5, "why": "Guide"}
SLICE = {"slice_id": "s", "kind": "section", "title": "Title", "tokens": 0}
OPEN = {"slice_id": "s", "kind": "section", "date": None, "content": "", "warnings": []}


def test_required_nullable_and_optional_fields():
    assert FindRequest.model_validate(FIND).model_dump() == FIND
    request = {
        **FIND,
        "role": "reader",
        "freshness": {"max_age_days": 1},
        "source": {"search_url": URL},
    }
    assert FindRequest.model_validate(request).model_dump() == request
    for missing in FIND:
        with pytest.raises(ValidationError):
            FindRequest.model_validate({k: v for k, v in FIND.items() if k != missing})


@pytest.mark.parametrize(
    "change",
    [
        {"contract": "agent-search/2"},
        {"query": None},
        {"role": 3},
        {"freshness": {}},
        {"freshness": {"max_age_days": 0}},
        {"freshness": {"max_age_days": True}},
        {"freshness": {"max_age_days": "1"}},
        {"freshness": {"max_age_days": 1.0}},
        {"account": None},
        {"account": {}},
        {"source": None},
        {"source": {"search_url": URL, "q": "guess"}},
        {"limit": 1},
    ],
)
def test_invalid_find(change):
    with pytest.raises(ValidationError):
        FindRequest.model_validate(FIND | change)


def test_account_is_strict_and_redacted():
    values = dict.fromkeys(("username", "password", "login_url", "cookie"), "synthetic-marker")
    account = Account.model_validate(values)
    assert "synthetic-marker" not in repr(account) + account.model_dump_json()
    for key in values:
        with pytest.raises(ValidationError):
            Account.model_validate(values | {key: 2})
        with pytest.raises(ValidationError):
            Account.model_validate({k: v for k, v in values.items() if k != key})


@pytest.mark.parametrize("extra", ["query", "token_budget", "budget", "timeoutMs", "maxBytes"])
def test_open_takes_no_query_budget_or_runner_metadata(extra):
    with pytest.raises(ValidationError):
        OpenRequest.model_validate({**COMMON, "url": URL, "slice_id": "a", extra: "x"})


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///tmp/a",
        "javascript:example",
        "/relative",
        "https:///path",
        "https://@example.org/",
        "http://exa mple.org",
        "http://example.org:99999",
        "https://example.org:bad",
        "http://[broken",
        "https://example.org\n/path",
        "https://example.org\\@elsewhere.invalid",
    ],
)
def test_url_validation(url):
    for model, fields in (
        (FindResult, RESULT | {"url": url}),
        (InspectRequest, {**COMMON, "query": "test", "url": url}),
        (OpenRequest, {**COMMON, "slice_id": "1", "url": url}),
        (Source, {"search_url": url}),
    ):
        with pytest.raises(ValidationError):
            model.model_validate(fields)


def test_preserve_exact_urls():
    for url in ("http://localhost:81", "https://Example.org", URL + "?x=%2f&x=a+b#part"):
        assert Source(search_url=url).search_url == url
        assert FindResult.model_validate(RESULT | {"url": url}).url == url


def test_result_and_outline_counts():
    for count in (0, 10):
        assert len(FindResponse(results=[RESULT] * count).results) == count
    for count in (0, 200):
        items = [SLICE | {"slice_id": str(i)} for i in range(count)]
        assert len(InspectResponse(outline=items, warnings=[]).outline) == count
    with pytest.raises(ValidationError):
        FindResponse(results=[RESULT] * 11)
    with pytest.raises(ValidationError):
        InspectResponse(outline=[SLICE] * 201, warnings=[])


@pytest.mark.parametrize("trust", [0, 0.25, 1])
def test_valid_result_boundaries(trust):
    result = RESULT | {"why": "ش" * 300, "trust": trust, "date": "2024-02-29"}
    assert FindResult.model_validate(result).model_dump() == result


@pytest.mark.parametrize("trust", [-0.1, 1.1, float("nan"), float("inf"), True, "0.7"])
def test_invalid_trust(trust):
    with pytest.raises(ValidationError):
        FindResult.model_validate(RESULT | {"trust": trust})


@pytest.mark.parametrize("date", ["2023-02-29", "20261201", "2025-6-04", "2025-06-04T00:00:00Z", 0])
def test_invalid_date(date):
    for model, data in ((FindResult, RESULT), (OpenResponse, OPEN)):
        with pytest.raises(ValidationError):
            model.model_validate(data | {"date": date})


@pytest.mark.parametrize("kind", ["section", "table", "chart"])
@pytest.mark.parametrize("slice_id", ["s", "ع" * 200])
def test_slice_boundaries(kind, slice_id):
    assert OutlineSlice.model_validate(SLICE | {"kind": kind, "slice_id": slice_id})
    assert OpenRequest.model_validate({**COMMON, "url": URL, "slice_id": slice_id})
    assert OpenResponse.model_validate(OPEN | {"kind": kind, "slice_id": slice_id})


@pytest.mark.parametrize("slice_id", ["", "x" * 201, 3])
def test_invalid_slice_id(slice_id):
    for model, data in (
        (OutlineSlice, SLICE),
        (OpenRequest, {**COMMON, "url": URL}),
        (OpenResponse, OPEN),
    ):
        with pytest.raises(ValidationError):
            model.model_validate(data | {"slice_id": slice_id})


@pytest.mark.parametrize(
    "change", [{"tokens": -1}, {"tokens": False}, {"tokens": 0.5}, {"kind": "pdf"}]
)
def test_invalid_slice(change):
    with pytest.raises(ValidationError):
        OutlineSlice.model_validate(SLICE | change)


@pytest.mark.parametrize(
    "code", ["login_required", "not_found", "outdated", "injection", "partial", "other"]
)
def test_warning_codes(code):
    assert EngineWarning(code=code, detail="é" * 300).code == code


@pytest.mark.parametrize("code", ["unsupported", "blocked", "not_found", "internal"])
def test_error_codes(code):
    assert ErrorResponse(error={"code": code, "message": "explanation"}).error.code == code


def test_reject_invalid_envelopes_codes_and_long_details():
    for model, data in (
        (EngineWarning, {"code": "other", "detail": "a" * 301}),
        (EngineWarning, {"code": "timeout", "detail": ""}),
        (FindResult, RESULT | {"why": "a" * 301}),
        (ErrorResponse, {"error": {"code": "timeout", "message": ""}}),
        (ErrorResponse, {"error": {"code": "internal", "message": ""}, "results": []}),
        (InspectResponse, {"outline": []}),
        (OpenResponse, {k: v for k, v in OPEN.items() if k != "warnings"}),
        (OpenResponse, {k: v for k, v in OPEN.items() if k != "date"}),
    ):
        with pytest.raises(ValidationError):
            model.model_validate(data)
