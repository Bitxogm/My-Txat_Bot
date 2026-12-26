"""Saved evaluation runs: the raw answers as JSON next to each Markdown report, so they can be
re-graded (`app.cli eval --recheck`) when the checks change, without asking the model again.

Reports written before the JSON existed are read back from their Markdown.
"""

import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any

from app.domain.rag import RagChunk
from app.evals.checks import Question
from app.evals.relevance import Relevance, metrics_to_json, question_metrics, run_metrics
from app.evals.runner import Result, RunInfo, graded


@dataclass(frozen=True, slots=True)
class SavedAnswer:
    """One saved answer of a run."""

    id: str
    personality: str
    answer: str
    seconds: float
    error: str | None
    rag_chunks: tuple[RagChunk, ...] | None = None


_CHUNK_FIELDS = [f.name for f in fields(RagChunk) if f.name != "text"]


def _chunks_to_json(chunks: tuple[RagChunk, ...] | None) -> list[dict[str, Any]] | None:
    if chunks is None:
        return None
    return [{k: v for k, v in asdict(c).items() if k != "text"} for c in chunks]


def _chunks_from_json(value: Any) -> tuple[RagChunk, ...] | None:
    if value is None:
        return None
    return tuple(RagChunk(**{k: c[k] for k in _CHUNK_FIELDS}) for c in value)


@dataclass(frozen=True, slots=True)
class SavedRun:
    """A saved run: the model, its answers and where it ran."""

    model: str
    think: bool | None
    at: datetime
    answers: list[SavedAnswer]
    info: RunInfo | None = None


def run_to_json(
    model: str,
    think: bool | None,
    at: datetime,
    results: list[Result],
    info: RunInfo | None = None,
    relevance: dict[str, Relevance] | None = None,
) -> str:
    """The JSON saved next to a report, with the raw answers (for --recheck) and, with RAG, the
    metrics of the report (informative: --recheck recomputes them from the fragments)."""
    labels = relevance or {}
    return json.dumps(
        {
            "model": model,
            "think": think,
            "at": at.isoformat(timespec="minutes"),
            "provider": info.provider if info else None,
            "local": info.local if info else None,
            "base_version": info.base_version if info else None,
            "memory": info.memory if info else None,
            "rag": info.rag if info else None,
            "skipped": list(info.skipped) if info else [],
            "rag_metrics": metrics_to_json(run_metrics(results, labels)),
            "answers": [
                {
                    "id": r.question.id,
                    "personality": r.personality,
                    "answer": r.answer,
                    "seconds": round(r.seconds, 2),
                    "error": r.error,
                    "rag_chunks": _chunks_to_json(r.rag_chunks),
                    "rag_metrics": metrics_to_json(question_metrics(r, labels)),
                }
                for r in results
            ],
        },
        ensure_ascii=False,
        indent=2,
    )


def run_from_json(text: str) -> SavedRun:
    """Read the JSON saved by run_to_json."""
    data = json.loads(text)
    return SavedRun(
        model=str(data["model"]),
        think=data.get("think"),
        at=datetime.fromisoformat(data["at"]),
        info=RunInfo(
            provider=data.get("provider"),
            local=data.get("local"),
            base_version=data.get("base_version"),
            memory=data.get("memory"),
            rag=data.get("rag"),
            skipped=tuple(str(i) for i in data.get("skipped") or ()),
        ),
        answers=[
            SavedAnswer(
                id=str(a["id"]),
                personality=str(a["personality"]),
                answer=str(a["answer"]),
                seconds=float(a["seconds"]),
                error=a.get("error"),
                rag_chunks=_chunks_from_json(a.get("rag_chunks")),
            )
            for a in data["answers"]
        ],
    )


_TITLE = re.compile(r"^# Evaluación · (?P<model>.+?)(?: · razonamiento (?P<think>on|off))?$")
_WHEN = re.compile(r"^(?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}) · ")
_ROW = re.compile(
    r"^\| (?P<id>[^|]+?) \| (?P<personality>[^|]+?) \| [^|]+ \|.*\| (?P<s>[0-9.]+) \| \d+ \|$"
)
_SECTION = re.compile(r"^## (?P<id>\S+)(?: · [^·]+?)? · (?:OK|FALLO|REVISIÓN MANUAL)$")
_ERROR = re.compile(r"^_\(error: (?P<code>[A-Z_]+)\)_$")


def run_from_markdown(text: str) -> SavedRun:
    """Reads a report written before the JSON existed. Answers are taken verbatim between their
    "**Respuesta**" line and the next question's heading."""
    lines = text.split("\n")
    title = _TITLE.match(lines[0])
    when = _WHEN.match(lines[2]) if len(lines) > 2 else None
    if not title or not when:
        raise ValueError("No parece un informe de la batería de evaluación")
    think = title.group("think")
    rows = {m.group("id"): m for m in map(_ROW.match, lines) if m}

    answers: list[SavedAnswer] = []
    current: str | None = None
    body: list[str] = []
    in_answer = False

    def close() -> None:
        if current is None:
            return
        while body and not body[-1].strip():
            body.pop()
        answer = "\n".join(body)
        error = _ERROR.match(answer)
        row = rows.get(current)
        answers.append(
            SavedAnswer(
                id=current,
                personality=row.group("personality") if row else "",
                answer="" if error else answer,
                seconds=float(row.group("s")) if row else 0.0,
                error=error.group("code") if error else None,
            )
        )

    for line in lines:
        section = _SECTION.match(line)
        if section:
            close()
            current, body, in_answer = section.group("id"), [], False
        elif current is not None and not in_answer and line == "**Respuesta**":
            in_answer, body = True, []
        elif in_answer:
            if not body and not line.strip():
                continue  # the blank line after "**Respuesta**"
            body.append(line)
    close()
    return SavedRun(
        model=title.group("model"),
        think=None if think is None else think == "on",
        at=datetime.strptime(when.group("at"), "%Y-%m-%d %H:%M"),
        answers=answers,
    )


def load_run(path: Path) -> tuple[SavedRun, str]:
    """A saved run from a report (.md or .json) and where it came from ("json" or "markdown")."""
    json_path = path.with_suffix(".json")
    if json_path.exists():
        return run_from_json(json_path.read_text(encoding="utf-8")), "json"
    return run_from_markdown(path.with_suffix(".md").read_text(encoding="utf-8")), "markdown"


def regrade(run: SavedRun, questions: list[Question]) -> tuple[list[Result], list[str]]:
    """The saved answers graded with the current checks, and the ids no longer in the battery."""
    by_id = {q.id: q for q in questions}
    results: list[Result] = []
    missing: list[str] = []
    for saved in run.answers:
        question = by_id.get(saved.id)
        if question is None:
            missing.append(saved.id)
            continue
        results.append(
            graded(
                question,
                saved.personality,
                saved.answer,
                saved.seconds,
                saved.error,
                saved.rag_chunks,
            )
        )
    return results, missing
