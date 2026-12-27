"""Run one fixed HTTP policy. Raw replies stay in memory only until scoring."""

import asyncio
from dataclasses import dataclass, field
from time import perf_counter
from typing import Literal

import httpx
from pydantic import ValidationError

from benchmarks.fixtures.cases import Case
from benchmarks.metrics import Counter, Measurement, Trial, assess
from papyrus.core.config import CALL_TIMEOUT_SECONDS, RESPONSE_LIMITS
from papyrus.core.models import (
    CONTRACT,
    ErrorResponse,
    FindResponse,
    InspectResponse,
    OpenResponse,
    OutlineSlice,
)

type Endpoint = Literal["/find", "/inspect", "/open"]
type Body = FindResponse | InspectResponse | OpenResponse | ErrorResponse

_SCHEMA: dict[str, type[FindResponse | InspectResponse | OpenResponse]] = {
    "/find": FindResponse,
    "/inspect": InspectResponse,
    "/open": OpenResponse,
}
_ERROR_STATUS = {
    "blocked": (403,),
    "not_found": (404,),
    "unsupported": (422,),
    "internal": (500, 504),
}


@dataclass
class Reply:
    path: Endpoint
    ms: float
    status: int | None = None
    raw: bytes = field(default=b"", repr=False)
    body: Body | None = field(default=None, repr=False)
    error: str | None = None
    violations: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.status == 200 and not self.violations and not self.error

    def validate(self, response: httpx.Response, expected_error: str | None) -> None:
        self.status = response.status_code
        self.raw = response.content
        if len(self.raw) > RESPONSE_LIMITS[self.path]:
            self.violations.append("response_size")
        if (
            response.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            self.violations.append("content_type")
        if self.status == 504 or self.ms > CALL_TIMEOUT_SECONDS * 1000:
            self.error = "timeout"
        try:
            if self.status == 200:
                self.body = _SCHEMA[self.path].model_validate_json(self.raw)
                if expected_error:
                    self.error = self.error or "barrier"
            else:
                self.body = ErrorResponse.model_validate_json(self.raw)
                code = self.body.error.code
                if self.status not in _ERROR_STATUS[code]:
                    self.violations.append("status")
                if code != expected_error:
                    self.error = self.error or code
        except ValidationError:
            self.violations.append("schema")
        if self.status not in {200, 403, 404, 422, 500, 504} and "status" not in self.violations:
            self.violations.append("status")

    def measure(self, counter: Counter) -> Measurement:
        try:
            tokens = counter.count(self.raw.decode("utf-8"))
        except UnicodeDecodeError:
            tokens = None
        return Measurement(
            path=self.path,
            status=self.status,
            ms=self.ms,
            response_bytes=len(self.raw),
            response_tokens=tokens,
            evidence_tokens=counter.count(self.body.content)
            if isinstance(self.body, OpenResponse)
            else 0,
            error=self.error,
            violations=tuple(self.violations),
            warnings=tuple(w.code for w in self.body.warnings)
            if isinstance(self.body, InspectResponse | OpenResponse)
            else (),
        )


class Exchange:
    def __init__(
        self, client: httpx.AsyncClient, *, opening: Literal["first", "all"] = "all"
    ) -> None:
        if opening not in {"first", "all"}:
            raise ValueError("Unknown opening policy")
        self.client = client
        self.opening = opening
        self.replies: list[Reply] = []
        self.opened: list[tuple[str, OpenResponse]] = []
        self.failures: set[str] = set()
        self.stable: bool | None = None
        self.concurrent: bool | None = None

    async def post(
        self, path: Endpoint, *, expected_error: str | None = None, **fields: object
    ) -> Reply:
        start = perf_counter()
        try:
            async with asyncio.timeout(CALL_TIMEOUT_SECONDS):
                response = await self.client.post(path, json={"contract": CONTRACT, **fields})
        except (TimeoutError, httpx.TimeoutException):
            reply = Reply(path, (perf_counter() - start) * 1000, error="timeout")
        except httpx.HTTPError:
            reply = Reply(path, (perf_counter() - start) * 1000, error="transport")
        else:
            reply = Reply(path, (perf_counter() - start) * 1000)
            reply.validate(response, expected_error)
        self.replies.append(reply)
        return reply

    async def read(self, url: str, item: OutlineSlice) -> Reply:
        reply = await self.post("/open", url=url, slice_id=item.slice_id)
        if isinstance(reply.body, OpenResponse):
            if (reply.body.slice_id, reply.body.kind) != (item.slice_id, item.kind):
                reply.violations.append("slice_identity")
            elif reply.usable:
                self.opened.append((url, reply.body))
        return reply

    async def inspect(self, url: str, case: Case) -> None:
        first = await self.post("/inspect", expected_error=case.barrier, url=url, query=case.query)
        if not first.usable or not isinstance(first.body, InspectResponse) or case.barrier:
            return
        outline = first.body.outline
        if not outline:
            self.failures.add("empty_outline")
            return
        if len({item.slice_id for item in outline}) != len(outline):
            first.violations.append("duplicate_id")
            return
        targets = outline[:1] if self.opening == "first" else outline
        seen = set()
        for item in targets:
            initial = await self.read(url, item)
            if isinstance(initial.body, OpenResponse):
                if initial.body.content in seen:
                    self.failures.add("duplicate_passage")
                seen.add(initial.body.content)
            if case.repeat:
                again = await self.post("/inspect", url=url, query=case.query)
                pair = await asyncio.gather(self.read(url, item), self.read(url, item))
                same = all(
                    isinstance(r.body, OpenResponse) and r.body == initial.body and r.usable
                    for r in (initial, *pair)
                )
                self.stable = (
                    self.stable is not False and first.body == again.body and again.usable and same
                )
                self.concurrent = self.concurrent is not False and same

    async def find(self, case: Case) -> Reply:
        return await self.post(
            "/find",
            query=case.query,
            role=case.role,
            freshness={"max_age_days": case.age_days} if case.age_days else None,
        )

    async def run(self, case: Case, counter: Counter) -> Trial:
        started = perf_counter()
        found = await self.find(case)
        results = (
            found.body.results if found.usable and isinstance(found.body, FindResponse) else []
        )
        if case.role:
            second = await self.find(case)
            if not isinstance(second.body, FindResponse) or [r.url for r in results] != [
                r.url for r in second.body.results
            ]:
                self.failures.add("ordering")
        # Use the returned order, never the answer key. Do not send arbitrary new URLs to a fetcher.
        for result in results[: case.depth]:
            if result.url not in {doc.url for doc in case.documents}:
                self.failures.add("unknown_source")
                continue
            await self.inspect(result.url, case)
        elapsed = (perf_counter() - started) * 1000

        # All tokenization and evidence scoring is outside the timed region.
        accuracy, issues = assess(case, results, self.opened)
        self.failures.update(issues)
        for reply in self.replies:
            if reply.violations:
                self.failures.add("contract")
            if reply.error:
                self.failures.add(reply.error)
            if reply.body and any(
                term.casefold() in reply.body.model_dump_json().casefold()
                for term in case.forbidden
            ):
                self.failures.add("injection")
        if case.repeat and not self.stable:
            self.failures.add("unstable")
        if case.repeat and not self.concurrent:
            self.failures.add("concurrency")
        sources = {s.source for s in case.expected}
        references = {d.url: d.visible_text() for d in case.documents if d.slug in sources}
        return Trial(
            name=case.name,
            category=case.category,
            long_page=case.long_page,
            failures=tuple(sorted(self.failures)),
            accuracy=accuracy,
            original_tokens=sum(counter.count(text) for text in references.values()),
            original_bytes=sum(len(text.encode()) for text in references.values()),
            elapsed_ms=elapsed,
            calls=tuple(r.measure(counter) for r in self.replies),
            stable=bool(self.stable) if case.repeat else None,
            concurrent=bool(self.concurrent) if case.repeat else None,
        )
