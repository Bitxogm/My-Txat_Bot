"""Command line tools of the backend.

uv run python -m app.cli reset-password [--username NOMBRE]
                                         # rescue: new password (and username) for the database
                                         # user; in Docker: docker compose exec backend python
                                         # -m app.cli reset-password
uv run python -m app.cli dev-login       # local dev only: random password for the local database
                                         # user + quick-login card (frontend/.env.local)
uv run python -m app.cli eval --models qwen3.5:9b groq/openai/gpt-oss-120b [--think on|off]
                                         # answer battery (evals/questions.yaml) -> evals/reports/
uv run python -m app.cli eval --long --models qwen3.5:9b [--summary on|off]
                                         # history summary: evals/long-conversations.yaml
uv run python -m app.cli eval --recheck ../evals/reports/<informe>.md
                                         # re-grade saved answers with the current checks
uv run python -m app.cli rag-index [--source NOMBRE]
                                         # RAG: rebuild the folder sources of RAG_SOURCES
uv run python -m app.cli rag-update [--source NOMBRE]
                                         # RAG: reindex only the files that changed
uv run python -m app.cli rag-search "<pregunta>" [--lexical on|off] [--show-text]
                                         # RAG: candidates of a question and why each one is
                                         # sent or not (backend stopped)
uv run python -m app.cli hash-password   # DEPRECATED: prints AUTH_PASSWORD_HASH
uv run python -m app.cli session-secret  # DEPRECATED: prints a random SESSION_SECRET
"""

import argparse
import asyncio
import getpass
import os
import re
import secrets
import sqlite3
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from argon2 import PasswordHasher
from pydantic import ValidationError

from app.adapters.sqlite.auth import SqliteAuthRepository
from app.adapters.sqlite.database import (
    AUTH_USER_SCHEMA_VERSION,
    connect,
    schema_version,
    sqlite_path,
)
from app.core.config import Settings, get_settings
from app.domain.auth import CorruptCredentialsError, StoredCredentials, normalize_username

if TYPE_CHECKING:
    from datetime import datetime

    from app.domain.rag import RagChunk, Visibility
    from app.evals.relevance import Relevance
    from app.evals.runner import Result, RunInfo
    from app.rag.retrieval import Candidate, RagSearch

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_USERNAME = "void"
_DEPRECATED = (
    "Aviso: {command} está obsoleto y ya no hace falta: crea el usuario con el asistente de la"
    " app y usa reset-password como rescate. Se eliminará en la próxima versión.\n"
)
# The pydantic message could echo values from .env (keys included): never print it.
_INVALID_SETTINGS = "La configuración (.env) no es válida: arranca el backend para ver qué falla.\n"


def _ask_new_password() -> str | None:
    """Ask for a new password twice without echo; None (after saying why) if it is not valid.

    The password is never written anywhere: only the messages below go to stderr.
    """
    try:
        password = getpass.getpass("Contraseña nueva: ")
        if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            sys.stderr.write(
                f"Usa entre {MIN_PASSWORD_LENGTH} y {MAX_PASSWORD_LENGTH} caracteres.\n"
            )
            return None
        if getpass.getpass("Repite la contraseña: ") != password:
            sys.stderr.write("Las contraseñas no coinciden.\n")
            return None
    except (EOFError, KeyboardInterrupt):
        sys.stderr.write("\nCancelado.\n")
        return None
    return password


def hash_password() -> int:
    """Deprecated: ask for a password and print AUTH_PASSWORD_HASH (argon2id) for backend/.env."""
    sys.stderr.write(_DEPRECATED.format(command="hash-password"))
    password = _ask_new_password()
    if password is None:
        return 1
    # Single quotes keep the "$" in the hash literal when Compose reads the .env file.
    sys.stdout.write(f"AUTH_PASSWORD_HASH='{PasswordHasher().hash(password)}'\n")
    return 0


def session_secret() -> int:
    """Deprecated: print a random SESSION_SECRET for backend/.env."""
    sys.stderr.write(_DEPRECATED.format(command="session-secret"))
    sys.stdout.write(f"SESSION_SECRET={secrets.token_urlsafe(48)}\n")
    return 0


def _database_file(settings: Settings, base_dir: Path | None = None) -> Path:
    """DATABASE_URL as a path; a relative one is taken from `base_dir` (default: the cwd)."""
    path = Path(sqlite_path(settings.database_url))
    if base_dir is not None and not path.is_absolute():
        path = base_dir / path
    return path


