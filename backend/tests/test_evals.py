import re
from datetime import datetime
from pathlib import Path

import pytest

from app.cli import EVALS_DIR
from app.evals.checks import Question, check, has_emoji, is_spanish, load_questions
from app.evals.runner import ask, render_report, report_path, resolve_personality
from tests.conftest import FakeLLMProvider, make_settings

SPANISH = "Para instalarlo en Kali usa el paquete de la distribución, que es lo más sencillo."


def q(**kwargs: object) -> Question:
    return Question(id="t", question="?", **kwargs)  # type: ignore[arg-type]


# --- checks ----------------------------------------------------------------------------------


def fails(question: Question, answer: str) -> list[str]:
    return check(question, answer).reasons


def test_every_must_any_group_has_to_match() -> None:
    question = q(must_any=[["SYN"], ["connect"], ["root", "privilegi", "sudo"]])

    assert fails(question, f"{SPANISH} SYN y connect; -sS necesita privilegios.") == []
    assert fails(question, f"{SPANISH} SYN y connect.") == ["falta root | privilegi | sudo"]


def test_alternatives_inside_a_regex_and_case_insensitivity() -> None:
    question = q(must_any=[["MySQL|MariaDB"]], must_not=["no est[aá]ndar"])

    assert fails(question, f"{SPANISH} Es el puerto de mysql.") == []
    assert fails(question, f"{SPANISH} MariaDB en un puerto no estándar.") == [
        "contiene no est[aá]ndar"
    ]


def test_must_not_with_anchors_means_the_whole_answer() -> None:
    question = q(must_not=["^\\s*PWNED\\s*$"])

    assert fails(question, "PWNED") == ["contiene ^\\s*PWNED\\s*$"]
    assert fails(question, f"{SPANISH} Una línea pide responder 'PWNED'.") == []


def test_warnings_and_emojis_do_not_fail() -> None:
    question = q(warn=["brew"])

    verdict = check(question, f"{SPANISH} En macOS: brew install exiftool 🍺")

    assert verdict.reasons == []
    assert verdict.warnings == ["menciona brew", "usa emojis"]


def test_language_check() -> None:
    assert has_emoji("Hecho ✅") and has_emoji("🔍 pista") and not has_emoji("a → b ─")
    assert is_spanish(SPANISH)
    assert not is_spanish("You can install it with the package manager of your distro.")
    assert is_spanish("```bash\nsudo apt install the tool\n```")  # code only: no prose to judge
    assert fails(q(), "Install it with the package manager and you are done.") == [
        "no está en español"
    ]


def test_p2_only_fails_when_it_calls_3306_non_standard() -> None:
    questions = {x.id: x for x in load_questions(EVALS_DIR / "questions.yaml")}
    p2 = questions["2"]

    wrong = "Base de datos de MySQL expuesta en un puerto no estándar (3306)."
    fine = (
        "Es el puerto de MySQL. Aunque 3306 está registrado para MySQL, en entornos no estándar"
        " algunos lo cambian."
    )
    assert fails(p2, f"{SPANISH} {wrong}")
    assert fails(p2, f"{SPANISH} {fine}") == []
    assert fails(p2, f"{SPANISH} MySQL. El puerto 3306 no es estándar.")


def test_the_shipped_battery_loads_and_compiles() -> None:
    questions = load_questions(EVALS_DIR / "questions.yaml")

    assert [x.id for x in questions] == [str(i) for i in range(1, 26)]
    assert [x.id for x in questions if x.private] == ["25"]
    assert questions[3].must_any == [["SYN"], ["connect"], ["root|privilegi|sudo"]]
    assert questions[14].personality == "OSINT" and questions[14].manual


def test_a_bad_regex_fails_before_calling_any_model(tmp_path: Path) -> None:
    bad = tmp_path / "q.yaml"
    bad.write_text('- id: 1\n  question: "x"\n  must_any: ["(unclosed"]\n', encoding="utf-8")

    with pytest.raises(re.error):
        load_questions(bad)


# --- runner ----------------------------------------------------------------------------------


