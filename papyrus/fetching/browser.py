"""Opt-in Playwright rendering with an offline, per-inspection Chromium context."""

import asyncio
from typing import TYPE_CHECKING, Protocol

from papyrus.core.interfaces import EngineFailure
from papyrus.fetching.transport import Resource, Session, target

if TYPE_CHECKING:
    from playwright.async_api import Route

_POLICY = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class Renderer(Protocol):
    async def render(self, resource: Resource, session: Session) -> bytes: ...


class PlaywrightRenderer:
    """Use the fetched response once. Never give browser code a cookie jar or network access."""

    def __init__(self, *, max_assets: int = 8) -> None:
        if max_assets < 0:
            raise ValueError("Invalid asset limit")
        self._max_assets = max_assets

    async def render(self, resource: Resource, session: Session) -> bytes:
        try:
            from playwright.async_api import TimeoutError as BrowserTimeout
            from playwright.async_api import async_playwright
        except ImportError:
            raise EngineFailure("unsupported") from None

        remaining = session.max_bytes - len(resource.data)
        assets = self._max_assets
        served = False
        lock = asyncio.Lock()

        async def serve(route: "Route") -> None:
            nonlocal remaining, assets, served
            request = route.request
            async with lock:
                try:
                    url = target(request.url, site=resource.url)
                    if request.method != "GET":
                        raise EngineFailure("blocked")
                    if request.resource_type == "document" and not served:
                        served = True
                        await route.fulfill(
                            body=resource.data,
                            content_type=resource.headers.get("content-type"),
                            headers={"content-security-policy": _POLICY},
                        )
                        return
                    if request.resource_type not in {"script", "xhr", "fetch"} or assets <= 0:
                        raise EngineFailure("blocked")
                    assets -= 1
                    asset = await session.request(url, byte_limit=remaining)
                    if asset.status != 200:
                        raise EngineFailure("blocked")
                    remaining -= len(asset.data)
                    await route.fulfill(
                        body=asset.data,
                        content_type=asset.headers.get("content-type"),
                    )
                except Exception:
                    # Never fall through to a live browser request or log the rejected URL.
                    await route.abort()

        try:
            async with async_playwright() as driver:
                async with await driver.chromium.launch(
                    chromium_sandbox=True,
                    args=[
                        "--host-resolver-rules=MAP * ~NOTFOUND",
                        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    ],
                ) as browser:
                    context = await browser.new_context(offline=True, service_workers="block")
                    await context.route("**/*", serve)
                    await context.route_web_socket("**/*", lambda socket: socket.close())
                    page = await context.new_page()
                    await page.goto(str(resource.url), wait_until="domcontentloaded")
                    await page.wait_for_function(
                        """() => {
                            const text = document.body?.innerText.trim();
                            return text && !/^loading[….! ]*$/i.test(text);
                        }""",
                        timeout=3000,
                    )
                    markup = await page.evaluate(
                        """limit => {
                            const html = document.documentElement.outerHTML;
                            return html.length <= limit ? html : null;
                        }""",
                        session.max_bytes,
                    )
        except BrowserTimeout:
            raise TimeoutError from None
        except Exception:
            raise EngineFailure("internal") from None
        if not isinstance(markup, str) or len(data := markup.encode()) > session.max_bytes:
            raise EngineFailure("unsupported")
        return data
