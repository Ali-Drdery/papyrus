"""Compose the offline demo from a caller-supplied synthetic HTML file."""

from hashlib import sha256
from pathlib import Path

from bs4 import BeautifulSoup

from papyrus.core.interfaces import Candidate, PageSnapshot, Services
from papyrus.core.models import EngineWarning
from papyrus.discovery.mock import MockDiscovery
from papyrus.extraction.mock import MockExtractor
from papyrus.fetching.mock import MockFetcher
from papyrus.ranking.mock import MockRanker
from papyrus.storage.memory import MemorySliceStore


def fixture_services(path: Path) -> Services:
    html = path.read_text(encoding="utf-8")
    document = BeautifulSoup(html, "html.parser")
    link = document.select_one('link[rel="canonical"]')
    if link is None or document.title is None:
        raise ValueError("Expected a fixture with a canonical link and title")
    url = str(link["href"])
    page = PageSnapshot(
        url=url,
        version=sha256(html.encode()).hexdigest()[:16],
        body=html,
        media_type="text/html",
        warnings=(EngineWarning(code="other", detail="[MOCK] Synthetic local fixture."),),
    )
    return Services(
        discovery=MockDiscovery(Candidate(url=url, title=document.title.get_text())),
        ranker=MockRanker(),
        fetcher=MockFetcher(page),
        extractor=MockExtractor(),
        store=MemorySliceStore(),
    )
