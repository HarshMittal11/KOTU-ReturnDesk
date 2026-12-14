"""Uniform error handling.

Every non-2xx response has the shape required by the contract:
    {"error": {"code": "UPPER_SNAKE", "message": "human readable"}}
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("returndesk.errors")


class ApiError(Exception):
    """Raise anywhere in a request to return a contract-shaped error."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


# Short helpers for the errors used most often.
def unauthenticated(msg: str = "Missing, malformed or invalid bearer token") -> ApiError:
    return ApiError(401, "UNAUTHENTICATED", msg)


def forbidden(msg: str = "Your role is not allowed to do this") -> ApiError:
    return ApiError(403, "FORBIDDEN", msg)


def validation_error(msg: str) -> ApiError:
    return ApiError(422, "VALIDATION_ERROR", msg)


def bad_json(msg: str = "Request body is not valid JSON") -> ApiError:
    return ApiError(400, "INVALID_PAYLOAD", msg)


def ticket_not_found() -> ApiError:
    return ApiError(404, "TICKET_NOT_FOUND", "Ticket not found")


_HTTP_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message), status_code=exc.status)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else code
        return JSONResponse(error_body(code, message), status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Endpoints parse bodies themselves, but keep FastAPI's own validation contract-shaped too.
        errors = exc.errors()
        if any(e.get("type") == "json_invalid" for e in errors):
            return JSONResponse(error_body("INVALID_PAYLOAD", "Request body is not valid JSON"), status_code=400)
        first = errors[0] if errors else {}
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        return JSONResponse(
            error_body("VALIDATION_ERROR", f"{loc}: {first.get('msg', 'invalid')}".strip(": ")),
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Unhandled error: %s", exc)
        return JSONResponse(error_body("INTERNAL_ERROR", "Something went wrong"), status_code=500)