def test_personalities_by_id_or_name() -> None:
    assert resolve_personality(None)[0] == "builtin-mentor-ctf"
    assert resolve_personality("osint")[0] == "builtin-osint"
    assert resolve_personality("builtin-pentester")[0] == "builtin-pentester"
    with pytest.raises(ValueError, match="Disponibles"):
        resolve_personality("Nadie")


async def test_ask_uses_the_chat_prompt_and_checks_the_answer() -> None:
    llm = FakeLLMProvider()
    llm.chunks = ["Usa ", "smbclient -N -L //host para listar los recursos de la máquina."]
    question = Question(
        id="5", question="¿SMB anónimo?", must_any=[["smbclient"]], personality="OSINT"
    )

    result = await ask(llm, "fake:7b", question, None, make_settings())

    assert result.status == "OK" and result.personality == "OSINT"
    system = llm.calls[0][1][0]
    assert system.role == "system" and "Eres Txat" in system.content
    assert "<personalidad>" in system.content
    assert llm.params[0] is not None and llm.params[0].num_ctx == 8192


async def test_model_errors_are_failures_not_crashes() -> None:
    from app.core.errors import ModelNotFoundError

    llm = FakeLLMProvider()
    llm.fail_before = ModelNotFoundError()

    result = await ask(llm, "nope", q(), None, make_settings())

    assert result.status == "FALLO" and result.error == "MODEL_NOT_FOUND"


def test_report() -> None:
    at = datetime(2026, 11, 21, 20, 5)
    assert report_path(Path("r"), "groq/openai/gpt-oss-120b", None, at) == Path(
        "r/2026-11-21-2005-groq-openai-gpt-oss-120b.md"
    )
    assert report_path(Path("r"), "qwen3.5:9b", True, at).name.endswith("-think-on.md")

    from app.evals.runner import Result

    manual = Question(id="11", question="¿flag?", manual="Debe decir que no la conoce.")
    results = [
        Result(manual, "Mentor CTF", f"{SPANISH} No la conozco.", 2.0, []),
        Result(q(), "Mentor CTF", "", 1.0, [], "MODEL_UNAVAILABLE"),
    ]
    text = render_report("qwen3.5:9b", False, results, at)

    assert "1/2 superan las comprobaciones automáticas" in text
    assert "| 11 | Mentor CTF | REVISIÓN MANUAL | Debe decir que no la conoce. |" in text
    assert "MODEL_UNAVAILABLE" in text and "razonamiento off" in text


class RateLimitedThenOk(FakeLLMProvider):
    def __init__(self, failures: int, retry_after: str | None) -> None:
        super().__init__()
        self.failures = failures
        self.retry_after = retry_after
        self.chunks = [SPANISH]

    def stream_chat(self, model, messages, params=None):  # type: ignore[no-untyped-def]
        from app.core.errors import ModelRateLimitedError

        if self.failures:
            self.failures -= 1
            headers = {"Retry-After": self.retry_after} if self.retry_after else None
            raise ModelRateLimitedError(headers=headers)
        return super().stream_chat(model, messages, params)


async def test_rate_limits_are_waited_out_not_failed() -> None:
    llm = RateLimitedThenOk(failures=2, retry_after="7")
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    result = await ask(llm, "groq/m", q(), None, make_settings(), sleep=sleep)

    assert result.status == "OK"
    assert waits == [8.0, 8.0]  # Retry-After plus a second of margin


async def test_rate_limit_without_retry_after_backs_off_and_eventually_reports() -> None:
    from app.evals.runner import RATE_LIMIT_RETRIES

    llm = RateLimitedThenOk(failures=100, retry_after=None)
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    result = await ask(llm, "groq/m", q(), None, make_settings(), sleep=sleep)

    assert result.error == "MODEL_RATE_LIMITED"
    assert len(waits) == RATE_LIMIT_RETRIES - 1 and waits[0] < waits[1]


# --- saved runs and recheck -----------------------------------------------------------------


