"""Versioned prompt files for the four current agent tasks.

Loading is limited to the registered task types. This module does not call a
model, read materials, or touch the database.
"""

from pathlib import Path

PROMPT_VERSION = "agent4.5"

_CALLER_HEADING = "【调用方输入】"
# Hard cap for the caller-supplied part of one model request. Individual
# builders also truncate source text with explicit markers; this final cap
# guarantees no request grows without bound across observations/values.
MAX_CALLER_TEXT_CHARS = 40_000
CALLER_TRUNCATION_MARK = "\n[调用方输入已截断：达到请求总长度上限]"

_PROMPT_FILES = {
    "extract_material": "extract_material.md",
    "extract_commitments": "extract_commitments.md",
    "organize_observation": "organize_observation.md",
    "extract_contract_items": "extract_contract_items.md",
}


class UnknownPrompt(ValueError):
    """The task type has no registered prompt file."""


def load_prompt(task_type: str) -> str:
    """Return the prompt text for one registered task type."""
    filename = _PROMPT_FILES.get(task_type)
    if filename is None:
        raise UnknownPrompt(f"unknown prompt task type: {task_type}")
    root = Path(__file__).resolve().parent / "prompts"
    path = (root / filename).resolve()
    if path.parent != root:
        raise UnknownPrompt(f"unknown prompt task type: {task_type}")
    return path.read_text(encoding="utf-8")


def limit_caller_text(caller_text: str) -> str:
    """Bound caller text with an explicit marker; never truncate silently."""
    if len(caller_text) <= MAX_CALLER_TEXT_CHARS:
        return caller_text
    room = MAX_CALLER_TEXT_CHARS - len(CALLER_TRUNCATION_MARK)
    if room <= 0:
        return CALLER_TRUNCATION_MARK
    return caller_text[:room] + CALLER_TRUNCATION_MARK


def compose_context_text(task_type: str, caller_text: str) -> str:
    """Join the registered prompt and bounded caller text for AgentContext.text."""
    body = load_prompt(task_type).rstrip("\n")
    bounded = limit_caller_text(caller_text)
    return f"prompt_version: {PROMPT_VERSION}\n\n{body}\n\n{_CALLER_HEADING}\n{bounded}"
