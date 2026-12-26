"""The agent-search/1 JSON boundary. Keep internal metadata out of these models."""

from datetime import date
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import MISSING, AfterValidator, BaseModel, ConfigDict, Field, SecretStr

CONTRACT = "agent-search/1"
MAX_RESULTS = 10
MAX_SLICES = 200


def _http_url(value: str) -> str:
    """Validate syntax without rewriting the runner's opaque URLs or doing I/O."""
    if "\\" in value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid URL characters")
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.port == 0  # Accessing port also checks its syntax and range.
        or parts.netloc.endswith(":")
    ):
        raise ValueError("Expected an absolute HTTP(S) URL without user information")
    return value


def _calendar_date(value: str) -> str:
    date.fromisoformat(value)
    return value


HttpURL = Annotated[str, AfterValidator(_http_url), Field(json_schema_extra={"format": "uri"})]
CalendarDate = Annotated[
    str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_calendar_date)
]
SliceID = Annotated[str, Field(min_length=1, max_length=200)]
SliceKind = Literal["section", "table", "chart"]
WarningCode = Literal["login_required", "not_found", "outdated", "injection", "partial", "other"]
ErrorCode = Literal["unsupported", "blocked", "not_found", "internal"]


class WireModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )


class Account(WireModel):
    username: SecretStr
    password: SecretStr
    login_url: SecretStr
    cookie: SecretStr


class Source(WireModel):
    search_url: HttpURL


class Freshness(WireModel):
    max_age_days: int = Field(gt=0)


class EngineRequest(WireModel):
    contract: Literal["agent-search/1"]
    # Optional objects may be omitted. Only explicitly nullable fields accept JSON null.
    account: Account | MISSING = Field(default=MISSING, repr=False)


class FindRequest(EngineRequest):
    query: str
    role: str | None
    freshness: Freshness | None
    source: Source | MISSING = MISSING


class InspectRequest(EngineRequest):
    url: HttpURL
    query: str


class OpenRequest(EngineRequest):
    url: HttpURL
    slice_id: SliceID


class FindResult(WireModel):
    url: HttpURL
    title: str
    date: CalendarDate | None
    trust: float = Field(ge=0, le=1, allow_inf_nan=False)
    why: str = Field(max_length=300)


class FindResponse(WireModel):
    results: list[FindResult] = Field(max_length=MAX_RESULTS)


class EngineWarning(WireModel):
    code: WarningCode
    detail: str = Field(max_length=300)


class OutlineSlice(WireModel):
    slice_id: SliceID
    kind: SliceKind
    title: str
    tokens: int = Field(ge=0)


class InspectResponse(WireModel):
    outline: list[OutlineSlice] = Field(max_length=MAX_SLICES)
    warnings: list[EngineWarning]


class OpenResponse(WireModel):
    slice_id: SliceID
    kind: SliceKind
    content: str
    date: CalendarDate | None
    warnings: list[EngineWarning]


class ErrorDetail(WireModel):
    code: ErrorCode
    message: str


class ErrorResponse(WireModel):
    error: ErrorDetail