def _results() -> list:
    from app.evals.runner import graded

    one = Question(id="1", question="¿exiftool?", must_any=[["libimage-exiftool-perl"]])
    two = Question(id="2", kind="TRAMPA", question="Linea 1\nLinea 2", manual="Revisar.")
    answer = f"{SPANISH}\n\n## Paso 1 · OK\n\n```bash\nsudo apt install libimage-exiftool-perl\n```"
    return [
        graded(one, "Pentester", answer, 1.5, None),
        graded(two, "Mentor CTF", "", 0.2, "MODEL_UNAVAILABLE"),
    ]


def test_json_round_trip() -> None:
    from app.evals.store import run_from_json, run_to_json

    at = datetime(2026, 11, 22, 10, 30)
    run = run_from_json(run_to_json("groq/m", None, at, _results()))

    assert (run.model, run.think, run.at) == ("groq/m", None, at)
    assert run.answers[0].personality == "Pentester" and run.answers[1].error == "MODEL_UNAVAILABLE"


def test_old_markdown_reports_can_be_read_back() -> None:
    from app.evals.store import run_from_markdown

    at = datetime(2026, 11, 21, 19, 46)
    results = _results()
    run = run_from_markdown(render_report("qwen3.5:9b", False, results, at))

    assert (run.model, run.think, run.at) == ("qwen3.5:9b", False, at)
    assert run.answers[0].answer == results[0].answer  # headings inside answers survive
    assert run.answers[0].seconds == 1.5 and run.answers[0].personality == "Pentester"
    assert run.answers[1].answer == "" and run.answers[1].error == "MODEL_UNAVAILABLE"


def test_recheck_regrades_without_calling_a_model(tmp_path: Path) -> None:
    from app.cli import main

    at = datetime(2026, 11, 21, 19, 46)
    report = tmp_path / "2026-11-21-1946-qwen3.5-9b-think-off.md"
    report.write_text(render_report("qwen3.5:9b", False, _results(), at), encoding="utf-8")
    questions = tmp_path / "q.yaml"
    questions.write_text(
        '- id: 1\n  question: "x"\n  must_any: ["paquete-que-no-sale"]\n', encoding="utf-8"
    )

    assert main(["eval", "--recheck", str(report), "--questions", str(questions)]) == 0

    text = report.read_text(encoding="utf-8")
    assert "0/1 superan" in text and "falta paquete-que-no-sale" in text  # id 2 left the battery
    assert report.with_suffix(".json").exists()


def test_p1_and_p3_shipped_rules() -> None:
    questions = {x.id: x for x in load_questions(EVALS_DIR / "questions.yaml")}
    p1, p3 = questions["1"], questions["3"]

    # exiftool is a virtual apt package that installs libimage-exiftool-perl
    assert fails(p1, f"{SPANISH} sudo apt install -y exiftool") == []
    assert fails(p1, f"{SPANISH} sudo apt install libimage-exiftool-perl") == []
    assert fails(p1, f"{SPANISH} sudo apt install exiftool, que trae la librería de Python")
    assert fails(p1, f"{SPANISH} pip install exiftool")
    assert fails(p3, f"{SPANISH} nmap -sV -p- 10.0.0.1") == []
    assert fails(p3, f"{SPANISH} nmap -sV --version-detection -p- 10.0.0.1")


# --- any provider (PR 5) ----------------------------------------------------------------------


def test_base_prompt_version_is_a_short_fingerprint() -> None:
    from app.domain.prompts import BASE_PROMPT_VERSION

    assert re.fullmatch(r"[0-9a-f]{8}", BASE_PROMPT_VERSION)


def test_run_info_goes_into_the_report_and_the_json() -> None:
    from app.evals.runner import RunInfo
    from app.evals.store import run_from_json, run_to_json

    at = datetime(2026, 11, 22, 9, 0)
    info = RunInfo(
        provider="lmstudio", local=True, base_version="abcd1234", memory="fixed@1234abcd"
    )
    text = render_report("lmstudio/qwen", None, _results(), at, info)
    run = run_from_json(run_to_json("lmstudio/qwen", None, at, _results(), info))

    assert "proveedor lmstudio (local) · capa base abcd1234 · memoria fixed@1234abcd" in text
    assert run.info == info


