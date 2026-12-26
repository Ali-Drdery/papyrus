from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from papyrus.api.app import create_app
from papyrus.core.config import Settings
from papyrus.core.interfaces import Services
from papyrus.fixtures import fixture_services


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def services() -> Services:
    return fixture_services(Path(__file__).parent / "fixtures" / "workshop.html")


@pytest.fixture
def client_for(services: Services):
    def make_client(*, settings: Settings | None = None, **adapters) -> httpx.AsyncClient:
        app = create_app(replace(services, **adapters), settings)
        transport = httpx.ASGITransport(app=app)
        return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787")

    return make_client


@pytest.fixture
async def client(client_for) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for() as client:
        yield client
