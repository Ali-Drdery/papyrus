"""URL validation, deduplication keys, date parsing, and origin-scoped cookie helpers."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from datetime import date
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from papyrus.core.interfaces import Candidate
from papyrus.core.models import Account

_TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "source",
        "igshid",
    }
)
_ISO_DATE_PREFIX = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})(?:$|[T\s])")


def is_valid_http_url(value: str) -> bool:
    """Return True if value is a safe absolute HTTP(S) URL matching contract syntax rules."""
    if (
        not value
        or "\\" in value
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in {"http", "https"}
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and port != 0
        and not parts.netloc.endswith(":")
    )


def origin_of(url: str) -> tuple[str, str, int]:
    """Return canonical (scheme, lower_hostname, effective_port) for an HTTP(S) URL."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    default_port = 443 if scheme == "https" else 80
    port = parts.port if parts.port is not None else default_port
    return (scheme, host, port)


def same_origin(left: str, right: str) -> bool:
    """Return True when two valid HTTP(S) URLs share exact scheme, host, and effective port."""
    if not (is_valid_http_url(left) and is_valid_http_url(right)):
        return False
    return origin_of(left) == origin_of(right)


def deduplication_key(url: str) -> str:
    """Build a canonical comparison key without mutating the original URL returned to callers."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    default_port = 443 if scheme == "https" else 80
    port = parts.port
    netloc = host if port is None or port == default_port else f"{host}:{port}"

    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    filtered_params.sort()
    query = urlencode(filtered_params, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_date(raw: str | None) -> str | None:
    """Parse an explicit ISO (YYYY-MM-DD) or RFC 2822 date; return None if absent or invalid."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    match = _ISO_DATE_PREFIX.match(text)
    if match:
        candidate = match.group(1)
        try:
            date.fromisoformat(candidate)
        except ValueError:
            return None
        return candidate
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    return parsed.date().isoformat()


def _candidate_richness(candidate: Candidate) -> tuple[int, int, int]:
    """Higher tuple wins when merging duplicate URLs."""
    return (
        1 if candidate.snippet.strip() else 0,
        1 if normalize_date(candidate.date) else 0,
        len(candidate.title.strip()),
    )


def deduplicate_candidates(candidates: Iterable[Candidate]) -> list[Candidate]:
    """Deduplicate by canonical URL key while preserving original URL strings and richest data."""
    chosen: dict[str, Candidate] = {}
    order: list[str] = []
    for item in candidates:
        if not is_valid_http_url(item.url):
            continue
        cleaned_date = normalize_date(item.date)
        normalized = (
            item
            if cleaned_date == item.date
            else Candidate(
                url=item.url,
                title=item.title,
                snippet=item.snippet,
                date=cleaned_date,
            )
        )
        key = deduplication_key(normalized.url)
        if key not in chosen:
            chosen[key] = normalized
            order.append(key)
            continue
        existing = chosen[key]
        if _candidate_richness(normalized) > _candidate_richness(existing):
            chosen[key] = normalized
    return [chosen[key] for key in order]


def is_unsafe_ip_literal(value: str, *, allow_private_hosts: bool = False) -> bool:
    """Return True if URL host is an IP literal targeting metadata or disallowed non-public space.

    Note: this checks IP literals only (no DNS I/O). Live deployments must also validate
    DNS-resolved destination addresses before opening sockets (see docs/discovery-ranking.md).
    """
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return True
    if not host:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    if addr.is_reserved:
        return True
    if not allow_private_hosts and (addr.is_private or addr.is_loopback):
        return True
    return False


def account_headers_for_origin(account: Account | None, target_url: str) -> dict[str, str]:
    """Return Cookie header only when target_url matches the account's login_url origin."""
    if account is None:
        return {}
    login_url = account.login_url.get_secret_value().strip()
    cookie = account.cookie.get_secret_value().strip()
    if not cookie or "\r" in cookie or "\n" in cookie or not same_origin(login_url, target_url):
        return {}
    return {"Cookie": cookie}


def append_query_params(url: str, extra: Iterable[tuple[str, str]]) -> str:
    """Append query parameters while preserving existing params, order, and repeated keys."""
    parts = urlsplit(url)
    existing = parse_qsl(parts.query, keep_blank_values=True)
    combined = [*existing, *extra]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(combined, doseq=True), parts.fragment)
    )
