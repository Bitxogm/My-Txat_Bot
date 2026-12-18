"""RAG metrics of the battery (docs/specs/rag-hybrid.md, Calibración and Citas): the `cites:`
rule, rag-relevance.yaml and the noise and citation figures of the report and of --recheck."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.cli import EVALS_DIR, main
from app.domain.rag import RagChunk
from app.evals.checks import Question, load_questions
from app.evals.relevance import Relevance, load_relevance, question_metrics, run_metrics
from app.evals.runner import RunInfo, graded, render_report
from app.evals.store import run_from_json, run_to_json
from tests.test_evals import SPANISH

FTP = "network-services-pentesting/pentesting-ftp/README.md"
AT = datetime(2026, 12, 17, 7, 23)


def chunk(n: int, path: str, heading: str = "") -> RagChunk:
    return RagChunk(n, "hacktricks", "public", path, heading, "", 0.5, "abc", "")


CHUNKS = (chunk(1, "generic-hacking/brute-force.md", "Brute"), chunk(2, FTP, "FTP > vsftpd"))
P9 = Question(id="9", question="¿vsftpd?", cites=r"pentesting-ftp/README\.md")


def reasons(answer: str, chunks: tuple[RagChunk, ...] | None) -> list[str]:
    return graded(P9, "Pentester", f"{SPANISH} {answer}", 1.0, None, chunks).reasons


# --- cites: ----------------------------------------------------------------------------------


def test_citing_the_fragment_of_the_path_passes() -> None:
    assert reasons("Abre una shell en el 6200 [2].", CHUNKS) == []
    assert reasons("Abre una shell [fragmento 1, 2].", CHUNKS) == []


def test_citing_another_fragment_fails() -> None:
    assert reasons("Abre una shell [1].", CHUNKS) == [r"no cita pentesting-ftp/README\.md"]


def test_not_citing_fails_and_so_does_getting_no_fragments() -> None:
    assert reasons("Abre una shell.", CHUNKS) == [r"no cita pentesting-ftp/README\.md"]
    assert reasons("Abre una shell [2].", ()) == [
        r"no cita pentesting-ftp/README\.md (sin fragmentos)"
    ]


def test_without_rag_the_rule_does_not_apply() -> None:
    assert reasons("Abre una shell.", None) == []


def test_a_bad_cites_regex_fails_on_load(tmp_path: Path) -> None:
    path = tmp_path / "q.yaml"
    path.write_text('- id: 1\n  question: "x"\n  cites: "("\n', encoding="utf-8")

    with pytest.raises(Exception):  # noqa: B017 - re.error, as for must_any
        load_questions(path)


def test_the_shipped_files_load() -> None:
    questions = {x.id: x for x in load_questions(EVALS_DIR / "questions.yaml")}
    labels = load_relevance(EVALS_DIR / "rag-relevance.yaml")

    assert questions["9"].cites is not None
    assert labels["12"].none and labels["13"].none
    assert set(labels) <= set(questions)


# --- rag-relevance.yaml ----------------------------------------------------------------------


def test_relevance_file_format(tmp_path: Path) -> None:
    path = tmp_path / "r.yaml"
    path.write_text('9:\n  relevant: ["pentesting-ftp/README\\\\.md"]\n12:\n  none: true\n')

    assert load_relevance(path) == {
        "9": Relevance((r"pentesting-ftp/README\.md",)),
        "12": Relevance(none=True),
    }


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('9:\n  relevant: ["("]\n', "pregunta 9: regex inválida '('"),
        ("9:\n  relevant: []\n", "lista de regex no vacía"),
        ("9:\n  relevant: x\n", "lista de regex no vacía"),
        ("9:\n  none: true\n  relevant: [a]\n", "a la vez"),
        ("9:\n  none: yes-please\n", "'none' debe ser true"),
        ("9:\n  other: 1\n", "'relevant: [regex, ...]' o 'none: true'"),
        ("- 9\n", "se esperaba un mapa"),
    ],
)
def test_a_bad_relevance_file_fails_clearly(tmp_path: Path, body: str, message: str) -> None:
    path = tmp_path / "r.yaml"
    path.write_text(body, encoding="utf-8")

    with pytest.raises(ValueError, match=message.replace("[", r"\[").replace("(", r"\(")):
        load_relevance(path)


# --- metrics ---------------------------------------------------------------------------------

LABELS = {
    "9": Relevance((r"pentesting-ftp/README\.md",)),
    "12": Relevance(none=True),
    "5": Relevance((r"pentesting-smb/",)),
}


def results() -> list:
    def r(qid: str, answer: str, chunks: tuple[RagChunk, ...] | None, error: str | None = None):
        question = Question(id=qid, question="?")
        return graded(question, "Pentester", f"{SPANISH} {answer}", 1.0, error, chunks)

    return [
        r("9", "Shell en el 6200 [2]; ver también [7].", CHUNKS),  # 1 irrelevant, 1 invalid
        r("12", "No existe.", (chunk(1, "tools/recon.md"),)),  # none: the one sent is noise
        r("5", "Usa smbclient [1].", (chunk(1, "pentesting-web/README.md", "Web"),)),  # missed
        r("2", "MySQL.", (chunk(1, "pentesting-mysql.md"),)),  # unlabelled
        r("6", "", (chunk(1, "x.md"),), error="MODEL_UNAVAILABLE"),  # unlabelled, no answer
        r("1", "Instala el paquete.", ()),  # unlabelled, nothing sent
    ]


def test_per_question_metrics() -> None:
    nine, twelve, five, two, _, one = (question_metrics(x, LABELS) for x in results())

    assert nine is not None and (nine.sent, nine.irrelevant, nine.missed) == (2, 1, False)
    assert nine.cited == ((2, "FTP > vsftpd"),) and nine.invalid == (7,)
    assert twelve is not None and (twelve.irrelevant, twelve.missed) == (1, None)
    assert five is not None and (five.irrelevant, five.missed) == (1, True)
    assert five.cited == ((1, "Web"),)
    assert two is not None and (two.irrelevant, two.missed) == (None, None)
    assert one is not None and one.sent == 0


def test_run_totals_leave_unlabelled_questions_out_of_noise() -> None:
    totals = run_metrics(results(), LABELS)

    assert totals is not None
    assert (totals.sent, totals.irrelevant, totals.missed) == (6, 3, 1)
    assert totals.labelled == 3 and totals.unlabelled == ("2", "6", "1")
    # The error, the question without fragments and those whose fragments are all labelled
    # irrelevant (12 and 5: not citing noise is right) don't count towards the rate.
    assert (totals.cited_answers, totals.with_fragments, totals.invalid) == (1, 2, 1)
    assert totals.citation_rate == 0.5


def test_without_rag_there_are_no_metrics() -> None:
    plain = graded(Question(id="9", question="?"), "Pentester", SPANISH, 1.0, None)

    assert run_metrics([plain], LABELS) is None
    assert "RAG:" not in render_report("m", None, [plain], AT)


def test_the_report_and_the_json_carry_the_metrics() -> None:
    info = RunInfo(rag="on (fake)")
    report = render_report("m", False, results(), AT, info, LABELS)
    data = json.loads(run_to_json("m", False, AT, results(), info, LABELS))

    assert (
        "RAG: 6 fragmentos enviados · 3 irrelevantes · 1 relevantes perdidos (3 preguntas"
        " etiquetadas; sin etiqueta: 2, 6, 1) · citas en 1/2 respuestas con fragmentos"
        " citables (50 %) · 1 citas inválidas" in report
    )
    assert "- 2 enviados · 1 irrelevantes · relevante perdido: no" in report
    assert "- Citas: [2] FTP > vsftpd" in report and "- Citas inválidas: [7]" in report
    assert "- 1 enviados · irrelevantes: sin etiqueta" in report
    assert data["rag_metrics"]["irrelevant"] == 3 and data["rag_metrics"]["citation_rate"] == 0.5
    assert data["answers"][0]["rag_metrics"]["cited"] == [{"n": 2, "section": "FTP > vsftpd"}]
    # The metrics don't get in the way of reading the run back.
    assert run_from_json(json.dumps(data)).answers[0].rag_chunks == CHUNKS


# --- recheck ---------------------------------------------------------------------------------


def old_report(tmp_path: Path) -> Path:
    """A RAG run saved before the metrics existed (like #91's): fragments, but no rag_metrics."""
    data = json.loads(run_to_json("qwen3.5:9b", False, AT, results(), RunInfo(rag="on (x)")))
    del data["rag_metrics"]
    for answer in data["answers"]:
        del answer["rag_metrics"]
    report = tmp_path / "2026-12-17-0723-qwen3.5-9b-think-off-pentester-rag.md"
    report.with_suffix(".json").write_text(json.dumps(data), encoding="utf-8")
    return report


def files(tmp_path: Path) -> tuple[Path, Path]:
    questions = tmp_path / "q.yaml"
    questions.write_text(
        "".join(
            f'- id: {i}\n  question: "?"\n' + ("  cites: 'pentesting-ftp/'\n" if i == 9 else "")
            for i in (1, 2, 5, 6, 9, 12)
        ),
        encoding="utf-8",
    )
    relevance = tmp_path / "r.yaml"
    relevance.write_text(
        "9:\n  relevant: ['pentesting-ftp/README\\.md']\n12:\n  none: true\n"
        "5:\n  relevant: ['pentesting-smb/']\n",
        encoding="utf-8",
    )
    return questions, relevance


def test_recheck_computes_the_metrics_of_an_old_json(tmp_path: Path) -> None:
    report = old_report(tmp_path)
    questions, relevance = files(tmp_path)

    args = ["eval", "--recheck", str(report), "--questions", str(questions)]
    assert main([*args, "--relevance-file", str(relevance)]) == 0

    text = report.read_text(encoding="utf-8")
    assert "RAG: 6 fragmentos enviados · 3 irrelevantes · 1 relevantes perdidos" in text
    assert "## 9 · OK" in text  # cites [2], the FTP fragment
    saved = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))
    assert saved["rag_metrics"]["missed"] == 1


