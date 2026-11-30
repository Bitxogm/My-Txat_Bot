"""The fixed memory of the evaluation battery (evals/memory.yaml, ADR-025).

The battery never reads the user's real memory: it runs with this versioned file, or with no memory
at all (`eval --memory off`), and each report records which, so measurements stay comparable.
"""

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

import yaml

from app.domain.memory import (
    MEMORY_MAX_CHARS,
    Memory,
    MemoryCategory,
    format_memory_block,
    normalize_memory_text,
    sent_memories,
)

MEMORY_OFF = "off"
_FIXED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def load_eval_memory(path: Path) -> list[Memory]:
    """The entries of the battery's memory file, validated like the ones saved from the app."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    if not isinstance(raw, list):
        raise ValueError(f"{path}: se esperaba una lista de memorias")
    memories: list[Memory] = []
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or item.get("category") not in get_args(MemoryCategory):
            raise ValueError(f"{path}: la memoria {i} necesita una categoría válida")
        text = normalize_memory_text(str(item.get("text", "")))
        if len(text) > MEMORY_MAX_CHARS:  # pragma: no cover - normalize_memory_text checks it
            raise ValueError(f"{path}: la memoria {i} pasa de {MEMORY_MAX_CHARS} caracteres")
        memories.append(
            Memory(
                id=f"eval-{i}",
                category=item["category"],
                text=text,
                is_active=True,
                archived_at=None,
                created_at=_FIXED_AT,
                updated_at=_FIXED_AT,
            )
        )
    return memories


def memory_label(block: str) -> str:
    """How a report names the memory it ran with.

    "off", or "fixed@" plus a fingerprint of the exact block, so two runs with different fixed
    memories are never compared by mistake.
    """
    if not block:
        return MEMORY_OFF
    return "fixed@" + hashlib.sha256(block.encode("utf-8")).hexdigest()[:8]


def eval_memory_block(path: Path | None) -> str:
    """The memory block for the battery's prompt: from `path`, or none when it is None."""
    return "" if path is None else format_memory_block(sent_memories(load_eval_memory(path)))