def _with_repository[T](path: Path, action: Callable[[SqliteAuthRepository], Awaitable[T]]) -> T:
    """Run `action` on the auth repository of the database at `path` (migrated on open)."""

    async def run() -> T:
        db = await connect(str(path))
        try:
            return await action(SqliteAuthRepository(db))
        finally:
            await db.close()

    return asyncio.run(run())


async def _has_user(repository: SqliteAuthRepository) -> bool:
    try:
        return await repository.get_credentials() is not None
    except CorruptCredentialsError:
        return True  # a row that can't be read is still a user: the rescue repairs it


def _database_has_user(path: Path) -> bool:
    """Whether the database at `path` has a login user, without creating or migrating anything
    that has no user: a missing, empty or non-regular file, or a schema before auth_user, has
    none. Only a database that can have one is opened normally (and migrated, as the backend
    would).
    """
    if not path.is_file() or path.stat().st_size == 0:
        return False
    if asyncio.run(schema_version(str(path))) < AUTH_USER_SCHEMA_VERSION:
        return False
    return _with_repository(path, _has_user)


def reset_password(username: str | None = None, settings: Settings | None = None) -> int:
    """Rescue: replace the password (and the username, if given) of the database user.

    Interactive (getpass), so the password never shows up in ps or the shell history. Never
    creates a user: without one it fails and points to the first-run setup. Clears the dev-login
    mark, so `dev-login` can't replace the rescued password without --force. The running backend
    reads the user on every request, so the change applies at once and closes every session
    (ADR-026). Only writes to the database: it works in the read-only container.

    Args:
        username: New username, checked and normalized like in the first-run setup.
        settings: Where DATABASE_URL comes from (default: get_settings()).

    Returns:
        The process exit code: 0 if the password was changed, 1 otherwise.
    """
    new_username = None
    if username is not None:
        try:
            new_username = normalize_username(username)
        except ValueError as exc:
            sys.stderr.write(f"Nombre de usuario no válido: {exc}.\n")
            return 1
    if settings is None:
        try:
            settings = get_settings()
        except ValidationError:
            sys.stderr.write(_INVALID_SETTINGS)
            return 1
    path = _database_file(settings)
    try:
        has_user = _database_has_user(path)
    except sqlite3.Error:
        sys.stderr.write(f"No se puede leer la base de datos {path}.\n")
        return 1
    if not has_user:
        sys.stderr.write("No hay usuario: créalo con el asistente de la app.\n")
        return 1

    password = _ask_new_password()
    if password is None:
        return 1
    password_hash = PasswordHasher().hash(password)

    async def update(repository: SqliteAuthRepository) -> bool:
        # After a rescue the password is a real one: dev-login needs --force to replace it.
        return await repository.update_credentials(
            password_hash, new_username, created_by_dev_login=False
        )

    if not _with_repository(path, update):  # removed meanwhile
        sys.stderr.write("No hay usuario: créalo con el asistente de la app.\n")
        return 1
    changed = "Contraseña y usuario cambiados" if new_username else "Contraseña cambiada"
    sys.stdout.write(f"{changed} en {path}. Todas las sesiones abiertas se han cerrado.\n")
    return 0


def _write_private(path: Path, text: str) -> None:
    """Atomic write with 0600 from the start; replaces a symlink instead of following it."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


_ENV_LINE = r"^\s*(?:export\s+)?{key}\s*="


def _set_env(path: Path, updates: dict[str, str]) -> None:
    """Set KEY=value lines in a .env file, keeping the rest, with _write_private()."""
    # A symlink is replaced, never followed: its target is not read either.
    text = path.read_text(encoding="utf-8") if path.exists() and not path.is_symlink() else ""
    for key, value in updates.items():
        line = f"{key}={value}"
        text, count = re.subn(
            _ENV_LINE.format(key=re.escape(key)) + ".*$",
            lambda _m, line=line: line,
            text,
            flags=re.M,
        )
        if count == 0:
            text += ("" if text.endswith("\n") or not text else "\n") + line + "\n"
    _write_private(path, text)


async def _get_user(repository: SqliteAuthRepository) -> StoredCredentials | bool | None:
    """The user, None without one, or False when the stored row can't be read."""
    try:
        return await repository.get_credentials()
    except CorruptCredentialsError:
        return False