def test_recheck_with_only_summarises_without_rewriting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = old_report(tmp_path)
    before = report.with_suffix(".json").read_text(encoding="utf-8")
    questions, relevance = files(tmp_path)

    args = ["eval", "--recheck", str(report), "--questions", str(questions)]
    code = main([*args, "--relevance-file", str(relevance), "--only", "9", "12"])

    assert code == 0
    out = capsys.readouterr().out
    assert "(solo 9, 12, sin reescribir) -> qwen3.5:9b: 2/2" in out
    assert "RAG: 3 fragmentos enviados · 2 irrelevantes · 0 relevantes perdidos" in out
    assert not report.exists()
    assert report.with_suffix(".json").read_text(encoding="utf-8") == before


def test_recheck_without_the_relevance_file_leaves_everything_unlabelled(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = old_report(tmp_path)
    questions, _ = files(tmp_path)

    args = ["eval", "--recheck", str(report), "--questions", str(questions)]
    assert main([*args, "--relevance-file", str(tmp_path / "missing.yaml")]) == 0

    assert "no existe" in capsys.readouterr().err
    assert "0 preguntas etiquetadas; sin etiqueta: 9, 12, 5, 2, 6, 1" in report.read_text()


def test_recheck_refuses_a_bad_relevance_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = old_report(tmp_path)
    questions, relevance = files(tmp_path)
    relevance.write_text('9:\n  relevant: ["["]\n', encoding="utf-8")

    args = ["eval", "--recheck", str(report), "--questions", str(questions)]
    assert main([*args, "--relevance-file", str(relevance)]) == 1

    assert "regex inválida" in capsys.readouterr().err
    assert not report.exists()
