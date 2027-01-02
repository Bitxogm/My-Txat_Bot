"""Each user sees only what is theirs (ADR-032), tried on every endpoint of the API.

`CASES` has every protected route: one that is added and not tried here fails the first test.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import httpx
import pytest
from fastapi import FastAPI

from app.adapters.sqlite.attachments import SqliteAttachmentRepository
from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.database import MIGRATIONS, connect
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.adapters.sqlite.memories import SqliteAppSettingsRepository, SqliteMemoryRepository
from app.adapters.sqlite.users import SqliteSessionRepository, SqliteUserRepository
from app.core.auth import AuthService
from app.domain.user import ALL_USERS
from app.rag.corrections import sync_corrections
from tests.conftest import CHEAP_HASHER, TEST_USER_ID, FakeLLMProvider, make_settings, with_auth
from tests.image_fixtures import png
from tests.test_feedback_api import ask, conversation
from tests.test_rag_indexing import FakeEmbedder
from tests.test_rag_local import MODEL, WRITEUPS, build, frag, settings_for, with_writeups
from tests.test_rag_local import SECRET as WRITEUP_SECRET

PUBLIC = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/sign-up"),
    ("POST", "/api/auth/sign-in"),
    ("POST", "/api/auth/recover"),
}
SECRET = "SECRETO-DE-VOID"
SOURCE = {"name": SECRET, "url": "https://void.example.com/", "category": "username"}
C, A = "/api/conversations/{conversation_id}", "/attachments/{attachment_id}"
L = "/api/labs/{lab_id}"
P, S = "/api/personalities/{personality_id}", "/api/osint-sources/{source_id}"

# What an intruder with a session gets: a 404 on what belongs to somebody else, as if it didn't
# exist, or an answer that is only about them.
CASES: dict[tuple[str, str], tuple[int, Any]] = {
    ("GET", "/api/auth/me"): (200, None),
    ("POST", "/api/auth/sign-out"): (204, None),
    ("GET", "/api/auth/sessions"): (200, None),
    ("DELETE", "/api/auth/sessions"): (204, None),
    ("DELETE", "/api/auth/sessions/{session_id}"): (404, None),
    ("POST", "/api/auth/recovery-code"): (403, {"current_password": "no es la suya"}),
    ("POST", "/api/auth/password"): (
        403,
        {"current_password": "no es la suya", "new_password": "una contraseña larga"},
    ),
    ("GET", "/api/models"): (200, None),
    ("GET", "/api/models/on-cpu"): (200, None),
    ("POST", "/api/chat"): (200, {"model": "m", "messages": [{"role": "user", "content": "a"}]}),
    ("GET", "/api/conversations"): (200, None),
    ("POST", "/api/conversations"): (201, {"model": "m"}),
    ("GET", C): (404, None),
    ("PATCH", C): (404, {"title": "robada", "personality_id": "builtin-osint"}),
    ("DELETE", C): (404, None),
    ("GET", f"{C}/summary"): (404, None),
    ("DELETE", f"{C}/summary"): (404, None),
    ("POST", f"{C}/messages"): (404, {"content": "hola"}),
    ("GET", f"{C}/attachments"): (404, None),
    ("POST", f"{C}/attachments"): (404, "file"),
    ("DELETE", f"{C}{A}"): (404, None),
    ("GET", f"{C}{A}/content"): (404, None),
    ("PUT", "/api/messages/{message_id}/feedback"): (404, {"rating": 1}),
    ("DELETE", "/api/messages/{message_id}/feedback"): (404, None),
    ("GET", "/api/feedback"): (200, None),
    ("GET", "/api/feedback/export"): (200, None),
    ("GET", "/api/feedback/rag-settings"): (200, None),
    ("PUT", "/api/feedback/rag-settings"): (200, {"send_private_to_remote": False}),
    ("GET", "/api/labs"): (200, None),
    ("POST", "/api/labs"): (201, {"name": "Mío"}),
    ("GET", L): (404, None),
    ("PUT", L): (404, {"name": "robado", "notes": "", "targets": [], "own_addresses": []}),
    ("DELETE", L): (404, "conversations=1"),
    ("GET", "/api/memories"): (200, None),
    ("POST", "/api/memories"): (201, {"category": "level", "text": "mía"}),
    ("PUT", "/api/memories/settings"): (200, {"send_to_remote": False}),
    ("PUT", "/api/memories/{memory_id}"): (
        404,
        {"category": "level", "text": "robada", "is_active": True},
    ),
    ("DELETE", "/api/memories/{memory_id}"): (404, None),
    ("GET", "/api/personalities"): (200, None),
    ("POST", "/api/personalities"): (
        201,
        {"name": "Mía", "icon": "bot", "system_prompt": "Sé breve."},
    ),
    ("GET", P): (404, None),
    ("PATCH", P): (404, {"name": "robada"}),
    ("DELETE", P): (404, None),
    ("POST", f"{P}/duplicate"): (404, None),
    ("GET", "/api/osint-sources"): (200, None),
    ("POST", "/api/osint-sources"): (201, {**SOURCE, "name": "Mía"}),
    ("PUT", S): (404, {**SOURCE, "is_active": False}),
    ("POST", f"{S}/toggle"): (404, None),
    ("DELETE", S): (404, None),
}


def api_routes(app: FastAPI) -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }


@pytest.fixture
async def intruder(
    app: FastAPI, make_client: Callable[[FastAPI], httpx.AsyncClient]
) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(app) as client:
        response = await client.post(
            "/api/auth/sign-up", json={"username": "eva", "password": "una contraseña larga"}
        )
        assert response.status_code == 201
        yield client


@pytest.fixture
async def victim(client: httpx.AsyncClient, fake_llm: FakeLLMProvider) -> dict[str, str]:
    """One of each thing, all with the same word inside; the ids by their name in the routes."""
    fake_llm.chunks = [f"respuesta {SECRET}"]
    target = {"value": "10.10.11.0/24"}
    lab = await client.post(
        "/api/labs", json={"name": SECRET, "notes": SECRET, "targets": [target]}
    )
    assert lab.status_code == 201, lab.text
    lab_id = lab.json()["id"]
    chat = (await client.post("/api/conversations", json={"model": "m", "lab_id": lab_id})).json()[
        "id"
    ]
    upload = await client.post(
        f"/api/conversations/{chat}/attachments",
        files={"file": (f"{SECRET}.png", png(), "image/png")},
    )
    assert upload.status_code == 201, upload.text
    sent = await client.post(f"/api/conversations/{chat}/messages", json={"content": SECRET})
    assert sent.status_code == 200
    message = (await client.get(f"/api/conversations/{chat}")).json()["messages"][-1]["id"]
    rated = await client.put(
        f"/api/messages/{message}/feedback", json={"rating": -1, "correction": SECRET}
    )
    memory = await client.post("/api/memories", json={"category": "level", "text": SECRET})
    personality = await client.post(
        "/api/personalities", json={"name": SECRET, "icon": "bot", "system_prompt": SECRET}
    )
    source = await client.post("/api/osint-sources", json=SOURCE)
    for response in (rated, memory, personality, source):
        assert response.status_code in (200, 201), response.text
    await client.put("/api/memories/settings", json={"send_to_remote": True})
    await client.put("/api/feedback/rag-settings", json={"send_private_to_remote": True})
    return {
        "session_id": (await client.get("/api/auth/sessions")).json()["sessions"][0]["id"],
        "conversation_id": chat,
        "lab_id": lab_id,
        "attachment_id": upload.json()["id"],
        "message_id": str(message),
        "memory_id": memory.json()["id"],
        "personality_id": personality.json()["id"],
        "source_id": source.json()["id"],
    }


async def everything(client: httpx.AsyncClient, ids: dict[str, str]) -> list[Any]:
    paths = [
        "/api/auth/sessions",
        "/api/conversations",
        f"/api/conversations/{ids['conversation_id']}",
        f"/api/conversations/{ids['conversation_id']}/attachments",
        "/api/labs",
        f"/api/labs/{ids['lab_id']}",
        "/api/feedback",
        "/api/feedback/rag-settings",
        "/api/memories",
        "/api/personalities",
        "/api/osint-sources",
    ]
    result = []
    for path in paths:
        response = await client.get(path)
        assert response.status_code == 200, path
        result.append(response.json())
    return result


async def request(
    client: httpx.AsyncClient, method: str, path: str, ids: dict[str, str], body: Any
) -> httpx.Response:
    if body == "file":
        files = {"file": ("a.txt", b"hola", "text/plain")}
        return await client.request(method, path.format(**ids), files=files)
    if isinstance(body, str):
        return await client.request(method, f"{path.format(**ids)}?{body}")
    return await client.request(method, path.format(**ids), json=body)


def test_every_route_is_tried(app: FastAPI) -> None:
    assert api_routes(app) ^ (PUBLIC | set(CASES)) == set()


@pytest.mark.parametrize(("method", "path"), list(CASES))
async def test_without_a_session_everything_is_401(
    anon_client: httpx.AsyncClient, method: str, path: str
) -> None:
    ids = dict.fromkeys(
        ("session_id", "conversation_id", "attachment_id", "memory_id", "lab_id"), "0" * 32
    ) | {"message_id": "1", "personality_id": "0" * 32, "source_id": "0" * 32}

    response = await request(anon_client, method, path, ids, CASES[method, path][1])

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(("method", "path"), list(CASES))
async def test_nothing_of_another_user_is_seen_or_changed(
    client: httpx.AsyncClient,
    intruder: httpx.AsyncClient,
    victim: dict[str, str],
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    before = await everything(client, victim)
    files = sorted(p.name for p in (tmp_path / "uploads").rglob("*") if p.is_file())
    status, body = CASES[method, path]

    response = await request(intruder, method, path, victim, body)

    assert response.status_code == status, response.text
    # The stateless chat answers what the fake model says to everybody.
    if path != "/api/chat":
        assert SECRET not in response.text
    for thing in ("conversation_id", "attachment_id", "memory_id", "session_id", "lab_id"):
        assert victim[thing] not in response.text
    assert await everything(client, victim) == before
    assert sorted(p.name for p in (tmp_path / "uploads").rglob("*") if p.is_file()) == files


async def test_the_lists_of_a_new_user_are_empty(
    intruder: httpx.AsyncClient, victim: dict[str, str]
) -> None:
    assert (await intruder.get("/api/conversations")).json()["conversations"] == []
    assert (await intruder.get("/api/labs")).json() == {"labs": []}
    memories = (await intruder.get("/api/memories")).json()
    assert memories["memories"] == [] and memories["send_to_remote"] is False
    assert (await intruder.get("/api/feedback")).json() == {"items": [], "total": 0}
    assert (await intruder.get("/api/feedback/export")).text == ""
    settings = (await intruder.get("/api/feedback/rag-settings")).json()
    assert settings == {"send_private_to_remote": False}
    personalities = (await intruder.get("/api/personalities")).json()["personalities"]
    assert personalities and all(p["builtin"] for p in personalities)
    sources = (await intruder.get("/api/osint-sources")).json()["sources"]
    assert sources and all(s["builtin"] and s["is_active"] for s in sources)
    assert len((await intruder.get("/api/auth/sessions")).json()["sessions"]) == 1


async def test_nothing_of_another_user_reaches_the_model(
    intruder: httpx.AsyncClient, victim: dict[str, str], fake_llm: FakeLLMProvider
) -> None:
    fake_llm.chunks = ["ok"]
    chat = await intruder.post(
        "/api/conversations", json={"model": "m", "personality_id": "builtin-auditor-huella"}
    )
    assert chat.status_code == 201, chat.text
    fake_llm.calls.clear()
    path = f"/api/conversations/{chat.json()['id']}/messages"
    assert (await intruder.post(path, json={"content": "hola"})).status_code == 200

    [(_, messages)] = fake_llm.calls
    assert SECRET not in "\n".join(m.content for m in messages)


async def test_the_personality_and_files_of_another_user_cannot_be_used(
    intruder: httpx.AsyncClient, victim: dict[str, str]
) -> None:
    personality = victim["personality_id"]
    created = await intruder.post(
        "/api/conversations", json={"model": "m", "personality_id": personality}
    )
    assert created.status_code == 404
    mine = (await intruder.post("/api/conversations", json={"model": "m"})).json()["id"]
    changed = await intruder.patch(
        f"/api/conversations/{mine}", json={"personality_id": personality}
    )
    assert changed.status_code == 404
    sent = await intruder.post(
        f"/api/conversations/{mine}/messages",
        json={"content": "hola", "attachment_ids": [victim["attachment_id"]]},
    )
    assert sent.status_code == 404
    image = f"/api/conversations/{mine}/attachments/{victim['attachment_id']}/content"
    assert (await intruder.get(image)).status_code == 404
    rated = await intruder.get(f"/api/feedback?conversation_id={victim['conversation_id']}")
    assert rated.json()["total"] == 0


async def test_each_user_switches_the_builtin_sources_apart(
    client: httpx.AsyncClient, intruder: httpx.AsyncClient
) -> None:
    source = (await client.get("/api/osint-sources")).json()["sources"][0]
    path = f"/api/osint-sources/{source['id']}/toggle"

    assert (await client.post(path)).json()["is_active"] is False
    assert (await intruder.get("/api/osint-sources")).json()["sources"][0]["is_active"] is True
    assert (await intruder.post(path)).json()["is_active"] is False
    assert (await client.post(path)).json()["is_active"] is True
    assert (await intruder.get("/api/osint-sources")).json()["sources"][0]["is_active"] is False


async def test_deleting_somebody_elses_chat_does_not_stop_its_summary(
    app: FastAPI, intruder: httpx.AsyncClient, victim: dict[str, str]
) -> None:
    cancelled: list[str] = []

    async def cancel(conversation_id: str) -> None:
        cancelled.append(conversation_id)

    app.state.summarizer = SimpleNamespace(cancel=cancel)
    path = f"/api/conversations/{victim['conversation_id']}"
    assert (await intruder.delete(path)).status_code == 404
    assert (await intruder.delete(f"{path}/summary")).status_code == 404
    assert cancelled == []


async def test_repositories_do_not_write_in_another_users_chat(
    db: aiosqlite.Connection, victim: dict[str, str]
) -> None:
    chat = victim["conversation_id"]
    with pytest.raises(aiosqlite.IntegrityError):
        await SqliteConversationRepository(db, "eva").add_message(chat, "user", "x", "done")
    rating = await SqliteFeedbackRepository(db, ALL_USERS).get_by_message(int(victim["message_id"]))
    assert rating is not None
    with pytest.raises(aiosqlite.IntegrityError):
        await SqliteFeedbackRepository(db, "eva").upsert(
            rating.message_id, chat, 1, (), None, rating.turn
        )
    files = SqliteAttachmentRepository(db, "eva")
    assert await files.storage_keys(chat) == [] and await files.storage_keys() == []
    assert await files.count_unsent(chat) == 0


async def test_nothing_is_created_without_an_owner(db: aiosqlite.Connection) -> None:
    with pytest.raises(ValueError, match="all users"):
        await SqliteConversationRepository(db, ALL_USERS).create("t", "m")
    with pytest.raises(ValueError, match="all users"):
        await SqliteMemoryRepository(db, ALL_USERS).create("level", "x", True)


async def test_data_without_an_owner_is_seen_by_nobody_until_the_first_sign_up() -> None:
    db = await connect(":memory:")
    await db.execute(
        "INSERT INTO conversations (id, title, model, created_at, updated_at)"
        " VALUES ('c', 'T', 'm', '2026-12-01', '2026-12-01')"
    )
    assert await SqliteConversationRepository(db, "").get("c") is None
    assert await SqliteConversationRepository(db, TEST_USER_ID).get("c") is None
    await db.close()


# --- the knowledge base ----------------------------------------------------------------------


async def test_the_writeups_are_only_searched_for_the_owner(
    app: FastAPI,
    client: httpx.AsyncClient,
    intruder: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app.state.rag = await with_writeups(tmp_path)
    app.state.rag.corrections = SimpleNamespace(schedule=lambda: None)
    app.state.settings = settings_for(tmp_path, monkeypatch, env=WRITEUPS)

    for user, sees in ((client, True), (intruder, False)):
        fake_llm.calls.clear()
        await ask(user, await conversation(user), "¿vsftpd 2.3.4?")
        sent = "\n".join(m.content for m in fake_llm.calls[-1][1])
        assert "vsftpd 2.3.4 abre una shell" in sent  # the public source, for both
        assert (WRITEUP_SECRET in sent) is sees


async def test_a_correction_only_helps_its_author(
    app: FastAPI,
    db: aiosqlite.Connection,
    client: httpx.AsyncClient,
    intruder: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app.state.rag = await build(tmp_path, {"hacktricks": [frag("ftp#0", 0.5, "texto", "FTP")]})
    app.state.rag.corrections = SimpleNamespace(schedule=lambda: None)
    # The fake vectors depend on the length of the text: any score will do.
    app.state.settings = settings_for(
        tmp_path, monkeypatch, rag_min_score=0.0, rag_strong_score=0.0
    )
    reply = await ask(client, await conversation(client), "¿vsftpd?")
    rated = await client.put(
        f"/api/messages/{reply}/feedback", json={"rating": -1, "correction": f"{SECRET} vsftpd"}
    )
    assert rated.status_code == 200
    everyones = SqliteFeedbackRepository(db, ALL_USERS)
    await sync_corrections(everyones, FakeEmbedder(MODEL), app.state.rag.index, full=True)

    for user, sees in ((client, True), (intruder, False)):
        fake_llm.calls.clear()
        await ask(user, await conversation(user), "¿vsftpd?")
        assert (SECRET in "\n".join(m.content for m in fake_llm.calls[-1][1])) is sees


# --- updating from v0.6.1 --------------------------------------------------------------------

OLD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aHVlbGxhLXZpZWphLWRlLXBydWViYQ"


async def old_database(path: Path) -> None:
    """Schema 10 (v0.6.1) with the login user and one of each personal thing."""
    db = await aiosqlite.connect(path)
    for version, sql in enumerate(MIGRATIONS[:10], start=1):
        await db.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
    now = "'2026-12-01T00:00:00.000000+00:00'"
    script = (
        "INSERT INTO auth_user (id, username, password_hash, password_changed_at)"  # noqa: S608
        f" VALUES (1, 'viejo', '{OLD_HASH}', {now});"
        "INSERT INTO conversations (id, title, model, created_at, updated_at)"
        f" VALUES ('c', 'Vieja', 'm', {now}, {now});"
        "INSERT INTO messages (conversation_id, role, content, status, created_at)"
        f" VALUES ('c', 'user', 'hola', 'done', {now});"
        "INSERT INTO memories (id, category, text, is_active, created_at, updated_at)"
        f" VALUES ('m', 'level', 'vieja', 1, {now}, {now});"
        "INSERT INTO app_settings (key, value) VALUES ('memory_to_remote', 'true');"
    )
    await db.executescript(script)
    await db.close()


def holds_old_hash(folder: Path) -> bool:
    return any(OLD_HASH.encode() in file.read_bytes() for file in folder.glob("old.db*"))


async def test_the_first_account_takes_what_there_was_and_the_old_password_leaves_the_disk(
    app: FastAPI, make_client: Callable[[FastAPI], httpx.AsyncClient], tmp_path: Path
) -> None:
    path = tmp_path / "old.db"
    await old_database(path)
    assert holds_old_hash(tmp_path)

    db = await connect(str(path))
    try:
        assert not holds_old_hash(tmp_path)
        app.state.conversations = SqliteConversationRepository(db, ALL_USERS)
        app.state.memories = SqliteMemoryRepository(db, ALL_USERS)
        app.state.app_settings = SqliteAppSettingsRepository(db, ALL_USERS)
        await with_auth(app, db)
        async with make_client(app) as first, make_client(app) as second:
            assert (await first.get("/api/auth/status")).json() == {"has_accounts": False}
            for user, name, there in ((first, "uno", 1), (second, "dos", 0)):
                body = {"username": name, "password": "una contraseña larga"}
                assert (await user.post("/api/auth/sign-up", json=body)).status_code == 201
                chats = (await user.get("/api/conversations")).json()["conversations"]
                memories = (await user.get("/api/memories")).json()
                assert len(chats) == there
                assert [m["text"] for m in memories["memories"]].count("vieja") == there
                assert memories["send_to_remote"] is bool(there)
        async with db.execute("PRAGMA foreign_key_check") as cursor:
            assert await cursor.fetchall() == []
    finally:
        await db.close()


async def test_two_simultaneous_first_accounts_have_one_owner() -> None:
    db = await connect(":memory:")
    users = SqliteUserRepository(db)
    service = AuthService(make_settings(), users, SqliteSessionRepository(db), CHEAP_HASHER)
    await asyncio.gather(
        *(
            service.sign_up(name, "una contraseña larga", device="", remember=False)
            for name in ("uno", "dos")
        )
    )
    async with db.execute("SELECT SUM(is_owner), COUNT(*) FROM users") as cursor:
        row = await cursor.fetchone()
    assert row is not None and tuple(row) == (1, 2)
    await db.close()
