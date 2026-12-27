"""Optional public and local discovery providers.

None of these providers accept `Account` objects, preventing accidental credential leakage
to external public search services.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from typing import Any, Literal, Protocol
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import SecretStr

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.discovery.source import SourceConvention, parse_html_candidates, parse_json_candidates
from papyrus.discovery.urls import (
    append_query_params,
    deduplicate_candidates,
    is_unsafe_ip_literal,
    is_valid_http_url,
    normalize_date,
)

_TOKEN_RE = re.compile(r"[\w]+")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "when",
        "where",
        "which",
        "what",
        "who",
        "how",
        "why",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "can",
        "may",
        "will",
        "your",
        "our",
        "does",
        "did",
        "you",
    }
)


def _stem_token(token: str) -> str:
    """Deterministic light English stemmer for local corpus recall."""
    if len(token) < 4 or any(ch.isdigit() for ch in token):
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    for suffix in ("ations", "ation", "tion", "ments", "ment", "ness", "ities", "ity", "al"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            token = token[: -len(suffix)]
            break
    if token.endswith("ing") and len(token) > 5:
        token = token[:-3]
    elif token.endswith("ed") and len(token) > 4:
        token = token[:-2]
    elif token.endswith("ly") and len(token) > 5:
        token = token[:-2]
    elif token.endswith("es") and len(token) > 4 and token[-3] in "sxzho":
        token = token[:-2]
    elif token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    if token.endswith("e") and len(token) > 4:
        token = token[:-1]
    return token


class DiscoveryProvider(Protocol):
    """Account-free candidate provider used only when no benchmark source is specified."""

    @property
    def name(self) -> str: ...

    async def search(self, context: SearchContext) -> Sequence[Candidate]: ...


class LocalCorpusProvider:
    """Offline discovery over an explicitly supplied sequence of Candidate records."""

    def __init__(
        self,
        candidates: Sequence[Candidate],
        *,
        provider_name: str = "local-corpus",
        match_all: bool = False,
        preserve_unverified_snippetless: bool = True,
        max_candidates: int = 50,
    ) -> None:
        self._candidates = tuple(candidates)
        self._name = provider_name
        self._match_all = match_all
        self._preserve_unverified_snippetless = preserve_unverified_snippetless
        self._max_candidates = max_candidates

    @property
    def name(self) -> str:
        return self._name

    async def search(self, context: SearchContext) -> list[Candidate]:
        query = context.query.strip()
        if not query:
            return []
        deduped = deduplicate_candidates(self._candidates)
        if self._match_all:
            return deduped[: self._max_candidates]
        q_tokens = {
            _stem_token(tok)
            for tok in _TOKEN_RE.findall(query.casefold())
            if len(tok) > 1 and tok not in _STOPWORDS
        }
        if not q_tokens:
            q_tokens = {
                _stem_token(tok) for tok in _TOKEN_RE.findall(query.casefold()) if len(tok) > 1
            }
        role_tokens = (
            {
                _stem_token(tok)
                for tok in _TOKEN_RE.findall(context.role.casefold())
                if len(tok) > 1 and tok not in _STOPWORDS
            }
            if context.role
            else set()
        )
        search_terms = q_tokens | role_tokens
        if not search_terms:
            return []
        matched: list[Candidate] = []
        for item in deduped:
            haystack = f"{item.title} {item.snippet} {item.url}".casefold()
            h_tokens = {_stem_token(tok) for tok in _TOKEN_RE.findall(haystack)}
            if h_tokens & search_terms:
                matched.append(item)
                if len(matched) >= self._max_candidates:
                    break
        if (
            not matched
            and self._preserve_unverified_snippetless
            and len(deduped) == 1
            and not deduped[0].snippet.strip()
        ):
            return deduped[:1]
        return matched


class TavilyProvider:
    """Optional Tavily Search API provider (POST https://api.tavily.com/search).

    Official API reference: https://docs.tavily.com/documentation/api-reference/endpoint/search
    Reads credentials solely from the `TAVILY_API_KEY` environment variable (via `from_env`) or
    an explicit `SecretStr`. Never accepts `Account`, never follows redirects, never prints or
    logs the key, and refuses non-HTTPS endpoints by default so the Bearer token cannot leak.
    """

    DEFAULT_ENDPOINT = "https://api.tavily.com/search"

    def __init__(
        self,
        api_key: str | SecretStr,
        *,
        endpoint: str = DEFAULT_ENDPOINT,
        provider_name: str = "tavily",
        search_depth: Literal["basic", "advanced"] = "basic",
        topic: Literal["general", "news", "finance"] = "general",
        max_candidates: int = 10,
        apply_freshness_time_range: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 2 * 1024 * 1024,
        require_https: bool = True,
        allow_private_hosts: bool = False,
    ) -> None:
        raw_key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        cleaned_key = raw_key.strip()
        if not cleaned_key or "\r" in cleaned_key or "\n" in cleaned_key:
            raise ValueError("Invalid Tavily API key")
        if not is_valid_http_url(endpoint):
            raise ValueError("Invalid Tavily endpoint URL")
        if require_https and urlsplit(endpoint).scheme.lower() != "https":
            raise ValueError("Tavily endpoint must use HTTPS")
        if is_unsafe_ip_literal(endpoint, allow_private_hosts=allow_private_hosts):
            raise ValueError("Disallowed Tavily endpoint host")
        if not 1 <= max_candidates <= 20:
            raise ValueError("Tavily max_candidates must be between 1 and 20")

        self._api_key = SecretStr(cleaned_key)
        self._endpoint = endpoint
        self._name = provider_name
        self._search_depth = search_depth
        self._topic = topic
        self._max_candidates = max_candidates
        self._apply_freshness_time_range = apply_freshness_time_range
        self._transport = transport
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._convention = SourceConvention(
            method="POST",
            query_param="query",
            response_format="json",
            json_items_path=("results",),
            url_keys=("url",),
            title_keys=("title",),
            snippet_keys=("content", "snippet"),
            date_keys=("published_date", "date"),
            max_candidates=max_candidates,
            send_account_cookie=False,
        )

    @classmethod
    def from_env(cls, **kwargs: Any) -> TavilyProvider | None:
        """Construct from TAVILY_API_KEY if present and non-empty; return None otherwise."""
        key = os.environ.get("TAVILY_API_KEY", "").strip()
        if not key:
            return None
        return cls(SecretStr(key), **kwargs)

    @property
    def name(self) -> str:
        return self._name

    def __repr__(self) -> str:
        return f"TavilyProvider(endpoint={self._endpoint!r}, topic={self._topic!r}, redacted=True)"

    def _build_payload(self, context: SearchContext) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "query": context.query,
            "search_depth": self._search_depth,
            "topic": self._topic,
            "max_results": self._max_candidates,
            "include_published_date": True,
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }
        if (
            self._apply_freshness_time_range
            and context.freshness is not None
            and not re.search(r"\bas of\b", context.query, re.I)
        ):
            days = context.freshness.max_age_days
            if days <= 1:
                payload["time_range"] = "day"
            elif days <= 7:
                payload["time_range"] = "week"
            elif days <= 31:
                payload["time_range"] = "month"
            elif days <= 366:
                payload["time_range"] = "year"
        return payload

    async def _post_json(self, active: httpx.AsyncClient, payload: dict[str, Any]) -> bytes:
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        async with active.stream(
            "POST", self._endpoint, headers=headers, json=payload, follow_redirects=False
        ) as response:
            if response.status_code in {401, 403, 429}:
                raise EngineFailure("blocked")
            if response.status_code in {400, 422}:
                raise EngineFailure("unsupported")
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
            return b"".join(chunks)

    async def search(self, context: SearchContext) -> list[Candidate]:
        if not context.query.strip():
            return []
        payload = self._build_payload(context)
        try:
            if self._client is not None:
                raw = await self._post_json(self._client, payload)
            else:
                async with httpx.AsyncClient(
                    transport=self._transport,
                    timeout=self._timeout_seconds,
                    follow_redirects=False,
                    trust_env=False,
                ) as owned:
                    raw = await self._post_json(owned, payload)
        except EngineFailure:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise
        except Exception:
            raise EngineFailure("internal") from None

        try:
            data = json.loads(raw.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, ValueError):
            raise EngineFailure("internal") from None
        return parse_json_candidates(data, base_url=self._endpoint, convention=self._convention)


class SearXNGProvider:
    """Optional free public/self-hosted SearXNG JSON provider (no API key required)."""

    def __init__(
        self,
        base_url: str,
        *,
        provider_name: str = "searxng",
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 8.0,
        max_candidates: int = 20,
        max_response_bytes: int = 1024 * 1024,
        allow_private_hosts: bool = True,
    ) -> None:
        if not is_valid_http_url(base_url):
            raise ValueError("Invalid SearXNG base URL")
        if is_unsafe_ip_literal(base_url, allow_private_hosts=allow_private_hosts):
            raise ValueError("Disallowed SearXNG base URL host")
        self._base_url = base_url.rstrip("/")
        self._name = provider_name
        self._transport = transport
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._max_candidates = max_candidates
        self._max_response_bytes = max_response_bytes
        self._convention = SourceConvention(
            method="GET",
            query_param="q",
            response_format="json",
            json_items_path=("results",),
            url_keys=("url",),
            title_keys=("title",),
            snippet_keys=("content", "snippet"),
            date_keys=("publishedDate", "date"),
            extra_params=(("format", "json"),),
            max_candidates=max_candidates,
            send_account_cookie=False,
        )

    @property
    def name(self) -> str:
        return self._name

    async def search(self, context: SearchContext) -> list[Candidate]:
        if not context.query.strip():
            return []
        search_endpoint = f"{self._base_url}/search"
        target = append_query_params(search_endpoint, [("q", context.query), ("format", "json")])
        raw = await _fetch_bytes(
            target,
            transport=self._transport,
            client=self._client,
            timeout_seconds=self._timeout_seconds,
            max_response_bytes=self._max_response_bytes,
        )
        try:
            payload = json.loads(raw.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, ValueError):
            raise EngineFailure("internal") from None
        return parse_json_candidates(payload, base_url=self._base_url, convention=self._convention)


def _unwrap_ddg_url(href: str) -> str | None:
    """Decode DuckDuckGo //duckduckgo.com/l/?uddg=... redirect links without making I/O."""
    cleaned = href.strip()
    if not cleaned:
        return None
    if cleaned.startswith("//"):
        cleaned = f"https:{cleaned}"
    parts = urlsplit(cleaned)
    if parts.hostname and parts.hostname.lower().endswith("duckduckgo.com") and parts.path == "/l/":
        uddg = parse_qs(parts.query).get("uddg")
        if uddg and is_valid_http_url(uddg[0]):
            return uddg[0]
        return None
    return cleaned if is_valid_http_url(cleaned) else None


def _is_ddg_challenge(html: str) -> bool:
    low = html.lower()
    return "anomaly-modal" in low or "challenge-form" in low or "cc=botnet" in low


class DuckDuckGoHTMLProvider:
    """Optional free public DuckDuckGo HTML search provider (no API key required).

    Never attempts to bypass bot checks or CAPTCHAs; HTTP 202/403/429 or challenge pages raise
    `EngineFailure("blocked")` so callers can fall back cleanly or report unavailability.
    """

    def __init__(
        self,
        endpoint: str = "https://html.duckduckgo.com/html/",
        *,
        provider_name: str = "duckduckgo-html",
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 8.0,
        max_candidates: int = 20,
        max_response_bytes: int = 1024 * 1024,
        allow_private_hosts: bool = False,
    ) -> None:
        if not is_valid_http_url(endpoint):
            raise ValueError("Invalid DuckDuckGo HTML endpoint")
        if is_unsafe_ip_literal(endpoint, allow_private_hosts=allow_private_hosts):
            raise ValueError("Disallowed DuckDuckGo HTML endpoint host")
        self._endpoint = endpoint
        self._name = provider_name
        self._transport = transport
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._max_candidates = max_candidates
        self._max_response_bytes = max_response_bytes

    @property
    def name(self) -> str:
        return self._name

    async def search(self, context: SearchContext) -> list[Candidate]:
        if not context.query.strip():
            return []
        target = append_query_params(self._endpoint, [("q", context.query)])
        raw = await _fetch_bytes(
            target,
            transport=self._transport,
            client=self._client,
            timeout_seconds=self._timeout_seconds,
            max_response_bytes=self._max_response_bytes,
            block_statuses=frozenset({202, 401, 403, 429}),
        )
        html = raw.decode("utf-8", errors="replace")
        if _is_ddg_challenge(html):
            raise EngineFailure("blocked")
        soup = BeautifulSoup(html, "html.parser")
        candidates: list[Candidate] = []
        for block in soup.select(".result"):
            link = block.select_one("a.result__a")
            if link is None:
                continue
            href = link.get("href")
            if not isinstance(href, str):
                continue
            resolved = _unwrap_ddg_url(href)
            if resolved is None:
                continue
            title = link.get_text(" ", strip=True) or resolved
            snippet_el = block.select_one(".result__snippet")
            snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
            date_el = block.select_one("time")
            raw_date = date_el.get("datetime") if date_el else None
            candidates.append(
                Candidate(
                    url=resolved,
                    title=title,
                    snippet=snippet,
                    date=normalize_date(raw_date if isinstance(raw_date, str) else None),
                )
            )
            if len(candidates) >= self._max_candidates:
                break
        return deduplicate_candidates(candidates)


class ConfiguredPublicSearchProvider:
    """Generic configurable HTTP provider for any free/public search endpoint."""

    def __init__(
        self,
        endpoint: str,
        convention: SourceConvention,
        *,
        provider_name: str = "configured-public",
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 8.0,
        max_response_bytes: int = 1024 * 1024,
        allow_private_hosts: bool = False,
    ) -> None:
        if not is_valid_http_url(endpoint):
            raise ValueError("Invalid public search endpoint")
        if is_unsafe_ip_literal(endpoint, allow_private_hosts=allow_private_hosts):
            raise ValueError("Disallowed public search endpoint host")
        self._endpoint = endpoint
        self._convention = convention
        self._name = provider_name
        self._transport = transport
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    @property
    def name(self) -> str:
        return self._name

    async def search(self, context: SearchContext) -> list[Candidate]:
        if not context.query.strip():
            return []
        params = [*self._convention.extra_params, (self._convention.query_param, context.query)]
        if self._convention.role_param and context.role:
            params.append((self._convention.role_param, context.role))
        target = append_query_params(self._endpoint, params)
        raw = await _fetch_bytes(
            target,
            headers=dict(self._convention.extra_headers),
            transport=self._transport,
            client=self._client,
            timeout_seconds=self._timeout_seconds,
            max_response_bytes=self._max_response_bytes,
        )
        if self._convention.response_format == "json":
            try:
                payload = json.loads(raw.decode("utf-8", errors="strict"))
            except (UnicodeDecodeError, ValueError):
                raise EngineFailure("internal") from None
            return parse_json_candidates(
                payload, base_url=self._endpoint, convention=self._convention
            )
        return parse_html_candidates(
            raw.decode("utf-8", errors="replace"),
            base_url=self._endpoint,
            convention=self._convention,
        )


async def _fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None,
    client: httpx.AsyncClient | None,
    timeout_seconds: float,
    max_response_bytes: int,
    block_statuses: frozenset[int] = frozenset({401, 403, 429}),
) -> bytes:
    async def _stream(active: httpx.AsyncClient) -> bytes:
        async with active.stream("GET", url, headers=headers, follow_redirects=False) as response:
            if response.status_code in block_statuses:
                raise EngineFailure("blocked")
            if response.status_code >= 400 or response.is_redirect:
                raise EngineFailure("internal")
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_response_bytes:
                    raise EngineFailure("internal")
                chunks.append(chunk)
            return b"".join(chunks)

    if client is not None:
        return await _stream(client)
    async with httpx.AsyncClient(
        transport=transport,
        timeout=timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    ) as owned:
        return await _stream(owned)
