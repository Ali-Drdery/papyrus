"""Opt-in HTML search on an explicitly supplied site. No benchmark API assumptions."""

import asyncio
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from papyrus.core.interfaces import Candidate, EngineFailure, SearchContext
from papyrus.core.models import Account
from papyrus.discovery.source import SourceConvention, parse_html_candidates
from papyrus.discovery.urls import is_valid_http_url, same_origin
from papyrus.fetching.content import decode
from papyrus.fetching.http import HttpFetcher


def _search_target(html: str, url: str, query: str) -> str:
    """Support a single named search box using a GET form on the same origin."""
    soup = BeautifulSoup(html, "html.parser")
    if soup.find("base", href=True):
        raise EngineFailure("unsupported")
    for tag in soup.select("template, script, [hidden], [disabled]"):
        tag.decompose()
    fields = soup.select(
        'form input[type="search" i][name], form[role="search"] input[type="text" i][name], '
        'form[role="search"] input:not([type])[name]'
    )
    if len(fields) != 1:
        raise EngineFailure("unsupported")
    field = fields[0]
    form = field.find_parent("form")
    if (
        form is None
        or str(form.get("method", "get")).casefold() != "get"
        or form.select_one("[formaction], [formmethod], [form], select, textarea")
        or len(form.select("input[name]")) != 1
        or not field["name"]
    ):
        raise EngineFailure("unsupported")
    try:
        action = urljoin(url, str(form.get("action", "")))
    except ValueError:
        raise EngineFailure("unsupported") from None
    if not same_origin(url, action):
        raise EngineFailure("blocked")
    # HTML GET would replace an existing query. Do not rewrite opaque parameters.
    if urlsplit(action).query or urlsplit(action).fragment:
        raise EngineFailure("unsupported")
    return action + "?" + urlencode({field["name"]: query})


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
                html_item_selector=(
                    'main a[href], [role="main"] a[href], article a[href], li a[href]'
                ),
            ),
        )
        return [
            item
            for item in hits
            if same_origin(search_url, item.url) and item.url not in {search_url, target}
        ]
