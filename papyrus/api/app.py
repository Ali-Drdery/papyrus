"""Loopback API. The wire format and transport safeguards live at this boundary."""

import asyncio
import hmac
import json
import secrets
from collections.abc import Awaitable

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import MISSING
from starlette.exceptions import HTTPException

from papyrus.core.config import RESPONSE_LIMITS, Settings
from papyrus.core.interfaces import EngineFailure, SearchContext, Services
from papyrus.core.models import (
    Account,
    EngineRequest,
    ErrorCode,
    ErrorDetail,
    ErrorResponse,
    FindRequest,
    FindResponse,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
)

_SCOPE_KEY = secrets.token_bytes(32)
_ERRORS: dict[ErrorCode, tuple[int, str]] = {
    "unsupported": (422, "Unsupported request or source."),
    "blocked": (403, "Source access is blocked."),
    "not_found": (404, "The requested page or slice is unavailable."),
    "internal": (500, "The engine could not complete the request."),
}


def _account(request: EngineRequest) -> Account | None:
    return None if request.account is MISSING else request.account


def _scope(account: Account | None) -> bytes:
    """Never store a raw account or mix authenticated and anonymous entries."""
    if account is None:
        return b""
    fields = (account.username, account.password, account.login_url, account.cookie)
    encoded = json.dumps([field.get_secret_value() for field in fields]).encode()
    return hmac.digest(_SCOPE_KEY, encoded, "sha256")


def _error(code: ErrorCode, *, timeout: bool = False) -> Response:
    status, message = _ERRORS[code]
    if timeout:
        status, message = 504, "The engine deadline expired."
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return Response(body.model_dump_json(), status_code=status, media_type="application/json")


def _encode(path: str, body: FindResponse | InspectResponse | OpenResponse) -> Response:
    payload = body.model_dump_json().encode("utf-8")
    if len(payload) > RESPONSE_LIMITS[path]:
        raise EngineFailure("internal")
    return Response(payload, media_type="application/json")


async def _run(operation: Awaitable[Response], seconds: float) -> Response:
    try:
        async with asyncio.timeout(seconds):
            return await operation
    except EngineFailure as exc:
        return _error(exc.code)
    except (TimeoutError, httpx.TimeoutException):
        return _error("internal", timeout=True)
    except Exception:
        # Adapter exceptions can include credentials, private URLs or entire page bodies.
        return _error("internal")


def create_app(services: Services, settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()
    app = FastAPI(
        title="Papyrus",
        redirect_slashes=False,
        responses={status: {"model": ErrorResponse} for status in (403, 404, 422, 500, 504)},
    )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> Response:
        return _error("unsupported")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        return _error("not_found" if exc.status_code == 404 else "unsupported")

    async def find_sources(request: FindRequest) -> Response:
        context = SearchContext(request.query, request.role, request.freshness)
        source = None if request.source is MISSING else request.source
        candidates = await services.discovery.discover(
            context, source=source, account=_account(request)
        )
        results = await services.ranker.rank(context, candidates)
        return _encode("/find", FindResponse(results=list(results)))

    async def select_slices(request: InspectRequest) -> Response:
        account = _account(request)
        page = await services.fetcher.fetch(request.url, account=account)
        if page.url != request.url:
            raise EngineFailure("internal")
        selection = await services.extractor.extract(
            page, query=request.query, token_budget=config.evidence_tokens
        )
        outline = [item.outline for item in selection.slices]
        if len({item.slice_id for item in outline}) != len(outline):
            raise EngineFailure("internal")
        response = _encode(
            "/inspect",
            InspectResponse(outline=outline, warnings=[*page.warnings, *selection.warnings]),
        )
        saved = []
        for item in selection.slices:
            opened = OpenResponse(
                slice_id=item.outline.slice_id,
                kind=item.outline.kind,
                content=item.content,
                date=item.date,
                warnings=[*page.warnings, *item.warnings],
            )
            _encode("/open", opened)  # Do not advertise a slice that cannot be served.
            saved.append(opened)
        await services.store.save(request.url, _scope(account), saved)
        return response

    async def read_slice(request: OpenRequest) -> Response:
        item = await services.store.get(request.url, _scope(_account(request)), request.slice_id)
        if item is None:
            raise EngineFailure("not_found")
        if item.slice_id != request.slice_id:
            raise EngineFailure("internal")
        return _encode("/open", OpenResponse.model_validate(item))

    @app.post("/find", response_model=FindResponse)
    async def find(request: FindRequest) -> Response:
        url = None if request.source is MISSING else request.source.search_url
        return await _run(find_sources(request), config.timeout_for(url))

    @app.post("/inspect", response_model=InspectResponse)
    async def inspect(request: InspectRequest) -> Response:
        return await _run(select_slices(request), config.timeout_for(request.url))

    @app.post("/open", response_model=OpenResponse)
    async def open_slice(request: OpenRequest) -> Response:
        return await _run(read_slice(request), config.timeout_for(request.url))

    return app
