"""FastAPI entry point for ``repody-core``."""

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from repody_common.keycloak_admin import KeycloakAdmin, KeycloakError
from repody_core.api import (
    access,
    approvals,
    audit,
    cases,
    credits,
    fraud,
    pipelines,
    platform,
    tenants,
    workflows,
)
from repody_core.infra import db
from repody_core.schemas.errors import CoreError
from repody_core.settings import get_settings

MAX_REQUEST_BODY_BYTES = 32 * 1024 * 1024


class BodyLimitMiddleware:
    """Pure ASGI request body size guard preventing unbounded memory buffering."""

    def __init__(self, app: Any, *, max_bytes: int = MAX_REQUEST_BODY_BYTES) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        for header_name, header_val in scope.get("headers", ()):
            if header_name.lower() == b"content-length":
                try:
                    if int(header_val.decode("ascii")) > self._max_bytes:
                        response = JSONResponse(
                            {"detail": "Request body exceeds the maximum allowed size."},
                            status_code=413,
                        )
                        await response(scope, receive, send)
                        return
                except ValueError:
                    break

        received = 0
        exceeded = False

        async def limited_receive() -> dict[str, Any]:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received += len(chunk)
                if received > self._max_bytes:
                    exceeded = True
                    raise CoreError(413, "Request body exceeds the maximum allowed size.")
            return message

        try:
            await self._app(scope, limited_receive, send)
        except CoreError as exc:
            if exceeded and exc.status_code == 413:
                response = JSONResponse({"detail": exc.detail}, status_code=413)
                await response(scope, receive, send)
                return
            raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    issuer = settings.keycloak_internal_issuer or settings.oidc_issuer
    secret = settings.keycloak_admin_client_secret
    directory = (
        KeycloakAdmin(issuer, client_id=settings.keycloak_admin_client_id, client_secret=secret)
        if settings.oidc_enabled and issuer and secret and secret.get_secret_value()
        else None
    )
    app.state.tenant_directory = directory
    try:
        yield
    finally:
        if directory is not None:
            await directory.close()
        await db.get_engine().dispose()


def create_app() -> FastAPI:
    """Create the ``repody-core`` FastAPI application."""
    app = FastAPI(title="Repody Core", version="0.1.0", lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware, max_bytes=MAX_REQUEST_BODY_BYTES)
    settings = get_settings()
    if settings.access_requests_enabled:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[str(settings.access_request_origin).rstrip("/")],
            allow_methods=["POST"],
            allow_headers=["Content-Type"],
        )

    @app.exception_handler(CoreError)
    async def core_error(_request: Request, exc: CoreError) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(KeycloakError)
    async def keycloak_error(_request: Request, exc: KeycloakError) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status)

    for router in (
        platform.router,
        cases.router,
        pipelines.router,
        workflows.router,
        credits.router,
        tenants.router,
        access.router,
        fraud.router,
        approvals.router,
        audit.router,
    ):
        app.include_router(router, prefix="/v1")
    return app


app = create_app()
