"""Exercise FastAPI's multipart limits on the case upload entry point."""

from typing import Any

from httpx import ASGITransport, AsyncClient

from repody_core.api.cases import MAX_CASE_BYTES
from repody_core.api.deps import get_store
from repody_core.infra.storage import get_case_storage
from repody_core.main import create_app


async def test_case_upload_rejects_oversized_body_before_storage(core_store: Any) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store

    def storage_not_reached():
        raise AssertionError("An oversized multipart request must stop before storage")

    app.dependency_overrides[get_case_storage] = storage_not_reached
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/cases/with-files",
            data={"case": "{}"},
            files={
                "files": ("oversized.pdf", b"0" * (MAX_CASE_BYTES + 128 * 1024), "application/pdf")
            },
        )
    assert response.status_code == 413