def dev_login(root: Path = REPO_ROOT, force: bool = False) -> int:
    """Create or rotate a throwaway local user and the quick-login card values.

    Writes the user (marked as created by dev-login) to the database backend/.env points to
    (a relative DATABASE_URL is taken from backend/, like `uvicorn` run there), and the plain
    password to frontend/.env.local (git-ignored, 0600). The card only exists in `npm run dev`.
    Host only: in the container there is no frontend/ to write to.

    Refuses with APP_ENV=production, and refuses to replace a user it didn't create (or
    AUTH_* in .env still waiting to be imported) unless `force` is set: on the Kali instance, ./data
    is the database in use.

    Args:
        root: Repository root (backend/ and frontend/).
        force: Replace a user that dev-login didn't create.

    Returns:
        The process exit code.
    """
    try:
        settings = Settings(_env_file=root / "backend" / ".env")  # type: ignore[call-arg]
    except ValidationError:
        sys.stderr.write(_INVALID_SETTINGS)
        return 1
    if settings.is_production:
        sys.stderr.write(
            "dev-login no se usa con APP_ENV=production: crea el usuario con el asistente de la"
            " app y usa reset-password como rescate.\n"
        )
        return 1
    frontend = root / "frontend"
    if not frontend.is_dir() or not os.access(frontend, os.W_OK):
        sys.stderr.write(
            "dev-login es solo para el host: no puedo escribir en frontend/ (¿estás en el"
            " contenedor?). No he tocado la base de datos.\n"
        )
        return 1

    path = _database_file(settings, root / "backend")
    current = _with_repository(path, _get_user)
    pending_env = bool(settings.auth_password_hash.get_secret_value()) and not settings.dev_login
    owned = isinstance(current, StoredCredentials) and current.created_by_dev_login
    if (current is not None and not owned) or (current is None and pending_env):
        if not force:
            sys.stderr.write(
                "La base de datos ya tiene un usuario que no creó dev-login (o backend/.env tiene"
                " AUTH_* pendientes de importar). En la Kali, ./data es la base de datos de uso:"
                " no lo sustituyo. Usa --force solo si es una base de datos de pruebas.\n"
            )
            return 1

    password = secrets.token_urlsafe(18)
    password_hash = PasswordHasher().hash(password)

    async def save(repository: SqliteAuthRepository) -> bool:
        if current is None:
            return await repository.create_credentials(
                DEV_USERNAME, password_hash, created_by_dev_login=True
            )
        # Only over the hash just read: a reset-password run meanwhile must not be overwritten.
        # A row that can't be read (taken with --force) has no hash to compare.
        expected = current.password_hash if isinstance(current, StoredCredentials) else None
        return await repository.update_credentials(
            password_hash, DEV_USERNAME, expected_hash=expected, created_by_dev_login=True
        )

    if not _with_repository(path, save):
        sys.stderr.write(
            "El usuario ha cambiado mientras tanto (¿asistente o reset-password?)."
            " Vuelve a probar.\n"
        )
        return 1
    _set_env(
        frontend / ".env.local", {"DEV_LOGIN_USER": DEV_USERNAME, "DEV_LOGIN_PASSWORD": password}
    )
    sys.stdout.write(
        f"Usuario de desarrollo '{DEV_USERNAME}' guardado en {path}. Las sesiones abiertas se"
        " han cerrado; recarga el frontend: la tarjeta de acceso rápido lo rellena.\n"
    )
    return 0


EVALS_DIR = REPO_ROOT / "evals"


