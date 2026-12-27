"""In-memory final request guard between preflight and the model call.

The managed preflight captures the exact authorized model-input hash (never
the input text) and the execution wrapper exposes it to the handler call
through a context-local value. Immediately before reserving budget or sending
a provider request, the managed gateway compares the actual outgoing
``AgentContext.text`` SHA-256 and re-validates the current local AI state.
No database transaction or lock is held while the model call runs.
"""

from __future__ import annotations

import hashlib
from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class AuthorizedRequestSnapshot:
    """Immutable per-call authorization scope; contains no business text."""

    job_id: UUID
    user_id: UUID
    fingerprint: str
    generation: str
    model_input_sha256: str


_CURRENT_REQUEST_SNAPSHOT: ContextVar[AuthorizedRequestSnapshot | None] = ContextVar(
    "rentmate_authorized_request_snapshot",
    default=None,
)


def model_input_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def set_authorized_request_snapshot(
    snapshot: AuthorizedRequestSnapshot | None,
) -> Token[AuthorizedRequestSnapshot | None]:
    return _CURRENT_REQUEST_SNAPSHOT.set(snapshot)


def reset_authorized_request_snapshot(
    token: Token[AuthorizedRequestSnapshot | None],
) -> None:
    _CURRENT_REQUEST_SNAPSHOT.reset(token)


def current_authorized_request_snapshot() -> AuthorizedRequestSnapshot | None:
    return _CURRENT_REQUEST_SNAPSHOT.get()
