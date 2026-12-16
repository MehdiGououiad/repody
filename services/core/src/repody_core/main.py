"""FastAPI entry point for ``repody-core``."""

from collections.abc import Mapping
from contextlib import asynccontextmanager
from http import HTTPStatus

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from repody_common.keycloak_admin import KeycloakAdmin, KeycloakError
from repody_common.observability import RequestIdMiddleware, setup_observability
from repody_common.storage import StorageUnavailableError
from repody_core import bootstrap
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
from repody_core.domain.errors import CoreError, ErrorCode, FraudRateLimitError
from repody_core.schemas.problems import ProblemDetails
from repody_core.settings import get_settings

MAX_REQUEST_BODY_BYTES = 1 * 1024 * 1024
# Postgres: character_not_in_repertoire, untranslatable_character.
UNSTORABLE_TEXT = frozenset({"22021", "22P05"})


def _problem_response(
    status_code: int,
    detail: str,
    headers: Mapping[str, str] | None = None,
    *,
    code: ErrorCode | None = None,
    params: Mapping[str, str | int] | None = None,
) -> JSONResponse:
    """Return an RFC 9457 Problem Details JSON response while preserving ``detail``."""
    try:
        title = HTTPStatus(status_code).phrase
    except ValueError:
        title = "Error"
    return JSONResponse(
        {
            "type": "about:blank",
            "title": title,
            "status": status_code,
            "detail": detail,
            **({"code": code, "params": params or {}} if code else {}),
        },
        status_code=status_code,
        headers=headers,
        media_type="application/problem+json",
    )


def _operation_id(route: APIRoute) -> str:
    """Name each operation after its route function, so generated clients read ``listCases``.

    https://fastapi.tiangolo.com/advanced/generate-clients/#custom-generate-unique-id-function
    """
    return route.name


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_observability(
        settings.deployment_environment,
        log_json=settings.log_json,
        debug=settings.debug,
    )
    issuer = settings.keycloak_internal_issuer or settings.oidc_issuer
    secret = settings.keycloak_admin_client_secret
    directory = (
        KeycloakAdmin(issuer, client_id=settings.keycloak_admin_client_id, client_secret=secret)
        if settings.oidc_enabled and issuer and secret and secret.get_secret_value()
        else None
    )
    turnstile_client = httpx.AsyncClient(timeout=10)
    app.state.tenant_directory = directory
    app.state.turnstile_client = turnstile_client
    try:
        yield
    finally:
        await turnstile_client.aclose()
        if directory is not None:
            await directory.close()
        await bootstrap.dispose_database()


def create_app() -> FastAPI:
    """Create the ``repody-core`` FastAPI application."""
    app = FastAPI(
        title="Repody Core",
        version="0.1.0",
        lifespan=lifespan,
        max_body_size=MAX_REQUEST_BODY_BYTES,
        generate_unique_id_function=_operation_id,
        responses={"default": {"model": ProblemDetails, "description": "The call failed."}},
    )
    bootstrap.wire_dependencies(app)
    settings = get_settings()
    if settings.access_requests_enabled:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[str(settings.access_request_origin).rstrip("/")],
            allow_methods=["POST"],
            allow_headers=["Content-Type"],
        )
    # Added last (Starlette wraps LIFO) so OPTIONS preflight and error responses get X-Request-ID.
    app.add_middleware(RequestIdMiddleware)

    @app.exception_handler(CoreError)
    async def core_error(_request: Request, exc: CoreError) -> JSONResponse:
        headers = (
            {"Retry-After": str(exc.retry_after)} if isinstance(exc, FraudRateLimitError) else None
        )
        return _problem_response(
            exc.status_code, exc.detail, headers=headers, code=exc.code, params=exc.params
        )

    @app.exception_handler(StorageUnavailableError)
    async def storage_unavailable(_request: Request, exc: StorageUnavailableError) -> JSONResponse:
        return _problem_response(503, str(exc), headers={"Retry-After": "5"})

    @app.exception_handler(KeycloakError)
    async def keycloak_error(_request: Request, exc: KeycloakError) -> JSONResponse:
        return _problem_response(exc.status, exc.detail)

    @app.exception_handler(DBAPIError)
    async def database_error(_request: Request, exc: DBAPIError) -> JSONResponse:
        # A NUL character is valid in JSON and in an address, and Postgres stores none.
        if getattr(exc.orig, "sqlstate", None) in UNSTORABLE_TEXT:
            return _problem_response(422, "Text cannot contain a NUL character.")
        raise exc

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem_response(exc.status_code, exc.detail, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized = [
            {key: value for key, value in err.items() if key != "input"} for err in exc.errors()
        ]
        return JSONResponse(
            {
                "type": "about:blank",
                "title": HTTPStatus.UNPROCESSABLE_ENTITY.phrase,
                "status": 422,
                "detail": jsonable_encoder(sanitized),
            },
            status_code=422,
            media_type="application/problem+json",
        )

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