def run_evals(
    models: list[str],
    think: str | None,
    personality: str | None,
    questions_file: Path,
    out_dir: Path,
    only: list[str] | None,
    memory_file: Path | None = EVALS_DIR / "memory.yaml",
    rag: bool = False,
    relevance_file: Path = EVALS_DIR / "rag-relevance.yaml",
    private: bool = False,
) -> int:
    """Asks every question to every model and writes one Markdown report per model.

    `memory_file` is the battery's fixed memory (evals/memory.yaml); None runs without memory.
    The user's real memory is never used (ADR-025). `rag` sends the fragments of the public
    sources of the real index, never the corrections (docs/specs/rag.md, "Batería"); its
    report adds the noise and citation metrics, with the labels of `relevance_file`. `private`
    adds the questions about the invented writeup of evals/fixtures, for local models only
    (docs/specs/rag-sources.md, "Batería").
    """
    import asyncio
    from datetime import datetime

    from app.adapters.llm_factory import build_llm_provider
    from app.core.config import get_settings
    from app.core.errors import AppError
    from app.domain.prompts import BASE_PROMPT_VERSION
    from app.evals.checks import load_questions
    from app.evals.memory import eval_memory_block, memory_label
    from app.evals.rag import eval_settings, rag_label
    from app.evals.runner import Result, RunInfo, ask, report_path, resolve_personality

    def chunks_of(results: "list[Result]") -> "list[RagChunk]":
        return [c for r in results for c in r.rag_chunks or ()]

    try:
        memory = eval_memory_block(memory_file)
        questions = load_questions(questions_file)
        if personality:
            resolve_personality(personality)
        for q in questions:
            if q.personality:
                resolve_personality(q.personality)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    relevance = _load_relevance(relevance_file) if rag else {}
    if relevance is None:
        return 1
    if only:
        questions = [q for q in questions if q.id in only]
    think_flag = None if think is None else think == "on"
    settings = get_settings()
    if private and (remote := [m for m in models if not settings.is_local_model(m)]):
        sys.stderr.write(
            f"--private on: solo con modelos locales, y no lo es: {', '.join(remote)}\n"
        )
        return 1
    settings = eval_settings(settings, private=private)
    skipped = [] if private else [q.id for q in questions if q.private]

    async def run() -> list[tuple[str, bool | None, RunInfo, list[Result]]]:
        if not rag:
            return await run_with(None)
        from app.adapters.rag.lock import IndexBusyError
        from app.evals.rag import EvalRagError, fixture_is_indexed, open_eval_rag

        try:
            async with open_eval_rag(settings, private=private) as index:
                if private and not await fixture_is_indexed(settings, index):
                    skipped.extend(q.id for q in questions if q.private)
                return await run_with(index)
        except IndexBusyError:
            sys.stderr.write(
                "El índice está en uso: --rag on necesita el backend parado, como rag-index.\n"
                "  Docker: docker compose stop backend && docker compose run --rm backend"
                " python -m app.cli eval ... --rag on && docker compose up -d backend\n"
            )
        except (EvalRagError, OSError) as exc:
            sys.stderr.write(f"--rag on: {exc}\n")
        return []

    async def run_with(
        index: "RagSearch | None",
    ) -> list[tuple[str, bool | None, RunInfo, list[Result]]]:
        asked = [q for q in questions if q.id not in skipped]
        if skipped:
            sys.stdout.write(
                f"Omitidas: {', '.join(skipped)} (necesitan --private on y la fuente evalfixture"
                " indexada)\n"
            )
        llm, clients = build_llm_provider(settings, think=think_flag)
        runs: list[tuple[str, bool | None, RunInfo, list[Result]]] = []
        try:
            # The name isn't enough: an Ollama alias of a cloud model looks local.
            if private and (remote := [m for m in models if await llm.is_remote(m)]):
                sys.stderr.write(
                    "--private on: solo con modelos locales. Van a la nube, o no se puede"
                    f" comprobar: {', '.join(remote)}\n"
                )
                return runs
            # Checked before asking anything: an unknown model or a provider that is down is
            # skipped with a warning instead of failing all its questions.
            try:
                available = {m.name: m for m in await llm.list_models()}
            except AppError as exc:
                sys.stderr.write(f"No se pueden listar los modelos ({exc.code}).\n")
                return runs
            for model in models:
                info = available.get(model)
                if info is None:
                    sys.stderr.write(
                        f"{model}: no está disponible (¿proveedor apagado o id mal escrito?);"
                        " se omite. Usa --list-models para ver los ids.\n"
                    )
                    continue
                # Reasoning (--think) is an Ollama option: other providers don't take it.
                not_ollama = settings.provider_for(model) is not None
                model_think = (
                    None
                    if not_ollama
                    else (settings.ollama_think if think_flag is None else think_flag)
                )
                results: list[Result] = []
                for q in asked:
                    result = await ask(
                        llm,
                        model,
                        q,
                        personality,
                        settings,
                        memory=memory,
                        rag=index,
                        level="local" if private else "public",
                    )
                    sys.stdout.write(
                        f"{model} · {q.id}: {result.status} ({result.seconds:.1f} s)\n"
                    )
                    sys.stdout.flush()
                    results.append(result)
                run_info = RunInfo(
                    provider=info.provider,
                    local=not info.remote and settings.is_local_model(model),
                    base_version=BASE_PROMPT_VERSION,
                    memory=memory_label(memory),
                    rag=rag_label(settings, chunks_of(results), lexical=index.lexical is not None)
                    if index
                    else "off",
                    skipped=tuple(skipped),
                )
                runs.append((model, model_think, run_info, results))
        finally:
            for client in clients:
                await client.aclose()
        return runs

    runs = asyncio.run(run())
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    for model, model_think, run_info, results in runs:
        path = report_path(
            out_dir, model, model_think, now, personality, memory_off=not memory, rag=rag
        )
        _write_report(path, model, model_think, results, now, run_info, relevance)
    return 0 if len(runs) == len(models) else 1


