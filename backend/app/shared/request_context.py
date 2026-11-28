"""Per-request id and log context. No authentication and no business rules."""

import logging
import time
import uuid
from collections.abc import Mapping
from contextvars import ContextVar, Token

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import log_request

_request_id: ContextVar[str | None] = ContextVar("rentmate_request_id", default=None)
_user_id: ContextVar[str | None] = ContextVar("rentmate_user_id", default=None)
_module: ContextVar[str | None] = ContextVar("rentmate_module", default=None)
_action: ContextVar[str | None] = ContextVar("rentmate_action", default=None)
_error_code: ContextVar[str | None] = ContextVar("rentmate_error_code", default=None)

_logger = logging.getLogger("rentmate.error")


def new_request_id() -> str:
    return "req_" + str(uuid.uuid4())


def current_request_id() -> str | None:
    return _request_id.get()


def current_user_id() -> str | None:
    return _user_id.get()


def set_error_code(code: str) -> None:
    _error_code.set(code)


def bind_request_context(
    *,
    user_id: str | None = None,
    module: str | None = None,
    action: str | None = None,
) -> None:
    """Record non-secret identifiers for the request log.

    Callers must pass a user id, never a cookie, session token, or CSRF token.
    """

    if user_id is not None:
        _user_id.set(user_id)
    if module is not None:
        _module.set(module)
    if action is not None:
        _action.set(action)


class RequestContextMiddleware:
    """Assign a server-generated request id and write one JSON log line."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = new_request_id()
        tokens = _push(request_id)
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = request_id
        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers["X-Request-Id"] = request_id
            await send(message)

        try:
            try:
                await self.app(scope, receive, send_with_request_id)
            except Exception as exc:
                # FastAPI sends an Exception handler through the outer server-error
                # middleware, which re-raises outside this request context.
                if response_started:
                    raise
                status_code = 500
                set_error_code("INTERNAL_ERROR")
                _logger.error("unhandled %s", type(exc).__name__)
                from app.shared.errors import internal_error_response

                response = internal_error_response(request_id)
                await response(scope, receive, send_with_request_id)
            finally:
                latency_ms = int((time.perf_counter() - started) * 1000)
                log_request(_log_event(request_id, scope, status_code, latency_ms))
        finally:
            _reset(tokens)


def request_id_from_scope(scope: Scope) -> str | None:
    state = scope.get("state")
    if isinstance(state, dict):
        value = state.get("request_id")
        if isinstance(value, str) and value:
            return value
    return current_request_id()


def _push(request_id: str) -> tuple[Token[str | None], ...]:
    return (
        _request_id.set(request_id),
        _user_id.set(None),
        _module.set(None),
        _action.set(None),
        _error_code.set(None),
    )


def _reset(tokens: tuple[Token[str | None], ...]) -> None:
    _request_id.reset(tokens[0])
    _user_id.reset(tokens[1])
    _module.reset(tokens[2])
    _action.reset(tokens[3])
    _error_code.reset(tokens[4])


def _log_event(request_id: str, scope: Scope, status_code: int, latency_ms: int) -> Mapping[str, object]:
    return {
        "request_id": request_id,
        "user_id": _user_id.get(),
        "module": _module.get(),
        "action": _action.get(),
        "latency_ms": latency_ms,
        "error_code": _error_code.get(),
        "http_status": status_code,
        "method": scope.get("method"),
        "path": scope.get("path"),
    }
