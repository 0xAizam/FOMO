"""Shared building blocks of the /api/v1 REST API.

* one response envelope for everything: ``{"data": ..., "meta": {...}, "error": null}``
* one error shape: ``{"data": null, "meta": {...}, "error": {"code", "message", "details"?}}``
* pagination (``limit`` / ``offset``) with a ``meta.pagination`` block
* access control (``require_access``): API keys when configured, otherwise loopback only
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.database.session import get_session

LOGGER = logging.getLogger(__name__)
API_PREFIX = "/api/v1"
LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}
MAX_LIMIT = 200


# ------------------------------------------------------------------ envelope

def _now() -> str:
    return datetime.now(UTC).isoformat()


def ok(data: Any, **meta: Any) -> dict[str, Any]:
    return {"data": data, "meta": {"generated_at": _now(), **meta}, "error": None}


@dataclass(frozen=True)
class Page:
    limit: int
    offset: int

    def slice(self, items: list[Any]) -> list[Any]:
        return items[self.offset:self.offset + self.limit]

    def meta(self, total: int, returned: int) -> dict[str, Any]:
        return {
            "limit": self.limit, "offset": self.offset, "total": total, "returned": returned,
            "has_more": self.offset + returned < total,
        }


def pagination(
    limit: int = Query(50, ge=1, le=MAX_LIMIT, description="page size (1-200)"),
    offset: int = Query(0, ge=0, description="number of items to skip"),
) -> Page:
    return Page(limit, offset)


def paged(items: list[Any], page: Page, total: int | None = None, **meta: Any) -> dict[str, Any]:
    """Envelope for a list. ``items`` is already the requested page when ``total`` is given."""
    if total is None:
        total, items = len(items), page.slice(items)
    return ok(items, pagination=page.meta(total, len(items)), **meta)


def error_response(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return JSONResponse(status_code=status, content={"data": None, "meta": {"generated_at": _now()}, "error": error})


class ApiError(HTTPException):
    """HTTP error with a stable machine-readable ``code``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status_code=status, detail=message)
        self.code = code


_STATUS_CODES = {
    400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict",
    422: "validation_error", 429: "rate_limited", 502: "provider_error", 503: "provider_unavailable",
}


def install_error_handlers(app) -> None:
    """Envelope errors for /api/v1 only; every other route keeps FastAPI's default format."""
    from fastapi.exception_handlers import (
        http_exception_handler,
        request_validation_exception_handler,
    )
    from fastapi.exceptions import RequestValidationError
    from starlette.exceptions import HTTPException as StarletteHTTPException

    def is_v1(request: Request) -> bool:
        return request.url.path.startswith(API_PREFIX)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        if not is_v1(request):
            return await http_exception_handler(request, exc)
        code = getattr(exc, "code", None) or _STATUS_CODES.get(exc.status_code, "error")
        response = error_response(exc.status_code, code, str(exc.detail))
        for key, value in (getattr(exc, "headers", None) or {}).items():
            response.headers[key] = value
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        if not is_v1(request):
            return await request_validation_exception_handler(request, exc)
        details = [{"field": ".".join(str(p) for p in e["loc"] if p != "query"), "message": e["msg"]}
                   for e in exc.errors()]
        return error_response(422, "validation_error", "Invalid request parameters.", details)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        LOGGER.exception("unhandled error on %s", request.url.path)
        if not is_v1(request):
            return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
        # never leak internals (paths, SQL, keys) to API clients
        return error_response(500, "internal_error", "Unexpected server error.")


# ------------------------------------------------------------------ access control

@dataclass(frozen=True)
class Principal:
    """Who is calling: the local ``owner`` (loopback / API key) or an account (``admin`` / ``user``)."""

    role: str = "owner"
    via: str = "loopback"
    user_id: int | None = None
    username: str | None = None
    token_id: int | None = None
    plan: str = "free"

    @property
    def is_staff(self) -> bool:
        return self.role in ("owner", "admin")

    @property
    def label(self) -> str:
        return self.username or self.role


def _configured_keys() -> list[str]:
    return [k.strip() for k in get_settings().api_auth_keys.split(",") if k.strip()]


def _matches(token: str, key: str) -> bool:
    if key.startswith("sha256:"):
        digest = hashlib.sha256(token.encode()).hexdigest()
        return hmac.compare_digest(digest, key[7:].lower())
    return hmac.compare_digest(token.encode(), key.encode())


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else request.headers.get("x-api-key", "").strip()


def _is_local(request: Request) -> bool:
    """Loopback caller that did NOT come through a reverse proxy (a proxy on this machine would make every
    remote visitor look local)."""
    if any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip")):
        return False
    host = request.client.host if request.client else ""
    return host in LOOPBACK


async def authenticate(request: Request, session: AsyncSession) -> Principal:
    """Owner API key, an account token, or - with no keys configured - a local request. Raises ApiError."""
    token = _bearer(request)
    keys = _configured_keys()
    if token and any(_matches(token, key) for key in keys):
        return Principal(via="api_key")
    if token:
        from app.services import accounts

        found = await accounts.resolve_token(session, token)
        if found:
            user, row = found
            return Principal(role=user.role, via="token", user_id=user.id, username=user.username, token_id=row.id, plan=user.plan)
        raise ApiError(401, "unauthorized", "Invalid, expired or revoked token.")
    if keys:
        raise ApiError(401, "unauthorized", "A valid API key or login token is required (Authorization: Bearer <token>).")
    if not _is_local(request):
        raise ApiError(403, "api_key_required", "Log in, or set API_AUTH_KEYS to allow requests from other machines.")
    return Principal(via="loopback")


async def require_access(request: Request, session: AsyncSession = Depends(get_session)) -> Principal:
    return await authenticate(request, session)


def require_staff(principal: Principal = Depends(require_access)) -> Principal:
    if not principal.is_staff:
        raise ApiError(403, "forbidden", "This needs an administrator.")
    return principal


Access = Depends(require_access)


def parse_time(value: str | None, field: str) -> datetime | None:
    """ISO-8601 -> aware UTC datetime (400 with a clear message otherwise)."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ApiError(422, "validation_error", f"{field} must be an ISO-8601 time, e.g. 2026-11-28T12:00:00Z") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