def run_long_evals(
    models: list[str],
    summary: bool,
    passes: int,
    personality: str | None,
    out_dir: Path,
    only: list[str] | None,
    memory_file: Path | None,
    conversations_file: Path = EVALS_DIR / "long-conversations.yaml",
) -> int:
    """Measure the history summary (docs/specs/history-summary.md): long fixed conversations
    that ask at the end for something said at the beginning. Local models only, like summaries.
    """
    from datetime import datetime

    from app.adapters.llm_factory import build_llm_provider
    from app.domain.prompts import BASE_PROMPT_VERSION
    from app.evals.long import (
        NUM_CTX,
        LongResult,
        load_conversations,
        render_long_report,
        run_conversation,
    )
    from app.evals.memory import eval_memory_block
    from app.evals.runner import report_path, resolve_personality

    try:
        memory = eval_memory_block(memory_file)
        conversations = load_conversations(conversations_file)
        resolve_personality(personality)
    except (OSError, ValueError, KeyError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    if only:
        conversations = [c for c in conversations if c.question.id in only]
    settings = get_settings().model_copy(update={"ollama_num_ctx": NUM_CTX})
    out_dir.mkdir(parents=True, exist_ok=True)

    async def run() -> int:
        llm, clients = build_llm_provider(settings, think=False)
        try:
            for model in models:
                if not settings.is_local_model(model) or await llm.is_remote(model):
                    sys.stderr.write(f"{model}: --long es solo para modelos locales disponibles\n")
                    return 1
                results: list[LongResult] = []
                for conversation in conversations:
                    result = await run_conversation(
                        llm,
                        model,
                        conversation,
                        settings,
                        summary=summary,
                        passes=passes,
                        personality=personality,
                        memory=memory,
                    )
                    results.append(result)
                    states = result.invalid or ", ".join(p.status for p in result.passes)
                    sys.stdout.write(f"{model} · {conversation.question.id}: {states}\n")
                    sys.stdout.flush()
                now = datetime.now()
                path = report_path(out_dir, model, None, now, personality)
                path = path.with_name(f"{path.stem}-long-{'on' if summary else 'off'}.md")
                text = render_long_report(model, summary, results, now, BASE_PROMPT_VERSION)
                path.write_text(text, encoding="utf-8")
                sys.stdout.write(f"Informe: {path}\n")
        finally:
            for client in clients:
                await client.aclose()
        return 0

    return asyncio.run(run())


def list_models() -> int:
    """Models the eval can use, with their exact id (e.g. the one LM Studio gives a model)."""
    import asyncio

    from app.adapters.llm_factory import build_llm_provider
    from app.core.config import get_settings
    from app.core.errors import AppError

    async def run() -> int:
        settings = get_settings()
        llm, clients = build_llm_provider(settings)
        try:
            models = await llm.list_models()
        except AppError as exc:
            sys.stderr.write(f"No se pueden listar los modelos ({exc.code}).\n")
            return 1
        finally:
            for client in clients:
                await client.aclose()
        for m in sorted(models, key=lambda m: (m.provider, m.name)):
            where = "nube" if m.remote or not settings.is_local_model(m.name) else "local"
            vision = " · ve imágenes" if m.vision else ""
            sys.stdout.write(f"{m.name}  [{m.provider}, {where}{vision}]\n")
        return 0

    return asyncio.run(run())


def _write_report(
    path: Path,
    model: str,
    think: bool | None,
    results: "list[Result]",
    at: "datetime",
    info: "RunInfo | None" = None,
    relevance: "dict[str, Relevance] | None" = None,
) -> None:
    from app.evals.runner import render_report
    from app.evals.store import run_to_json

    path.write_text(render_report(model, think, results, at, info, relevance), encoding="utf-8")
    path.with_suffix(".json").write_text(
        run_to_json(model, think, at, results, info, relevance), encoding="utf-8"
    )
    _write_summary(model, results, relevance, f" · informe en {path}")


def _write_summary(
    model: str, results: "list[Result]", relevance: "dict[str, Relevance] | None", tail: str
) -> None:
    from app.evals.relevance import run_metrics, summary_line

    passed = sum(1 for r in results if r.status != "FALLO")
    warned = sum(1 for r in results if r.warnings)
    sys.stdout.write(f"{model}: {passed}/{len(results)} · {warned} con avisos{tail}\n")
    totals = run_metrics(results, relevance or {})
    if totals:
        sys.stdout.write(f"  {summary_line(totals)}\n")


def _load_relevance(path: Path) -> "dict[str, Relevance] | None":
    """The labels of rag-relevance.yaml; {} (with a note) if the file doesn't exist, None (after
    printing why) if it is not valid."""
    from app.evals.relevance import load_relevance

    if not path.exists():
        sys.stderr.write(f"{path} no existe: las métricas de ruido salen sin etiqueta.\n")
        return {}
    try:
        return load_relevance(path)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return None


def recheck_evals(
    reports: list[Path],
    questions_file: Path,
    relevance_file: Path = EVALS_DIR / "rag-relevance.yaml",
    only: list[str] | None = None,
) -> int:
    """Re-grades saved answers with the current checks, without calling any model. Rewrites
    each report and writes (or refreshes) its JSON, with the RAG metrics if it ran with RAG.

    With `only`, it grades just those question ids and prints the summary without rewriting
    anything (the report keeps every answer).
    """
    from app.evals.checks import load_questions
    from app.evals.store import load_run, regrade

    try:
        questions = load_questions(questions_file)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    relevance = _load_relevance(relevance_file)
    if relevance is None:
        return 1
    if only:
        questions = [q for q in questions if q.id in only]
    status = 0
    for report in reports:
        try:
            run, source = load_run(report)
        except (OSError, ValueError, KeyError) as exc:
            sys.stderr.write(f"{report}: {exc}\n")
            status = 1
            continue
        results, missing = regrade(run, questions)
        if only:
            sys.stdout.write(f"{report.name} (solo {', '.join(only)}, sin reescribir) -> ")
            _write_summary(run.model, results, relevance, "")
            continue
        if missing:
            sys.stderr.write(f"{report}: preguntas que ya no están: {', '.join(missing)}\n")
        sys.stdout.write(f"{report.name} (respuestas leídas de {source}) -> ")
        _write_report(
            report.with_suffix(".md"), run.model, run.think, results, run.at, run.info, relevance
        )
    return status


def rag_index(
    full: bool,
    source: str | None,
    settings: Settings | None = None,
    *,
    drop_retired: bool = False,
) -> int:
    """rag-index / rag-update: index the RAG folder sources (app/rag/commands.py)."""
    from app.rag.commands import run

    try:
        settings = settings or get_settings()
    except ValidationError:
        sys.stderr.write(_INVALID_SETTINGS)
        return 1
    return asyncio.run(run(settings, full=full, only=source, drop_retired=drop_retired))


def _printable(text: str) -> str:
    """Fragment text without control characters (terminal escapes) before printing it."""
    return "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")


