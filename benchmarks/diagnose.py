"""Sanitized local diagnostic for /find -> /inspect -> /open.

Uses Tavily only when TAVILY_API_KEY is exported privately (it is never printed),
or an explicit --source/--url. Reports stage counts, statuses and timings,
not page text, request bodies, credentials or full URLs. Run from the repository
root with the same Python environment as the production server.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from papyrus.api.app import create_app
from papyrus.api.live import DEFAULT_LIVE_EVIDENCE_TOKENS, live_services
from papyrus.core.config import Settings
from papyrus.discovery import DiscoveryProvider, SearXNGProvider, TavilyProvider
from papyrus.discovery.urls import is_valid_http_url
from papyrus.fetching import pdf
from papyrus.fetching.browser import BrowserRenderer
from papyrus.fetching.http import FetchConfig, HttpFetcher


def _safe_host(url: str) -> str:
    if not is_valid_http_url(url):
        return "invalid-url"
    return str(urlsplit(url).hostname or "unknown")


def _safe_title(title: str) -> str:
    return " ".join(title.split())[:80]


def _line(stage: str, status: str, detail: str = "") -> None:
    suffix = f" | {detail}" if detail else ""
    print(f"{stage}: {status}{suffix}")


def _build_providers(*, need_public: bool) -> tuple[list[DiscoveryProvider], bool]:
    if not need_public:
        return [], True
    try:
        if tavily := TavilyProvider.from_env(max_candidates=16, apply_freshness_time_range=True):
            return [tavily], True
    except ValueError:
        return [], False
    base_url = os.environ.get("PAPYRUS_SEARXNG_URL")
    if base_url:
        try:
            return [SearXNGProvider(base_url)], True
        except ValueError:
            return [], False
    return [], True


def _bundle(response: httpx.Response) -> dict:
    try:
        value = response.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def diagnose(args: argparse.Namespace) -> int:
    budget = args.budget or int(
        os.environ.get("PAPYRUS_EVIDENCE_TOKENS", str(DEFAULT_LIVE_EVIDENCE_TOKENS))
    )
    fetcher = HttpFetcher(
        FetchConfig(enable_pdf=pdf.available()),
        renderer=BrowserRenderer() if args.browser else None,
    )
    try:
        providers, configured = _build_providers(need_public=not args.url and not args.source)
        if not configured:
            _line("find", "error", "invalid provider configuration")
            return 2
        if not args.url and not args.source and not providers:
            _line(
                "find",
                "unconfigured",
                "export TAVILY_API_KEY privately, pass --source URL, or pass --url",
            )
            return 2
        services = live_services(
            fetcher,
            providers=providers,
            refine_public=True,
            source_forms=True,
        )
        settings = Settings(evidence_tokens=budget)
        app = create_app(services, settings)
        _line("budget", "ok", f"{budget} tokens")
        urls: list[str] = []
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
        ) as client:
            if args.url:
                urls = [args.url]
                _line("find", "skipped", "direct --url inspection")
            else:
                body: dict[str, object] = {
                    "contract": "agent-search/1",
                    "query": args.query,
                    "role": args.role,
                    "freshness": None,
                }
                if args.source:
                    body["source"] = {"search_url": args.source}
                started = perf_counter()
                response = await client.post("/find", json=body)
                elapsed = (perf_counter() - started) * 1000
                payload = _bundle(response)
                error = payload.get("error")
                if response.status_code != 200:
                    code = error.get("code") if isinstance(error, dict) else "invalid"
                    _line(
                        "find",
                        "error",
                        f"status={response.status_code} code={code} ms={elapsed:.0f}",
                    )
                    return 0
                results = payload.get("results")
                results = results if isinstance(results, list) else []
                _line(
                    "find",
                    "ok" if results else "empty",
                    f"candidates={len(results)} ms={elapsed:.0f}",
                )
                for index, item in enumerate(results[: args.depth], 1):
                    if not isinstance(item, dict):
                        continue
                    url = item.get("url")
                    if not isinstance(url, str):
                        continue
                    detail = (
                        f"host={_safe_host(url)} date={item.get('date') or 'null'} "
                        f"trust={float(item.get('trust') or 0):.3f}"
                    )
                    if args.show_titles:
                        detail += f" title={_safe_title(str(item.get('title', '')))!r}"
                    _line(f"result[{index}]", "ok", detail)
                    urls.append(url)
            for index, url in enumerate(urls[: args.depth], 1):
                label = f"page[{index}]"
                started = perf_counter()
                inspected = await client.post(
                    "/inspect",
                    json={"contract": "agent-search/1", "url": url, "query": args.query},
                )
                elapsed = (perf_counter() - started) * 1000
                payload = _bundle(inspected)
                error = payload.get("error")
                if inspected.status_code != 200:
                    code = error.get("code") if isinstance(error, dict) else "invalid"
                    _line(
                        f"{label}.inspect",
                        "error",
                        f"status={inspected.status_code} code={code} ms={elapsed:.0f}",
                    )
                    continue
                outline = payload.get("outline")
                outline = outline if isinstance(outline, list) else []
                warnings = payload.get("warnings")
                warning_codes = (
                    ",".join(str(item.get("code")) for item in warnings if isinstance(item, dict))
                    if isinstance(warnings, list)
                    else ""
                )
                _line(
                    f"{label}.inspect",
                    "ok" if outline else "empty_outline",
                    f"slices={len(outline)} ms={elapsed:.0f} warnings={warning_codes or 'none'}",
                )
                if not outline or not isinstance(outline[0], dict):
                    continue
                first = outline[0]
                slice_id = first.get("slice_id")
                if not isinstance(slice_id, str):
                    continue
                started = perf_counter()
                opened = await client.post(
                    "/open",
                    json={
                        "contract": "agent-search/1",
                        "url": url,
                        "slice_id": slice_id,
                    },
                )
                elapsed = (perf_counter() - started) * 1000
                payload = _bundle(opened)
                error = payload.get("error")
                if opened.status_code != 200:
                    code = error.get("code") if isinstance(error, dict) else "invalid"
                    _line(
                        f"{label}.open_first",
                        "error",
                        f"status={opened.status_code} code={code} ms={elapsed:.0f}",
                    )
                    continue
                content = payload.get("content")
                words = len(content.split()) if isinstance(content, str) else 0
                _line(
                    f"{label}.open_first",
                    "ok",
                    f"kind={payload.get('kind')} words={words} ms={elapsed:.0f}",
                )
    finally:
        await fetcher.aclose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True, help="public query text")
    parser.add_argument("--url", help="inspect one URL directly, skipping /find")
    parser.add_argument("--source", help="explicit site search_url for /find")
    parser.add_argument("--role", default=None, help="optional role value")
    parser.add_argument("--depth", type=int, default=1, help="number of /find results to inspect")
    parser.add_argument("--budget", type=int, default=None, help="inspection token budget")
    parser.add_argument("--browser", action="store_true", help="allow the Playwright fallback")
    parser.add_argument("--show-titles", action="store_true", help="include short page titles")
    args = parser.parse_args()
    if args.depth < 1 or (args.budget is not None and args.budget < 1):
        parser.error("--depth and --budget must be positive")
    return asyncio.run(diagnose(args))


if __name__ == "__main__":
    raise SystemExit(main())
