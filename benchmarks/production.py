"""Exercise the production adapters against the evaluator's closed synthetic corpus."""

from dataclasses import replace
from html import escape

from benchmarks.adapters import Corpus
from papyrus.api.live import live_services
from papyrus.core.interfaces import PageSnapshot, Services
from papyrus.discovery import LocalCorpusProvider
from papyrus.fetching.browser import BrowserRenderer
from papyrus.fetching.http import HttpFetcher


async def _offline_dns(host: str, port: int) -> list[str]:
    # Pass the fetcher's address check without DNS. MockTransport handles every request.
    return ["93.184.216.34"]


def _http_page(page: PageSnapshot) -> PageSnapshot:
    # Corpus.transport sends only body and media type. Serialize the fixture's
    # declared date in the HTML head so it survives the real fetcher's HTTP path.
    if page.date is None or page.media_type != "text/html":
        return page
    meta = f'<meta name="date" content="{escape(page.date)}">'
    return replace(page, body=page.body.replace("</head>", meta + "</head>", 1))


def build(corpus: Corpus) -> Services:
    return _build(corpus, renderer=None)


def build_browser(corpus: Corpus) -> Services:
    """Run the actual Playwright fallback with the same closed HTTP transport."""
    return _build(corpus, renderer=BrowserRenderer())


def _build(corpus: Corpus, renderer: BrowserRenderer | None) -> Services:
    source = replace(corpus, pages={url: _http_page(page) for url, page in corpus.pages.items()})
    return live_services(
        HttpFetcher(transport=source.transport(), resolver=_offline_dns, renderer=renderer),
        providers=(LocalCorpusProvider(corpus.candidates),),
    )