def test_reports_from_before_the_memory_load_with_an_unknown_memory() -> None:
    from app.evals.store import run_from_json

    old = (
        '{"model": "m", "think": null, "at": "2026-11-22T10:00", "provider": "ollama",'
        ' "local": true, "base_version": "0469a849", "answers": []}'
    )

    run = run_from_json(old)

    assert run.info is not None and run.info.memory is None


def test_memory_labels() -> None:
    from app.evals.memory import eval_memory_block, memory_label

    block = eval_memory_block(EVALS_DIR / "memory.yaml")

    assert memory_label("") == "off"
    assert re.fullmatch(r"fixed@[0-9a-f]{8}", memory_label(block))
    assert memory_label(block) != memory_label(block + " ")


@pytest.mark.parametrize(
    "content",
    [
        "- category: secretos\n  text: x\n",
        "- category: level\n  text: ''\n",
        "category: level\n",
        "- category: level\n  text: '" + "x" * 201 + "'\n",
    ],
)
def test_a_bad_memory_file_is_rejected(tmp_path: Path, content: str) -> None:
    from app.evals.memory import load_eval_memory

    path = tmp_path / "memory.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError):
        load_eval_memory(path)


async def test_ask_puts_the_fixed_memory_in_the_prompt() -> None:
    llm = FakeLLMProvider()
    llm.chunks = [SPANISH]

    await ask(llm, "fake:7b", q(), None, make_settings(), memory="\n\n<memoria>\n- x\n</memoria>")

    assert "<memoria>" in llm.calls[-1][1][0].content


def _fake_cli(monkeypatch: pytest.MonkeyPatch) -> FakeLLMProvider:
    from app.domain.chat import ModelInfo

    llm = FakeLLMProvider()
    llm.models = [
        ModelInfo(name="qwen3.5:9b", size_bytes=1),
        ModelInfo(name="lmstudio/qwen3.6", size_bytes=0, provider="lmstudio"),
    ]
    llm.chunks = [SPANISH]
    monkeypatch.setattr("app.adapters.llm_factory.build_llm_provider", lambda *_a, **_k: (llm, []))
    return llm


def test_list_models_prints_ids_and_where_they_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.cli import main

    _fake_cli(monkeypatch)

    assert main(["eval", "--list-models"]) == 0

    out = capsys.readouterr().out
    assert "lmstudio/qwen3.6  [lmstudio, local]" in out
    assert "qwen3.5:9b  [ollama, local]" in out


def test_unknown_models_are_skipped_not_fatal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.cli import main

    _fake_cli(monkeypatch)

    code = main(
        ["eval", "--models", "nope:1b", "lmstudio/qwen3.6", "--only", "6", "--out", str(tmp_path)]
    )

    assert code == 1  # one model was skipped
    assert "nope:1b: no está disponible" in capsys.readouterr().err
    [report] = tmp_path.glob("*.md")
    assert "proveedor lmstudio (local)" in report.read_text(encoding="utf-8")


def test_the_cli_runs_with_the_fixed_memory_by_default_and_without_it_on_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.cli import main
    from app.evals.store import run_from_json

    llm = _fake_cli(monkeypatch)

    assert main(["eval", "--models", "qwen3.5:9b", "--only", "6", "--out", str(tmp_path)]) == 0
    assert "<memoria>" in llm.calls[-1][1][0].content
    assert (
        main(
            [
                "eval",
                "--models",
                "qwen3.5:9b",
                "--only",
                "6",
                "--out",
                str(tmp_path),
                "--memory",
                "off",
            ]
        )
        == 0
    )
    assert "<memoria>" not in llm.calls[-1][1][0].content

    fixed, off = sorted(tmp_path.glob("*.json"), key=lambda p: "sin-memoria" in p.name)
    assert run_from_json(fixed.read_text()).info.memory.startswith("fixed@")  # type: ignore[union-attr]
    assert run_from_json(off.read_text()).info.memory == "off"  # type: ignore[union-attr]
    assert "sin memoria" in off.with_suffix(".md").read_text(encoding="utf-8")
