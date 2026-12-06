"""Persistent budget ledger for the isolated real-LLM E2E session.

The ledger is a local JSON file outside the repository. It is written before
every provider request, so restarting the runner cannot reset the session
budget or the per-job call count. It never stores the API key or the prompt
text: only a run id, counters, and small non-secret request metadata.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class BudgetLedgerError(RuntimeError):
    """The ledger is unreadable, corrupt, or belongs to another run."""


@dataclass(frozen=True)
class BudgetSnapshot:
    """Counters restored by a new runner process."""

    run_id: str
    requests_used: int
    calls_by_job: dict[str, int]
    events: tuple[dict[str, Any], ...] = ()


class BudgetLedger(Protocol):
    """Minimal persistence port used by ``BudgetState``."""

    def load(self, run_id: str) -> BudgetSnapshot: ...

    def record(
        self,
        *,
        run_id: str,
        job_id: str,
        requests_used: int,
        calls_by_job: Mapping[str, int],
        event: Mapping[str, Any],
    ) -> None: ...


class FileBudgetLedger:
    """Atomic JSON ledger. A different run id fails closed instead of resetting."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        if not self.path.is_absolute():
            raise BudgetLedgerError("budget ledger path must be absolute")

    def load(self, run_id: str) -> BudgetSnapshot:
        if not self.path.exists():
            return BudgetSnapshot(run_id=run_id, requests_used=0, calls_by_job={})
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BudgetLedgerError("budget ledger is not readable JSON") from exc
        if not isinstance(raw, dict):
            raise BudgetLedgerError("budget ledger must be a JSON object")
        stored_run = raw.get("run_id")
        if stored_run != run_id:
            raise BudgetLedgerError(
                "budget ledger belongs to a different run; archive it explicitly "
                "instead of resetting the budget"
            )
        requests_used = raw.get("requests_used")
        calls_by_job = raw.get("calls_by_job", {})
        events = raw.get("events", [])
        if isinstance(requests_used, bool) or not isinstance(requests_used, int):
            raise BudgetLedgerError("budget ledger requests_used must be an integer")
        if requests_used < 0:
            raise BudgetLedgerError("budget ledger requests_used must not be negative")
        if not isinstance(calls_by_job, dict) or not all(
            isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool)
            for key, value in calls_by_job.items()
        ):
            raise BudgetLedgerError("budget ledger calls_by_job is malformed")
        if not isinstance(events, list) or not all(isinstance(item, dict) for item in events):
            raise BudgetLedgerError("budget ledger events are malformed")
        return BudgetSnapshot(
            run_id=run_id,
            requests_used=requests_used,
            calls_by_job=dict(calls_by_job),
            events=tuple(events),
        )

    def record(
        self,
        *,
        run_id: str,
        job_id: str,
        requests_used: int,
        calls_by_job: Mapping[str, int],
        event: Mapping[str, Any],
    ) -> None:
        current = self.load(run_id)
        payload = {
            "run_id": run_id,
            "requests_used": requests_used,
            "calls_by_job": dict(calls_by_job),
            "events": [*current.events, dict(event)],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        try:
            os.chmod(temporary, 0o600)
        except OSError:  # pragma: no cover - Windows may not support chmod
            pass
        os.replace(temporary, self.path)
