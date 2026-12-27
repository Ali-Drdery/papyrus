"""Opt-in HTML search on an explicitly supplied site. No benchmark API assumptions."""

import asyncio
import re
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.core.models import Account
from papyrus.discovery.source import SourceConvention, parse_html_candidates
from papyrus.discovery.urls import is_valid_http_url, same_origin
from papyrus.fetching.content import decode
from papyrus.fetching.http import HttpFetcher

_SEARCH_WORDS = re.compile(r"search|query|keyword|lookup|find|term", re.I)
_SEARCH_NAMES = frozenset(
    {"q", "query", "search", "search_query", "keyword", "keywords", "term", "terms", "s", "k"}
)
_TEXT_TYPES = frozenset({"", "text", "search"})
_IGNORED_TYPES = frozenset({"hidden", "submit", "button", "reset", "image"})


def _search_hint(form: BeautifulSoup, field, action: str) -> bool:
    """Only accept a form that advertises itself as a search box."""
    if str(field.get("type", "")).casefold() == "search":
        return True
    if str(form.get("role", "")).casefold() == "search":
        return True
    if str(field.get("name", "")).casefold() in _SEARCH_NAMES:
        return True
    labels = " ".join(
        [
            str(form.get("id", "")),
            *(str(v) for v in form.get_attribute_list("class")),
            str(form.get("action", "")),
            str(field.get("id", "")),
            *(str(v) for v in field.get_attribute_list("class")),
            str(field.get("placeholder", "")),
            str(field.get("aria-label", "")),
            str(field.get("title", "")),
            action,
        ]
    )
    return bool(_SEARCH_WORDS.search(labels))


def _candidate_target(soup: BeautifulSoup, url: str, query: str):
    """Return one unambiguous advertised GET search target, or None."""
    found: list[tuple[int, str]] = []
    for form in soup.find_all("form"):
        if form.find_parent("form") is not None:
            continue
        if str(form.get("method", "get")).casefold() != "get":
            continue
        if form.select_one(
            "[formaction], [formmethod], [form], textarea, "
            'input[type="password" i], input[type="file" i], input[type="checkbox" i], '
            'input[type="radio" i]'
        ):
            continue
        fields = []
        params: list[tuple[str, str]] = []
        unsupported = False
        for widget in form.select("input[name], select[name], button[name]"):
            if widget.name == "button" or widget.get("disabled") is not None:
                continue
            name = str(widget.get("name", ""))
            if not name:
                continue
            if widget.name == "select":
                if widget.get("multiple") is not None:
                    unsupported = True
                    break
                options = [
                    option
                    for option in widget.find_all("option")
                    if not option.has_attr("disabled")
                ]
                if not options:
                    continue
                selected = [option for option in options if option.has_attr("selected")]
                option = selected[0] if selected else options[0]
                value = option.get("value")
                params.append((name, str(value if value is not None else option.get_text())))
                continue
            kind = str(widget.get("type", "")).casefold()
            if kind in _IGNORED_TYPES:
                if kind == "hidden":
                    params.append((name, str(widget.get("value", ""))))
                continue
            if kind not in _TEXT_TYPES:
                unsupported = True
                break
            fields.append(widget)
            params.append((name, query))
        if unsupported or len(fields) != 1:
            continue
        field = fields[0]
        if not field.get("name"):
            continue
        try:
            action = urljoin(url, str(form.get("action", "")))
        except ValueError:
            continue
        if not _search_hint(form, field, action):
            continue
        if not same_origin(url, action):
            raise EngineFailure("blocked")
        # HTML GET would replace an existing query. Do not rewrite opaque parameters.
        if urlsplit(action).query or urlsplit(action).fragment:
            continue
        score = (
            (4 if str(field.get("type", "")).casefold() == "search" else 0)
            + (3 if str(form.get("role", "")).casefold() == "search" else 0)
            + (2 if str(field.get("name", "")).casefold() in _SEARCH_NAMES else 0)
        )
        found.append((score, action + "?" + urlencode(params)))
    if len(found) != 1:
        return None
    return found[0][1]


def _search_target(html: str, url: str, query: str) -> str:
    """Support a single unambiguous verbose search form on the same origin."""
    soup = BeautifulSoup(html, "html.parser")
    if soup.find("base", href=True):
        raise EngineFailure("unsupported")
    for tag in soup.select("template, script, [hidden], [disabled]"):
        tag.decompose()
    target = _candidate_target(soup, url, query)
    if target is None:
        raise EngineFailure("unsupported")
    return target


class AdvertisedSearch:
    """Use the fetcher's pinned transport, without redirecting or executing page scripts."""

    def __init__(self, fetcher: HttpFetcher) -> None:
        self._fetcher = fetcher

    async def _html(self, url: str, account: Account | None) -> str:
        response = await self._fetcher.download(url, account, follow_redirects=False)
        if response.status in {401, 403, 429, 451}:
            raise EngineFailure("blocked")
        if response.status in {404, 410}:
            raise EngineFailure("not_found")
        media = response.content_type.partition(";")[0].strip().lower()
        if response.status != 200 or media not in {"text/html", "application/xhtml+xml"}:
            raise EngineFailure("unsupported")
        message = httpx.Response(200, headers={"content-type": response.content_type})
        return decode(response.content, message.charset_encoding)[0]

    async def search(
        self, search_url: str, context: SearchContext, *, account: Account | None
    ) -> list[Candidate]:
        if not is_valid_http_url(search_url) or urlsplit(search_url).scheme != "https":
            raise EngineFailure("blocked")
        if account and not same_origin(account.login_url.get_secret_value(), search_url):
            raise EngineFailure("blocked")
        landing = await self._html(search_url, account)
        target = await asyncio.to_thread(_search_target, landing, search_url, context.query)
        document = await self._html(target, account)
        hits = await asyncio.to_thread(
            parse_html_candidates,
            document,
            base_url=target,
            convention=SourceConvention(
                response_format="html",
                html_item_selector="a[href]",
                max_candidates=60,
            ),
        )
        return [
            item
            for item in hits
            if same_origin(search_url, item.url) and item.url not in {search_url, target}
        ]
