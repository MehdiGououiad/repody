"""Readiness probe tests for Postgres, S3 object storage, and Hatchet (ARCH-03)."""

from collections.abc import Iterator

import httpx
import pytest

from repody_core.api import deps
from repody_core.main import create_app
from repody_core.settings import get_settings


class _StubHealthProbe:
    def __init__(
        self,
        *,
        database: bool | Exception = True,
        storage: bool | Exception = True,
        hatchet: bool | Exception = True,
    ) -> None:
        self._database = database
        self._storage = storage
        self._hatchet = hatchet
        self.hatchet_calls = 0

    async def check_database(self, *, timeout_seconds: float) -> bool:
        if isinstance(self._database, Exception):
            raise self._database
        return self._database

    async def check_storage(self, *, timeout_seconds: float) -> bool:
        if isinstance(self._storage, Exception):
            raise self._storage
        return self._storage

    async def check_hatchet(self, *, timeout_seconds: float) -> bool:
        self.hatchet_calls += 1
        if isinstance(self._hatchet, Exception):
            raise self._hatchet
        return self._hatchet


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _call_healthz(probe: _StubHealthProbe) -> httpx.Response:
    app = create_app()
    app.dependency_overrides[deps.get_health_probe] = lambda: probe
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/v1/healthz")


@pytest.mark.asyncio
async def test_healthz_ok_when_all_dependencies_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPODY_CORE_HATCHET_ENABLED", "true")
    probe = _StubHealthProbe(database=True, storage=True, hatchet=True)
    response = await _call_healthz(probe)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] is True
    assert body["storage"] is True
    assert body["hatchet"] is True
    assert probe.hatchet_calls == 1


@pytest.mark.asyncio
async def test_healthz_degraded_when_hatchet_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPODY_CORE_HATCHET_ENABLED", "true")
    probe = _StubHealthProbe(database=True, storage=True, hatchet=ConnectionRefusedError("down"))
    response = await _call_healthz(probe)
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"] is True
    assert body["storage"] is True
    assert body["hatchet"] is False


@pytest.mark.asyncio
async def test_healthz_degraded_when_storage_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPODY_CORE_HATCHET_ENABLED", "true")
    probe = _StubHealthProbe(database=True, storage=RuntimeError("s3 down"), hatchet=True)
    response = await _call_healthz(probe)
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"] is True
    assert body["storage"] is False
    assert body["hatchet"] is True


@pytest.mark.asyncio
async def test_healthz_skips_hatchet_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPODY_CORE_HATCHET_ENABLED", "false")
    probe = _StubHealthProbe(database=True, storage=True, hatchet=False)
    response = await _call_healthz(probe)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] is True
    assert body["storage"] is True
    assert body["hatchet"] is None
    assert probe.hatchet_calls == 0
