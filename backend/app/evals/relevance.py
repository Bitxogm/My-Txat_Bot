"""RAG noise and citation metrics of the battery (docs/specs/rag-hybrid.md, Calibración and Citas).

``evals/rag-relevance.yaml`` labels, per question id, the fragments that are relevant (regex on
"<source>/<path>"), or ``none: true`` if it should get none. It is written by hand after reviewing
``rag-search``. Questions without a label count towards the fragments sent and the citations, but
not towards the irrelevant fragments or the missed relevant ones.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from app.evals.citations import parse_citations

if TYPE_CHECKING:
    from app.evals.runner import Result


@dataclass(frozen=True, slots=True)
class Relevance:
    """The label of one question: relevant path regexes, or none expected."""

    relevant: tuple[str, ...] = ()
    none: bool = False


def load_relevance(path: Path) -> dict[str, Relevance]:
    """Read and validate ``rag-relevance.yaml``; a bad regex fails here, before any model call.

    Args:
        path: The labels file.

    Returns:
        The label of each question id (as a string, like ``Question.id``).

    Raises:
        OSError: The file can't be read.
        ValueError: The file doesn't follow the format or a regex doesn't compile.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: se esperaba un mapa de id de pregunta a etiqueta")
    labels: dict[str, Relevance] = {}
    for key, item in raw.items():
        where = f"{path}: pregunta {key}"
        if not isinstance(item, dict) or set(item) - {"relevant", "none"}:
            raise ValueError(f"{where}: se esperaba 'relevant: [regex, ...]' o 'none: true'")
        relevant = item.get("relevant")
        none = item.get("none", False)
        if none is not True and none is not False:
            raise ValueError(f"{where}: 'none' debe ser true")
        if none and relevant is not None:
            raise ValueError(f"{where}: 'relevant' y 'none' a la vez")
        if not none and (
            not isinstance(relevant, list)
            or not relevant
            or not all(isinstance(p, str) for p in relevant)
        ):
            raise ValueError(f"{where}: 'relevant' debe ser una lista de regex no vacía")
        for pattern in relevant or []:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"{where}: regex inválida {pattern!r} ({exc})") from exc
        labels[str(key)] = Relevance(tuple(relevant or ()), bool(none))
    return labels


@dataclass(frozen=True, slots=True)
class QuestionMetrics:
    """The RAG metrics of one answer.

    Attributes:
        sent: Fragments sent with the question.
        irrelevant: Sent fragments that match no ``relevant`` regex (all of them with ``none``);
            None without a label.
        missed: Whether it expected relevant fragments and got none that match; None unless the
            label has ``relevant``.
        cited: Valid citations in order, as ``(n, section)`` (the heading, or the path if empty).
        invalid: Bracketed numbers that were not sent.
    """

    sent: int
    irrelevant: int | None
    missed: bool | None
    cited: tuple[tuple[int, str], ...]
    invalid: tuple[int, ...]


def question_metrics(result: "Result", labels: dict[str, Relevance]) -> QuestionMetrics | None:
    """The RAG metrics of one answer, or None if it ran without RAG."""
    chunks = result.rag_chunks
    if chunks is None:
        return None
    label = labels.get(result.question.id)
    irrelevant: int | None = None
    missed: bool | None = None
    if label is not None:
        hits = [
            c for c in chunks if any(re.search(p, f"{c.source}/{c.path}") for p in label.relevant)
        ]
        irrelevant = len(chunks) - len(hits)
        missed = None if label.none else not hits
    by_n = {c.n: c for c in chunks}
    cited, invalid = parse_citations(result.answer, set(by_n))
    return QuestionMetrics(
        sent=len(chunks),
        irrelevant=irrelevant,
        missed=missed,
        cited=tuple((n, by_n[n].heading or by_n[n].path) for n in cited),
        invalid=tuple(invalid),
    )


