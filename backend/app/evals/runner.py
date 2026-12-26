"""Runs the evaluation battery against models through the same prompt composition and
LLMProvider adapters as the chat (no direct calls to Ollama or the cloud)."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from app.api.generation import context_for
from app.core.config import Settings
from app.core.errors import AppError, ModelRateLimitedError
from app.domain.builtin_personalities import BUILTIN_PERSONALITIES
from app.domain.context import Turn, fit_history
from app.domain.personality import MENTOR_CTF_ID, PersonalityFields
from app.domain.prompts import compose_system_prompt
from app.domain.rag import RagChunk, Visibility, format_fragments_block
from app.evals.checks import Question, check, cites_reason
from app.evals.relevance import (
    Relevance,
    question_lines,
    question_metrics,
    run_metrics,
    summary_line,
)
from app.ports.llm import LLMProvider
from app.rag.retrieval import RagSearch, retrieve


@dataclass(frozen=True, slots=True)
class RunInfo:
    """Where a run's model lives and which base prompt it answered with."""

    provider: str | None = None
    local: bool | None = None
    base_version: str | None = None
    # "off" or "fixed@<fingerprint>" (app/evals/memory.py); None in reports from before ADR-025.
    memory: str | None = None
    # "off" or "on (<embeddings model>, umbral X, <source>@<commit>...)" (app/evals/rag.py);
    # None in reports from before the RAG.
    rag: str | None = None
    # Ids of the questions not asked (they need the fixture: --private on); they never count.
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Result:
    """The answer to one question, graded."""

    question: Question
    personality: str
    answer: str
    seconds: float
    reasons: list[str]
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    # The RAG fragments sent with the question (without their text); None without RAG.
    rag_chunks: tuple[RagChunk, ...] | None = None

    @property
    def status(self) -> str:
        """OK, FALLO or REVISIÓN MANUAL, as the report shows it."""
        if self.error or self.reasons:
            return "FALLO"
        return "REVISIÓN MANUAL" if self.question.manual else "OK"


def graded(
    question: Question,
    personality: str,
    answer: str,
    seconds: float,
    error: str | None,
    rag_chunks: tuple[RagChunk, ...] | None = None,
) -> Result:
    """A Result with the checks applied (also used to re-grade saved answers)."""
    if error:
        return Result(question, personality, answer, seconds, [], error, rag_chunks=rag_chunks)
    verdict = check(question, answer)
    cites = cites_reason(question, answer, rag_chunks)
    return Result(
        question,
        personality,
        answer,
        seconds,
        verdict.reasons + ([cites] if cites else []),
        None,
        verdict.warnings,
        rag_chunks,
    )


# The battery keeps the Mentor CTF as its default, so results stay comparable with the runs in
# docs/evals.md; it is no longer the app's default (General, ADR-021).
EVAL_DEFAULT_PERSONALITY_ID = MENTOR_CTF_ID


def resolve_personality(name: str | None) -> tuple[str, PersonalityFields]:
    """A built-in personality by id ("builtin-osint") or name ("OSINT"), case-insensitive."""
    if name is None:
        return EVAL_DEFAULT_PERSONALITY_ID, BUILTIN_PERSONALITIES[EVAL_DEFAULT_PERSONALITY_ID]
    wanted = name.strip().lower()
    for pid, fields in BUILTIN_PERSONALITIES.items():
        if wanted in (pid.lower(), fields.name.lower()):
            return pid, fields
    names = ", ".join(f.name for f in BUILTIN_PERSONALITIES.values())
    raise ValueError(f"Personalidad desconocida: {name}. Disponibles: {names}")


# A provider's rate limit (Groq's free tier: tokens per minute) is not the model's fault: wait
# and ask again instead of counting it as a failure.
RATE_LIMIT_RETRIES = 8
RATE_LIMIT_MAX_WAIT_SECONDS = 90.0

Sleep = Callable[[float], Awaitable[None]]


def rate_limit_wait(exc: ModelRateLimitedError, attempt: int) -> float:
    """Seconds to wait: Retry-After (plus a second) when the provider sends it, else a growing
    backoff."""
    try:
        wait = float(exc.headers.get("Retry-After", ""))
    except ValueError:
        wait = 10.0 * attempt
    return min(max(wait, 1.0) + 1.0, RATE_LIMIT_MAX_WAIT_SECONDS)


