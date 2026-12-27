import logging
import sqlite3
import traceback
from collections.abc import Mapping
from datetime import datetime

from fastapi.exceptions import RequestValidationError, ResponseValidationError
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as NoFreeConnection
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from submon.api.schemas import ErrorBody, ErrorDetail

_log = logging.getLogger(__name__)

_OF_THE_FRAMEWORK = {
    404: ("not_found", "There is nothing at this address."),
    405: ("method_not_allowed", "This address does not support that method."),
}


class ApiError(HTTPException):
    """What the owner is told, so `message` holds no path, token or statement."""

    # FastAPI passes on an HTTPException that is raised while it reads a request, and turns others into 400.

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        retryable: bool = False,
        *,
        headers: Mapping[str, str] | None = None,
        retry_at: datetime | None = None,
    ) -> None:
        super().__init__(status, message, headers)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_at = retry_at


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"This {what} does not exist.")


def error_response(request: Request, error: Exception) -> Response:
    correlation_id: str = request.state.correlation_id
    answer = _answer(error, correlation_id)
    detail = ErrorDetail(
        code=answer.code,
        message=answer.message,
        retryable=answer.retryable,
        correlation_id=correlation_id,
        retry_at=answer.retry_at,
    )
    content = ErrorBody(error=detail).model_dump(mode="json", exclude_none=True)
    return JSONResponse(content, answer.status_code, answer.headers)


async def handle_error(request: Request, error: Exception) -> Response:
    return error_response(request, error)


def _answer(error: Exception, correlation_id: str) -> ApiError:
    if isinstance(error, ApiError):
        return error
    if isinstance(error, RequestValidationError):
        return ApiError(422, "invalid_request", _invalid(error))
    if isinstance(error, HTTPException):
        code, message = _OF_THE_FRAMEWORK.get(
            error.status_code, ("bad_request", "SubMon does not understand this request.")
        )
        return ApiError(error.status_code, code, message, headers=error.headers)
    if _is_busy(error):
        _log.warning("The database was busy for too long, correlation id %s", correlation_id)
        return ApiError(503, "busy", "SubMon is busy. Try again in a moment.", retryable=True)
    if isinstance(error, ResponseValidationError | ValidationError):
        _log.error("A request failed, correlation id %s: %s", correlation_id, _without_values(error))
    else:
        _log.error("A request failed, correlation id %s", correlation_id, exc_info=error)
    return ApiError(500, "internal_error", "Something went wrong. The log of SubMon has the details.")


def _invalid(error: RequestValidationError) -> str:
    # Only the outer name is one of ours for certain: further in it can be a key that was sent. Pydantic's
    # own messages can repeat values.
    names = dict.fromkeys(
        str(place[1])
        for problem in error.errors()
        if len(place := problem["loc"]) > 1
        and isinstance(place[1], str)
        and problem["type"] != "extra_forbidden"
    )
    if not names:
        return "The request is not valid."
    return f"Missing or not valid: {', '.join(names)}."


def _without_values(error: ResponseValidationError | ValidationError) -> str:
    """The text of these repeats the data that did not fit, which could be a token."""
    kinds = ", ".join(sorted({problem["type"] for problem in error.errors()}))
    # FastAPI validates after the handler has returned, so the traceback does not show which one it was.
    handler = getattr(error, "endpoint_function", None)
    source = f" in the answer of {handler}" if handler else ""
    trace = "".join(traceback.format_tb(error.__traceback__))
    return f"{type(error).__name__}{source} ({kinds})\n{trace}"


def _is_busy(error: Exception) -> bool:
    if isinstance(error, NoFreeConnection):
        return True
    code = getattr(error.orig, "sqlite_errorcode", 0) if isinstance(error, OperationalError) else 0
    return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