@dataclass(frozen=True, slots=True)
class RunMetrics:
    """The RAG metrics of a whole run.

    Attributes:
        sent: Fragments sent.
        irrelevant: Irrelevant fragments, over the labelled questions.
        missed: Labelled questions with ``relevant`` that got no matching fragment.
        labelled: Questions with a label (the others don't count towards the two above).
        unlabelled: Ids of the questions without a label.
        with_fragments: Answers (without error) that received at least one fragment worth
            citing: those whose fragments are all labelled irrelevant don't count, since not
            citing them is right (docs/evals.md, closing of 4.3).
        cited_answers: Those of them with at least one valid citation.
        invalid: Invalid citations in total.
    """

    sent: int
    irrelevant: int
    missed: int
    labelled: int
    unlabelled: tuple[str, ...]
    with_fragments: int
    cited_answers: int
    invalid: int

    @property
    def citation_rate(self) -> float | None:
        """Cited answers over answers with citable fragments; None if none received any."""
        return self.cited_answers / self.with_fragments if self.with_fragments else None


def run_metrics(results: "list[Result]", labels: dict[str, Relevance]) -> RunMetrics | None:
    """The RAG metrics of a run, or None if it ran without RAG."""
    pairs = [(r, m) for r in results if (m := question_metrics(r, labels)) is not None]
    if not pairs:
        return None
    answered = [m for r, m in pairs if not r.error and m.sent and m.irrelevant != m.sent]
    return RunMetrics(
        sent=sum(m.sent for _, m in pairs),
        irrelevant=sum(m.irrelevant or 0 for _, m in pairs),
        missed=sum(1 for _, m in pairs if m.missed),
        labelled=sum(1 for _, m in pairs if m.irrelevant is not None),
        unlabelled=tuple(r.question.id for r, m in pairs if m.irrelevant is None),
        with_fragments=len(answered),
        cited_answers=sum(1 for m in answered if m.cited),
        invalid=sum(len(m.invalid) for _, m in pairs),
    )


def summary_line(metrics: RunMetrics) -> str:
    """The report's one-line RAG summary.

    E.g. "RAG: 31 fragmentos enviados · 12 irrelevantes · 0 relevantes perdidos (15
    preguntas etiquetadas; sin etiqueta: 16, 17) · citas en 5/14 respuestas con fragmentos
    citables (36 %) · 0 citas inválidas".
    """
    rate = metrics.citation_rate
    rate_text = "" if rate is None else f" ({rate:.0%})".replace("%", " %")
    unlabelled = f"; sin etiqueta: {', '.join(metrics.unlabelled)}" if metrics.unlabelled else ""
    return (
        f"RAG: {metrics.sent} fragmentos enviados · {metrics.irrelevant} irrelevantes"
        f" · {metrics.missed} relevantes perdidos ({metrics.labelled} preguntas etiquetadas"
        f"{unlabelled}) · citas en {metrics.cited_answers}/{metrics.with_fragments} respuestas"
        f" con fragmentos citables{rate_text} · {metrics.invalid} citas inválidas"
    )


def question_lines(metrics: QuestionMetrics) -> list[str]:
    """The per-answer lines of the report (fragments, label and citations to review by hand)."""
    if metrics.irrelevant is None:
        label = "irrelevantes: sin etiqueta"
    else:
        label = f"{metrics.irrelevant} irrelevantes"
        if metrics.missed is not None:
            label += f" · relevante perdido: {'sí' if metrics.missed else 'no'}"
    cited = "; ".join(f"[{n}] {section}" for n, section in metrics.cited) or "ninguna"
    invalid = ", ".join(f"[{n}]" for n in metrics.invalid) or "ninguna"
    return [
        f"- {metrics.sent} enviados · {label}",
        f"- Citas: {cited}",
        f"- Citas inválidas: {invalid}",
    ]


def metrics_to_json(metrics: QuestionMetrics | RunMetrics | None) -> dict[str, Any] | None:
    """The metrics as saved in the run's JSON (informative: --recheck recomputes them)."""
    if metrics is None:
        return None
    if isinstance(metrics, RunMetrics):
        return {
            "sent": metrics.sent,
            "irrelevant": metrics.irrelevant,
            "missed": metrics.missed,
            "labelled": metrics.labelled,
            "unlabelled": list(metrics.unlabelled),
            "with_fragments": metrics.with_fragments,
            "cited_answers": metrics.cited_answers,
            "citation_rate": metrics.citation_rate,
            "invalid": metrics.invalid,
        }
    return {
        "sent": metrics.sent,
        "irrelevant": metrics.irrelevant,
        "missed": metrics.missed,
        "cited": [{"n": n, "section": s} for n, s in metrics.cited],
        "invalid": list(metrics.invalid),
    }
