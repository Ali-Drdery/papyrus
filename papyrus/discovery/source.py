"""Dedicated adapter isolating benchmark source.search_url behind explicit configuration.

Official documentation status (verified against https://hack.produck.dev/flame/benchmark/):
The agent-search/1 contract specifies `source` only as `{ "search_url": string }` ("Optional
{ search_url: string } for benchmark test-site search"). It does NOT publish an HTTP method,
query parameter name, pagination scheme, or response schema.

Therefore, this module never guesses `?q=` or invents a protocol for an unconfigured URL.
Callers must explicitly register a `SourceConvention` for any verified endpoint or origin;
unconfigured endpoints raise `EngineFailure("unsupported")`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.core.models import Account
from papyrus.discovery.urls import (
    account_headers_for_origin,
    append_query_params,
    deduplicate_candidates,
    is_unsafe_ip_literal,
    is_valid_http_url,
    normalize_date,
    origin_of,
)


class SourceSearchAdapter(Protocol):
    async def search(
        self, search_url: str, context: SearchContext, *, account: Account | None
    ) -> Sequence[Candidate]: ...


@dataclass(frozen=True, slots=True)
class SourceConvention:
    """Explicit, caller-verified HTTP request/response convention for a search endpoint."""

    method: Literal["GET", "POST"] = "GET"
    query_param: str = "q"
    role_param: str | None = None
    freshness_param: str | None = None
    response_format: Literal["json", "html"] = "json"
    json_items_path: tuple[str, ...] = ("results",)
    url_keys: tuple[str, ...] = ("url", "link", "href")
    title_keys: tuple[str, ...] = ("title", "name")
    snippet_keys: tuple[str, ...] = ("snippet", "summary", "description", "excerpt")
    date_keys: tuple[str, ...] = ("date", "published", "published_at", "updated", "updated_at")
    extra_params: tuple[tuple[str, str], ...] = ()
    extra_headers: tuple[tuple[str, str], ...] = ()
    html_item_selector: str = "a[href]"
    max_candidates: int = 30
    send_account_cookie: bool = True


def _walk_json_path(payload: Any, path: tuple[str, ...]) -> Any:
    current = payload
    for key in path:
        if isinstance(current, Mapping) and key in current:
            current = current[key]
        else:
            return None
    return current


def _first_string(record: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def parse_json_candidates(
    payload: Any, *, base_url: str, convention: SourceConvention
) -> list[Candidate]:
    """Parse structured JSON search results using the explicit field mapping."""
    raw_items: Any
    if isinstance(payload, list):
        raw_items = payload
    elif convention.json_items_path:
        raw_items = _walk_json_path(payload, convention.json_items_path)
    else:
        raw_items = None
    if not isinstance(raw_items, list):
        raise EngineFailure("internal")

    candidates: list[Candidate] = []
    for entry in raw_items:
        if not isinstance(entry, Mapping):
            continue
        raw_url = _first_string(entry, convention.url_keys)
        if not raw_url:
            continue
        resolved = raw_url if is_valid_http_url(raw_url) else urljoin(base_url, raw_url)
        if not is_valid_http_url(resolved):
            continue
        title = _first_string(entry, convention.title_keys) or resolved
        snippet = _first_string(entry, convention.snippet_keys)
        raw_date = _first_string(entry, convention.date_keys) or None
        candidates.append(
            Candidate(url=resolved, title=title, snippet=snippet, date=normalize_date(raw_date))
        )
        if len(candidates) >= convention.max_candidates:
            break
    return deduplicate_candidates(candidates)


def parse_html_candidates(
    html: str, *, base_url: str, convention: SourceConvention
) -> list[Candidate]:
    """Parse visible links from an HTML search results page without executing scripts."""
    soup = BeautifulSoup(html, "html.parser")
    for hidden in soup.select(
        "script, style, template, nav, header, footer, aside, form, "
        '[hidden], [aria-hidden="true"], [role="navigation"], [role="banner"], '
        '[role="contentinfo"], [role="complementary"], [role="search"]'
    ):
        hidden.decompose()

    candidates: list[Candidate] = []
    for link in soup.select(convention.html_item_selector):
        href = link.get("href")
        if not isinstance(href, str):
            continue
        href = href.strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        resolved = href if is_valid_http_url(href) else urljoin(base_url, href)
        if not is_valid_http_url(resolved):
            continue
        title = link.get_text(" ", strip=True) or resolved
        snippet = ""
        extracted_date: str | None = None
        container = link.parent
        # Result cards often wrap the link in a heading and keep the snippet on a
        # sibling paragraph. Walk up a few levels, but never absorb a different
        # result's link, list item, article or table row.
        for _ in range(3):
            if container is None or container.name in {"body", "main", "html"}:
                break
            if container.name in {"li", "article", "tr", "dd"}:
                break
            parent = container.parent
            if parent is None or parent.name not in {"li", "article", "div", "section", "tr"}:
                break
            other_links = set()
            for anchor in parent.select("a[href]"):
                other = anchor.get("href")
                if not isinstance(other, str):
                    continue
                other = other.strip()
                if other.startswith(("#", "javascript:", "mailto:", "tel:")):
                    continue
                target = other if is_valid_http_url(other) else urljoin(base_url, other)
                if target != resolved:
                    other_links.add(target)
            if other_links:
                break
            container = parent
        if container is not None and container.name not in {"body", "main", "html"}:
            parent_text = container.get_text(" ", strip=True)
            if parent_text and parent_text != title:
                snippet = parent_text
                if snippet.startswith(title):
                    snippet = snippet[len(title) :].lstrip(" -:—")
                snippet = snippet[:400]
            time_tag = container.find("time")
            if time_tag is not None:
                dt = time_tag.get("datetime")
                extracted_date = normalize_date(
                    dt if isinstance(dt, str) else time_tag.get_text(strip=True)
                )
        candidates.append(
            Candidate(url=resolved, title=title, snippet=snippet, date=extracted_date)
        )
        if len(candidates) >= convention.max_candidates:
            break
    return deduplicate_candidates(candidates)


class ConfiguredSourceSearchAdapter:
    """HTTP adapter for source.search_url that refuses unconfigured conventions."""

    def __init__(
        self,
        *,
        by_url: Mapping[str, SourceConvention] | None = None,
        by_origin: Mapping[tuple[str, str, int], SourceConvention] | None = None,
        default_convention: SourceConvention | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 2 * 1024 * 1024,
        allow_private_hosts: bool = True,
    ) -> None:
        self._by_url = dict(by_url) if by_url else {}
        self._by_origin = dict(by_origin) if by_origin else {}
        self._default_convention = default_convention
        self._transport = transport
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._allow_private_hosts = allow_private_hosts

    def resolve_convention(self, search_url: str) -> SourceConvention | None:
        if search_url in self._by_url:
            return self._by_url[search_url]
        if is_valid_http_url(search_url):
            origin = origin_of(search_url)
            if origin in self._by_origin:
                return self._by_origin[origin]
        return self._default_convention

    def _build_params(
        self, context: SearchContext, convention: SourceConvention
    ) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = [
            *convention.extra_params,
            (convention.query_param, context.query),
        ]
        if convention.role_param and context.role:
            params.append((convention.role_param, context.role))
        if convention.freshness_param and context.freshness is not None:
            params.append((convention.freshness_param, str(context.freshness.max_age_days)))
        return params

    async def _execute_request(
        self,
        client: httpx.AsyncClient,
        search_url: str,
        context: SearchContext,
        convention: SourceConvention,
        account: Account | None,
    ) -> tuple[str, bytes]:
        headers = dict(convention.extra_headers)
        if convention.send_account_cookie:
            headers.update(account_headers_for_origin(account, search_url))
        params = self._build_params(context, convention)
        if convention.method == "GET":
            target = append_query_params(search_url, params)
            stream_ctx = client.stream("GET", target, headers=headers, follow_redirects=False)
        else:
            body = dict(params)
            stream_ctx = client.stream(
                "POST", search_url, headers=headers, json=body, follow_redirects=False
            )

        async with stream_ctx as response:
            if response.status_code in {401, 403}:
                raise EngineFailure("blocked")
            if response.status_code == 404:
                raise EngineFailure("not_found")
            if response.status_code >= 400 or response.is_redirect:
                raise EngineFailure("internal")
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > self._max_response_bytes:
                    raise EngineFailure("internal")
                chunks.append(chunk)
            content_type = response.headers.get("content-type", "")
            return content_type, b"".join(chunks)

    async def search(
        self, search_url: str, context: SearchContext, *, account: Account | None
    ) -> list[Candidate]:
        if not is_valid_http_url(search_url):
            raise EngineFailure("unsupported")
        if is_unsafe_ip_literal(search_url, allow_private_hosts=self._allow_private_hosts):
            raise EngineFailure("blocked")
        convention = self.resolve_convention(search_url)
        if convention is None:
            raise EngineFailure("unsupported")
        if not context.query.strip():
            return []

        try:
            if self._client is not None:
                content_type, raw = await self._execute_request(
                    self._client, search_url, context, convention, account
                )
            else:
                async with httpx.AsyncClient(
                    transport=self._transport,
                    timeout=self._timeout_seconds,
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    content_type, raw = await self._execute_request(
                        client, search_url, context, convention, account
                    )
        except EngineFailure:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise
        except Exception:
            raise EngineFailure("internal") from None

        if convention.response_format == "json" or "json" in content_type.lower():
            try:
                import json

                payload = json.loads(raw.decode("utf-8", errors="strict"))
            except (UnicodeDecodeError, ValueError):
                raise EngineFailure("internal") from None
            return parse_json_candidates(payload, base_url=search_url, convention=convention)

        text = raw.decode("utf-8", errors="replace")
        return parse_html_candidates(text, base_url=search_url, convention=convention)
