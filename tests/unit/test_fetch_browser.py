"""Synthetic browser fixtures. No browser fallback may contact a live endpoint."""

import httpx
import pytest

from papyrus.core.interfaces import EngineFailure
from papyrus.fetching.browser import PlaywrightRenderer
from papyrus.fetching.http import HTTPFetcher

pytestmark = pytest.mark.anyio
SITE = "https://script.invalid"
SHELL = '<main>Loading…</main><script src="/site.js"></script>'


def response(body: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/html"}, text=body)


async def test_only_script_shells_invoke_renderer():
    calls = []

    class Renderer:
        async def render(self, resource, session):
            calls.append(resource.url.path)
            return b"<main>Finished.</main>"

    def serve(request):
        if request.url.path == "/static":
            return response("<p>Visible.</p><script>void 0;</script>")
        if request.url.path == "/gate":
            return response("<form>Log in</form><script>void 0;</script>")
        return response(SHELL)

    fetcher = HTTPFetcher(transport=httpx.MockTransport(serve), renderer=Renderer())
    assert "Visible." in (await fetcher.fetch(SITE + "/static", account=None)).body
    with pytest.raises(EngineFailure, match="blocked"):
        await fetcher.fetch(SITE + "/gate", account=None)
    assert "Finished." in (await fetcher.fetch(SITE + "/dynamic", account=None)).body
    assert calls == ["/dynamic"]


@pytest.mark.parametrize(
    ("output", "code"),
    [
        (SHELL, "unsupported"),
        ("<form>Sign in</form>", "blocked"),
        ("x" * 201, "unsupported"),
    ],
)
async def test_rendered_content_is_validated(output, code):
    class Renderer:
        async def render(self, resource, session):
            return output.encode()

    fetcher = HTTPFetcher(
        transport=httpx.MockTransport(lambda _: response(SHELL)), renderer=Renderer(), max_bytes=200
    )
    with pytest.raises(EngineFailure, match=code):
        await fetcher.fetch(SITE, account=None)


async def test_chromium_renders_from_isolated_httpx_resources():
    pytest.importorskip("playwright.async_api")
    calls = []

    def serve(request):
        calls.append((str(request.url), request.method))
        if request.url.path == "/":
            return response(SHELL)
        if request.url.path == "/site.js":
            return httpx.Response(
                200,
                headers={"content-type": "application/javascript"},
                text="""
                (async () => {
                    await fetch('https://other.invalid/').catch(() => {});
                    await fetch('/write', {method: 'POST'}).catch(() => {});
                    const label = await fetch('/announcement').then(r => r.text());
                    document.querySelector('main').textContent = label;
                })();
            """,
            )
        if request.url.path == "/announcement":
            return httpx.Response(200, text="Doors open at 08:45.")
        pytest.fail("unexpected request")

    fetcher = HTTPFetcher(transport=httpx.MockTransport(serve), renderer=PlaywrightRenderer())
    page = await fetcher.fetch(SITE + "/", account=None)
    assert "<main>Doors open at 08:45.</main>" in page.body
    assert calls == [(SITE + path, "GET") for path in ["/", "/site.js", "/announcement"]]