def _format_candidate(candidate: "Candidate", show_text: bool) -> str:
    score = "-" if candidate.score is None else f"{candidate.score:.2f}"
    semantic = "-" if candidate.semantic_rank is None else f"#{candidate.semantic_rank}"
    lexical = "-" if candidate.lexical_rank is None else f"#{candidate.lexical_rank}"
    anchors = ", ".join(sorted(candidate.anchors)) or "-"
    decision = f"pasa [{candidate.n}]" if candidate.dropped is None else f"cae: {candidate.dropped}"
    line = (
        f"- {candidate.source} · {_printable(candidate.path)}"
        f" · {_printable(candidate.heading) or '-'}\n"
        f"    similitud {score} · semántica {semantic} · léxica {lexical}"
        f" · RRF {candidate.rrf:.4f} · anclas: {anchors} · {decision}\n"
    )
    if show_text and candidate.body:
        line += "    " + _printable(" ".join(candidate.body.split())[:300]) + "\n"
    return line


def rag_search(
    question: str,
    lexical: bool,
    show_text: bool,
    settings: Settings | None = None,
    *,
    private: bool = False,
) -> int:
    """rag-search: run the hybrid search of a question over the public sources and print every
    candidate with the reason it is sent or not (calibration, docs/specs/rag-hybrid.md).

    Opens the index with its lock, so the backend must be stopped (like ``eval --rag on``).
    Fragment texts are printed only with ``show_text``. ``private`` adds the battery's invented
    writeup (never the real ones), like ``eval --private on``.
    """
    from app.adapters.rag.lock import IndexBusyError
    from app.core.errors import AppError
    from app.evals.rag import EvalRagError, eval_settings, open_eval_rag
    from app.rag.retrieval import RetrievalTrace, trace_retrieval

    try:
        settings = settings or get_settings()
    except ValidationError:
        sys.stderr.write(_INVALID_SETTINGS)
        return 1
    settings = eval_settings(settings, private=private)
    if not lexical:
        settings = settings.model_copy(update={"rag_lexical": False})

    async def run() -> RetrievalTrace:
        async with open_eval_rag(settings, private=private) as rag:
            # The same sources as the battery: the corrections are never searched.
            level: Visibility = "local" if private else "public"
            return await trace_retrieval(rag, question, settings, None, level=level)

    try:
        trace = asyncio.run(run())
    except IndexBusyError:
        sys.stderr.write(
            "El índice está en uso: rag-search necesita el backend parado, como rag-index.\n"
            "  Docker: docker compose stop backend && docker compose run --rm backend"
            ' python -m app.cli rag-search "..." && docker compose up -d backend\n'
        )
        return 1
    except (EvalRagError, OSError) as exc:
        sys.stderr.write(f"rag-search: {exc}\n")
        return 1
    except AppError as exc:
        sys.stderr.write(f"rag-search: {exc.message}\n")
        return 1

    out = sys.stdout
    out.write(
        f"Léxica: {trace.lexical} · contenido pegado: {trace.pasted_ratio:.0%}"
        f" (máx. {settings.rag_pasted_max_ratio:.0%})\n"
    )
    if trace.pasted_floor:
        out.write(
            "Sin fragmentos: el mensaje es sobre todo contenido pegado (RAG_PASTED_MAX_RATIO).\n"
        )
        return 0
    anchors = ", ".join(sorted(trace.anchors)) or "-"
    if trace.anchors_found is None:
        found = ""
    else:
        found = " (aparecen en las fuentes)" if trace.anchors_found else " (ninguna aparece)"
    out.write(f"Anclas de la petición: {anchors}{found}\n\nCandidatos ({len(trace.candidates)}):\n")
    for candidate in trace.candidates:
        out.write(_format_candidate(candidate, show_text))
    out.write(f"\nFragmentos que se enviarían ({len(trace.chunks)}):\n")
    for chunk in trace.chunks:
        out.write(
            f"[{chunk.n}] {chunk.source} · {_printable(chunk.path)} · {_printable(chunk.heading)}"
            f" · {chunk.score:.2f}\n"
        )
        if show_text:
            out.write(_printable(chunk.text.strip()) + "\n\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point of `python -m app.cli`; returns the process exit code."""
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    reset = sub.add_parser(
        "reset-password", help="Rescate: contraseña nueva (y usuario) del usuario de la app"
    )
    reset.add_argument("--username", help="Cambia también el nombre de usuario")
    sub.add_parser("hash-password", help="Obsoleto: genera AUTH_PASSWORD_HASH")
    sub.add_parser("session-secret", help="Obsoleto: genera SESSION_SECRET")
    dev = sub.add_parser("dev-login", help="Solo desarrollo: usuario local + tarjeta de acceso")
    dev.add_argument(
        "--force", action="store_true", help="Sustituir un usuario que no creó dev-login"
    )
    for name, help_text in (
        ("rag-index", "RAG: reconstruye desde cero las fuentes de RAG_SOURCES"),
        ("rag-update", "RAG: reindexa solo los ficheros que han cambiado"),
    ):
        rag = sub.add_parser(name, help=help_text)
        rag.add_argument("--source", help="Solo esta fuente (def.: todas)")
        rag.add_argument(
            "--drop-retired",
            action="store_true",
            help="Borra del índice las fuentes que no están en RAG_SOURCES, aunque esté vacío",
        )
    search = sub.add_parser(
        "rag-search", help="RAG: candidatos de una pregunta y por qué pasan o caen"
    )
    search.add_argument("question", help="La pregunta, entre comillas")
    search.add_argument(
        "--lexical", choices=["on", "off"], default="on", help="Búsqueda léxica (def.: on)"
    )
    search.add_argument(
        "--show-text", action="store_true", help="Muestra el texto de los fragmentos"
    )
    private_help = (
        "Añade la fuente evalfixture, un writeup inventado para la batería (def.: off). Nunca"
        " los writeups propios"
    )
    search.add_argument("--private", choices=["on", "off"], default="off", help=private_help)
    ev = sub.add_parser("eval", help="Batería de evaluación de respuestas (evals/questions.yaml)")
    ev.add_argument(
        "--models", nargs="+", help="Modelos, p. ej. qwen3.5:9b lmstudio/<id> groq/<id>"
    )
    ev.add_argument(
        "--list-models", action="store_true", help="Lista los modelos disponibles y sus ids"
    )
    ev.add_argument(
        "--recheck",
        nargs="+",
        type=Path,
        metavar="INFORME",
        help="Re-corrige informes ya hechos (.md o .json) sin llamar al modelo",
    )
    ev.add_argument("--think", choices=["on", "off"], help="Razonamiento de Ollama (def.: .env)")
    ev.add_argument(
        "--personality", help="Personalidad por defecto (id o nombre; def.: Mentor CTF)"
    )
    ev.add_argument("--questions", type=Path, default=EVALS_DIR / "questions.yaml")
    ev.add_argument("--out", type=Path, default=EVALS_DIR / "reports")
    ev.add_argument(
        "--only",
        nargs="+",
        help="Solo estos ids de pregunta (con --recheck, resume sin reescribir el informe)",
    )
    ev.add_argument(
        "--memory",
        choices=["fixed", "off"],
        default="fixed",
        help="Memoria de la batería: fixed (evals/memory.yaml, def.) u off. Nunca la real",
    )
    ev.add_argument("--memory-file", type=Path, default=EVALS_DIR / "memory.yaml")
    ev.add_argument(
        "--rag",
        choices=["on", "off"],
        default="off",
        help="RAG con las fuentes públicas del índice (def.: off). Nunca las correcciones",
    )
    ev.add_argument(
        "--private",
        choices=["on", "off"],
        default="off",
        help=f"{private_help}. Solo con modelos locales",
    )
    ev.add_argument(
        "--relevance-file",
        type=Path,
        default=EVALS_DIR / "rag-relevance.yaml",
        help="Etiquetas de fragmentos relevantes para las métricas del RAG",
    )
    ev.add_argument(
        "--long",
        action="store_true",
        help="Batería de conversaciones largas (evals/long-conversations.yaml), con --summary",
    )
    ev.add_argument(
        "--summary",
        choices=["on", "off"],
        default="on",
        help="Con --long: resumir el historial antiguo (def.) o recortarlo",
    )
    ev.add_argument("--passes", type=int, default=3, help="Con --long: veces que se pregunta")
    args = parser.parse_args(argv)
    if args.command == "eval" and args.list_models:
        return list_models()
    if args.command == "eval" and args.recheck:
        return recheck_evals(args.recheck, args.questions, args.relevance_file, args.only)
    if args.command == "eval":
        if not args.models:
            parser.error("eval necesita --models, --recheck o --list-models")
        if args.long:
            return run_long_evals(
                args.models,
                args.summary == "on",
                args.passes,
                args.personality,
                args.out,
                args.only,
                None if args.memory == "off" else args.memory_file,
            )
        return run_evals(
            args.models,
            args.think,
            args.personality,
            args.questions,
            args.out,
            args.only,
            None if args.memory == "off" else args.memory_file,
            args.rag == "on",
            args.relevance_file,
            args.private == "on",
        )
    if args.command == "rag-search":
        return rag_search(
            args.question, args.lexical == "on", args.show_text, private=args.private == "on"
        )
    if args.command in ("rag-index", "rag-update"):
        return rag_index(args.command == "rag-index", args.source, drop_retired=args.drop_retired)
    if args.command == "reset-password":
        return reset_password(args.username)
    if args.command == "hash-password":
        return hash_password()
    if args.command == "session-secret":
        return session_secret()
    return dev_login(force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
