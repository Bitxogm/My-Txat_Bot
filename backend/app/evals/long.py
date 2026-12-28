"""The battery of long conversations: does the model still know what was said at the beginning,
with the history summary and without it? (docs/specs/history-summary.md, "Medición").

The conversations are fixed (evals/long-conversations.yaml) and go through the same storage,
background summariser and history fitting as the chat, on a database in memory.
"""

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from typing import Any
from uuid import uuid4

import yaml

from app.adapters.sqlite.attachments import SqliteAttachmentRepository
from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.database import connect
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.adapters.sqlite.summaries import SqliteSummaryRepository
from app.adapters.sqlite.users import SqliteUserRepository
from app.api.generation import context_for
from app.core.config import Settings
from app.core.errors import AppError
from app.domain.chat import ChatMessage
from app.domain.context import FittedHistory, Turn, fit_history
from app.domain.history_summary import SummaryPart, format_parts, to_parts
from app.domain.personality import GenerationParams
from app.domain.prompts import compose_system_prompt
from app.domain.summary_prompt import SUMMARY_PROMPT_VERSION
from app.evals.checks import Question, parse_question
from app.evals.runner import Result, graded, resolve_personality
from app.history.summaries import HistorySummaries
from app.history.summarizer import HistorySummarizer, SummaryJob
from app.ports.llm import LLMProvider
from app.rag.visibility import EffectiveVisibility

# The window the conversations are written for: they must not fit in it.
NUM_CTX = 8192
_BLOCK = re.compile(r"<resumen>\n.*?\n</resumen>", re.DOTALL)  # not its name in the note
COLD_READS = 3


@dataclass(frozen=True, slots=True)
class LongConversation:
    """A conversation and the question asked at its end.

    Attributes:
        question: The question, with its checks.
        turns: The fixed exchanges (user, assistant), oldest first.
        evidence: Regex of what is asked for.
        fits: The control one: it fits whole, so no summary may be used.
    """

    question: Question
    turns: tuple[tuple[str, str], ...]
    evidence: str
    fits: bool


@dataclass(frozen=True, slots=True)
class LongResult:
    """What came out of one conversation.

    Attributes:
        conversation: The conversation.
        invalid: Why it doesn't measure anything, or None.
        passes: The graded answers.
        cold_read: Seconds to read the prompt and write 5 tokens with none of it cached in
            Ollama (median of ``COLD_READS``). The answers don't tell: they reuse what they have
            in common with the request before, which differs with summaries and without them.
        parts: The texts of the summary it was sent.
        part_seconds: What each background job took, only those that wrote something.
    """

    conversation: LongConversation
    invalid: str | None
    passes: tuple[Result, ...]
    cold_read: float | None
    parts: tuple[str, ...]
    part_seconds: tuple[float, ...]