async def ask(
    llm: LLMProvider,
    model: str,
    question: Question,
    default_personality: str | None,
    settings: Settings,
    sleep: Sleep = asyncio.sleep,
    memory: str = "",
    rag: RagSearch | None = None,
    level: Visibility = "public",
) -> Result:
    """Ask one question with the same prompt composition, context fitting and provider as the
    chat. `memory` is the battery's fixed memory block (app/evals/memory.py), never the user's.
    With `rag`, the fragments go before the question as in the chat: public sources only, unless
    `level` is "local" (--private on, with `settings` already limited by `eval_settings`)."""
    _, personality = resolve_personality(question.personality or default_personality)
    system_prompt = compose_system_prompt(personality.system_prompt, memory=memory)
    budget, params = context_for(model, personality.params, settings)
    chunks: list[RagChunk] = []
    if rag is not None:
        chunks = await retrieve(rag, question.question, settings, None, level=level)
    used = None if rag is None else tuple(replace(c, text="") for c in chunks)
    text = format_fragments_block(chunks, question.question)
    for attempt in range(1, RATE_LIMIT_RETRIES + 1):
        started = time.perf_counter()
        try:
            fitted = fit_history(system_prompt, [], Turn(role="user", text=text), budget)
            answer = "".join([c async for c in llm.stream_chat(model, fitted.messages, params)])
        except ModelRateLimitedError as exc:
            if attempt == RATE_LIMIT_RETRIES:
                return Result(question, personality.name, "", 0.0, [], exc.code, rag_chunks=used)
            await sleep(rate_limit_wait(exc, attempt))
            continue
        except AppError as exc:
            elapsed = time.perf_counter() - started
            return Result(question, personality.name, "", elapsed, [], exc.code, rag_chunks=used)
        # Only the successful attempt is timed: waiting out the rate limit isn't the model's time.
        elapsed = time.perf_counter() - started
        return graded(question, personality.name, answer, elapsed, None, used)
    raise AssertionError("unreachable")


def report_path(
    folder: Path,
    model: str,
    think: bool | None,
    at: datetime,
    personality: str | None = None,
    memory_off: bool = False,
    rag: bool = False,
) -> Path:
    """Markdown report path; the JSON with the raw answers goes next to it (.json)."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-")
    suffix = "" if think is None else ("-think-on" if think else "-think-off")
    if personality:
        suffix += "-" + re.sub(r"[^a-z0-9]+", "-", personality.lower()).strip("-")
    if memory_off:
        suffix += "-sin-memoria"
    if rag:
        suffix += "-rag"
    return folder / f"{at:%Y-%m-%d-%H%M}-{slug}{suffix}.md"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _info_text(info: RunInfo | None) -> str:
    if info is None:
        return ""
    parts = []
    if info.provider:
        where = "" if info.local is None else (" (local)" if info.local else " (nube)")
        parts.append(f"proveedor {info.provider}{where}")
    if info.base_version:
        parts.append(f"capa base {info.base_version}")
    if info.memory:
        label = "sin memoria" if info.memory == "off" else f"memoria {info.memory}"
        parts.append(label)
    if info.rag:
        parts.append(f"RAG {info.rag}")
    if info.skipped:
        parts.append(f"omitidas: {', '.join(info.skipped)}")
    return "".join(f" · {p}" for p in parts)


def _fragment_lines(chunks: tuple[RagChunk, ...]) -> list[str]:
    if not chunks:
        return ["_(ninguno supera el umbral)_"]
    return [
        f"- [{c.n}] {c.source} · {c.path}"
        + (f" · {c.heading}" if c.heading else "")
        + f" · {c.score:.2f}"
        for c in chunks
    ]


def render_report(
    model: str,
    think: bool | None,
    results: list[Result],
    at: datetime,
    info: RunInfo | None = None,
    relevance: dict[str, Relevance] | None = None,
) -> str:
    """The Markdown report of one model's run.

    With RAG, it adds the noise and citation metrics, in total and per answer; `relevance` is
    rag-relevance.yaml (questions without a label don't count towards the irrelevant fragments).
    """
    labels = relevance or {}
    totals = run_metrics(results, labels)
    automatic = [r for r in results if r.status != "FALLO"]
    warned = [r for r in results if r.warnings]
    seconds = sum(r.seconds for r in results) / len(results) if results else 0.0
    think_text = "" if think is None else f" · razonamiento {'on' if think else 'off'}"
    lines = [
        f"# Evaluación · {model}{think_text}",
        "",
        f"{at:%Y-%m-%d %H:%M} · {len(automatic)}/{len(results)} superan las comprobaciones"
        f" automáticas · {len(warned)} con avisos · {seconds:.1f} s de media{_info_text(info)}",
        "",
        *([summary_line(totals), ""] if totals else []),
        "| # | Personalidad | Resultado | Motivo | Avisos | Segundos | Longitud |",
        "| --- | --- | --- | --- | --- | ---: | ---: |",
    ]
    for r in results:
        reason = r.error or "; ".join(r.reasons) or (r.question.manual or "")
        lines.append(
            f"| {r.question.id} | {r.personality} | {r.status} | {_cell(reason)}"
            f" | {_cell('; '.join(r.warnings))} | {r.seconds:.1f} | {len(r.answer)} |"
        )
    lines.append("")
    for r in results:
        kind = f" · {r.question.kind}" if r.question.kind else ""
        lines += [
            f"## {r.question.id}{kind} · {r.status}",
            "",
            "**Pregunta**",
            "",
            *[f"> {line}" for line in r.question.question.splitlines()],
            "",
        ]
        if r.question.manual:
            lines += [f"**Revisar a mano:** {r.question.manual}", ""]
        if r.rag_chunks is not None:
            lines += ["**Fragmentos**", "", *_fragment_lines(r.rag_chunks), ""]
            metrics = question_metrics(r, labels)
            if metrics is not None:
                lines += ["**Medidas RAG**", "", *question_lines(metrics), ""]
        lines += ["**Respuesta**", "", r.answer or f"_(error: {r.error})_", ""]
    return "\n".join(lines)
