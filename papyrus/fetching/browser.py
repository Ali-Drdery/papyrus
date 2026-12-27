"""Optional Playwright rendering. Chromium never opens a network connection itself.

Every request is intercepted and served through HttpFetcher.download, so the same
address, redirect, size and cookie rules apply. A dead proxy makes anything that
escapes interception fail closed.
"""

import asyncio

from .http import _origin


class BrowserRenderer:
    def __init__(self, *, timeout: float = 7.0, max_requests: int = 40) -> None:
        self._timeout = timeout
        self._max_requests = max_requests
        self._lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(2)
        self._playwright = None
        self._browser = None

    async def _start(self):
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                from playwright.async_api import async_playwright  # Optional extra.

                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    proxy={"server": "http://127.0.0.1:9", "bypass": "<-loopback>"},
                    args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                )
            return self._browser

    async def render(self, url: str, fetcher, account) -> str:
        async with self._slots, asyncio.timeout(self._timeout):
            browser = await self._start()
            context = await browser.new_context(service_workers="block", accept_downloads=False)
            used = 0

            async def serve(route):
                nonlocal used
                request = route.request
                used += 1
                try:
                    if (
                        used > self._max_requests
                        or request.method != "GET"
                        or request.resource_type in {"image", "media", "font"}
                        or (account is not None and _origin(request.url) != _origin(url))
                    ):
                        await route.abort()
                        return
                    result = await fetcher.download(
                        request.url, account, follow_redirects=account is None
                    )
                    await route.fulfill(
                        status=result.status,
                        body=result.content,
                        headers={"content-type": result.content_type},
                    )
                except Exception:
                    await route.abort()

            try:
                await context.route("**/*", serve)
                await context.route_web_socket("**/*", lambda socket: socket.close())
                page = await context.new_page()
                await page.goto(url, wait_until="load")
                try:
                    await page.wait_for_load_state("networkidle", timeout=2000)
                except Exception:
                    pass  # Polling pages never go idle. Use what has rendered.
                return await page.content()
            finally:
                await context.close()

    async def aclose(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