def load_conversations(path: Path) -> list[LongConversation]:
    """Read and validate the battery.

    Args:
        path: The YAML file.

    Returns:
        The conversations, with their filler turns in place.

    Raises:
        ValueError: The file is malformed.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("conversations"), list):
        raise ValueError(f"{path}: se esperaban 'filler' y 'conversations'")
    filler = [_exchange(path, turn) for turn in raw.get("filler") or []]
    result: list[LongConversation] = []
    for item in raw["conversations"]:
        question = parse_question(path, item)
        turns: list[tuple[str, str]] = []
        used = 0
        for turn in item.get("turns") or []:
            count = turn.get("filler") if isinstance(turn, dict) else None
            if count is None:
                turns.append(_exchange(path, turn))
                continue
            if used + count > len(filler):
                raise ValueError(f"{path}: {question.id}: no hay tantos turnos de relleno")
            turns += filler[used : used + count]
            used += count
        re.compile(item["evidence"])
        result.append(
            LongConversation(question, tuple(turns), item["evidence"], bool(item.get("fits")))
        )
    return result


def _exchange(path: Path, raw: Any) -> tuple[str, str]:
    if not isinstance(raw, dict) or not raw.get("user") or not raw.get("assistant"):
        raise ValueError(f"{path}: cada turno necesita user y assistant")
    return str(raw["user"]).strip(), str(raw["assistant"]).strip()


def invalid_reason(
    conversation: LongConversation, fitted: FittedHistory, summary: bool
) -> str | None:
    """Why the request doesn't measure what the conversation is for.

    Args:
        conversation: The conversation.
        fitted: What is sent.
        summary: Whether the summaries are on.

    Returns:
        The reason, or None if it is valid.
    """
    sent = "\n".join(m.content for m in fitted.messages[1:-1])
    whole = re.search(conversation.evidence, _BLOCK.sub("", sent)) is not None
    if conversation.fits:
        if fitted.summarized_turns or fitted.dropped_turns or not whole:
            return "no cabe entera"
        return None
    if whole:
        return "el dato llega con su mensaje original"
    if summary and not fitted.summarized_turns:
        return "no se ha usado ningún resumen"
    return None


async def run_conversation(
    llm: LLMProvider,
    model: str,
    conversation: LongConversation,
    settings: Settings,
    *,
    summary: bool,
    passes: int,
    personality: str | None = None,
    memory: str = "",
) -> LongResult:
    """Replay a conversation, write its summaries as the chat would, and ask its question.

    Args:
        llm: The provider.
        model: A local model.
        conversation: The conversation.
        settings: Configuration, with ``NUM_CTX`` as the window.
        summary: Whether to write and send summaries.
        passes: How many times to ask.
        personality: A built-in personality.
        memory: The fixed memory block of the battery.

    Returns:
        The graded answers and what they were asked with.
    """
    _, fields = resolve_personality(personality)
    system_prompt = compose_system_prompt(fields.system_prompt, memory=memory)
    budget, params = context_for(model, fields.params, settings)
    db = await connect(":memory:")
    try:
        # Only in memory, and nobody signs in with it: the hashes aren't used.
        user = await SqliteUserRepository(db).create("eval", "-", "-")
        if user is None:  # pragma: no cover - the database is empty
            raise RuntimeError("could not create the user of the battery")
        repo = SqliteConversationRepository(db, user.id)
        attachments = SqliteAttachmentRepository(db, user.id)
        feedback = SqliteFeedbackRepository(db, user.id)
        summaries = HistorySummaries(SqliteSummaryRepository(db), repo, attachments)
        summarizer = HistorySummarizer(settings, llm, repo, attachments, feedback, summaries)
        chat = await repo.create(conversation.question.id, model)
        history: list[Turn] = []
        seconds: list[float] = []
        parts: list[SummaryPart] = []

        async def read_parts() -> list[SummaryPart]:
            messages = await repo.messages(chat.id)
            valid = await summaries.valid(
                chat.id, messages, EffectiveVisibility(settings, feedback), SUMMARY_PROMPT_VERSION
            )
            return to_parts(valid, [m.id for m in messages])

        for user, assistant in conversation.turns:
            fitted = fit_history(system_prompt, history, Turn("user", user), budget, parts)
            await repo.add_message(chat.id, "user", user, "done")
            await repo.add_message(chat.id, "assistant", assistant, "done")
            history += [Turn("user", user), Turn("assistant", assistant)]
            if not summary:
                continue
            started = time.perf_counter()
            summarizer.schedule(SummaryJob(chat.id, model, params, budget, fitted.history_room))
            await summarizer.wait()
            now = await read_parts()
            if now != parts:
                seconds.append(time.perf_counter() - started)
            parts = now
        await summarizer.close()
    finally:
        await db.close()
    question = conversation.question
    fitted = fit_history(system_prompt, history, Turn("user", question.question), budget, parts)
    invalid = invalid_reason(conversation, fitted, summary)
    answers: list[Result] = []
    for _ in range(0 if invalid else passes):
        started = time.perf_counter()
        text, error = "", None
        try:
            async for chunk in llm.stream_chat(model, fitted.messages, params):
                text += chunk
        except AppError as exc:
            error = exc.code
        elapsed = time.perf_counter() - started
        answers.append(graded(question, fields.name, text, elapsed, error))
    cold = [
        await _cold_read(llm, model, fitted.messages, params)
        for _ in range(COLD_READS if answers else 0)
    ]
    return LongResult(
        conversation,
        invalid,
        tuple(answers),
        median(cold) if cold else None,
        _sent_blocks(fitted.messages) or tuple(format_parts(parts, 100_000)),
        tuple(seconds),
    )


async def _cold_read(
    llm: LLMProvider, model: str, messages: Sequence[ChatMessage], params: GenerationParams
) -> float:
    # A different first line each time: nothing of the prompt can come from the cache.
    system = replace(messages[0], content=f"{uuid4().hex}\n{messages[0].content}")
    started = time.perf_counter()
    async for _ in llm.stream_chat(model, [system, *messages[1:]], replace(params, max_tokens=5)):
        pass
    return time.perf_counter() - started


def _sent_blocks(messages: Sequence[ChatMessage]) -> tuple[str, ...]:
    return tuple(block for m in messages for block in _BLOCK.findall(m.content))


def render_long_report(
    model: str, summary: bool, results: Sequence[LongResult], at: datetime, base_version: str
) -> str:
    """The Markdown report of a run.

    Args:
        model: The model.
        summary: Whether the summaries were on.
        results: One per conversation.
        at: When it ran.
        base_version: Fingerprint of the base prompt.

    Returns:
        The report.
    """
    passes = [p for r in results for p in r.passes]
    right = sum(p.status != "FALLO" for p in passes)
    lines = [
        f"# Conversaciones largas · {model} · resumen {'on' if summary else 'off'}",
        "",
        f"{at:%Y-%m-%d %H:%M} · {right}/{len(passes)} respuestas correctas · contexto {NUM_CTX}"
        f" · capa base {base_version} · prompt de resumir {SUMMARY_PROMPT_VERSION}",
        "",
        "| Id | Tipo | Correctas | Motivos | Lectura en frío (s) | Tramos (s) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        question = r.conversation.question
        ok = sum(p.status != "FALLO" for p in r.passes)
        reasons = sorted({why for p in r.passes for why in ([p.error] if p.error else p.reasons)})
        why = r.invalid or "; ".join(reasons)
        lines.append(
            f"| {question.id} | {question.kind or ''}"
            f" | {'no válida' if r.invalid else f'{ok}/{len(r.passes)}'}"
            f" | {why.replace('|', chr(92) + '|')}"
            f" | {'' if r.cold_read is None else f'{r.cold_read:.2f}'}"
            f" | {' · '.join(f'{s:.1f}' for s in r.part_seconds)} |"
        )
    cold = [r.cold_read for r in results if r.cold_read is not None and not r.conversation.fits]
    if cold:
        lines += ["", f"Lectura en frío: {mean(cold):.2f} s de media (sin la L8)."]
    for r in results:
        question = r.conversation.question
        lines += ["", f"## {question.id}", "", f"> {question.question}", ""]
        if question.manual:
            lines += [f"**Revisar a mano:** {question.manual}", ""]
        for part in r.parts:
            lines += ["~~~text", part, "~~~", ""]
        for number, p in enumerate(r.passes, start=1):
            lines += [f"**Pasada {number} · {p.status}**", "", p.answer or f"({p.error})", ""]
    return "\n".join(lines) + "\n"
