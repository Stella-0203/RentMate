"""Versioned prompt files for the four current agent tasks.

Loading is limited to the registered task types. This module does not call a
model, read materials, or touch the database.
"""

from pathlib import Path

PROMPT_VERSION = "agent4.2"

_CALLER_HEADING = "【调用方输入】"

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


def compose_context_text(task_type: str, caller_text: str) -> str:
    """Join the registered prompt and caller text for AgentContext.text."""
    body = load_prompt(task_type).rstrip("\n")
    return f"prompt_version: {PROMPT_VERSION}\n\n{body}\n\n{_CALLER_HEADING}\n{caller_text}"
