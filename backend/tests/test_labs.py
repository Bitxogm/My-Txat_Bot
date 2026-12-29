"""Labs (docs/specs/lab-sessions.md): targets, chats, cloud models and deletion."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import httpx
import pytest
from fastapi import FastAPI

from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.database import MIGRATIONS, connect
from app.adapters.sqlite.labs import SqliteLabRepository
from app.core.errors import LabNotFoundError
from app.domain.lab.session import MAX_LABS, LabFields
from app.domain.lab.targets import parse_targets
from tests.conftest import TEST_USER_ID, FakeLLMProvider

CLOUD = "gpt-oss:120b-cloud"


def lab_body(**fields: Any) -> dict[str, Any]:
    return {
        "name": "Lab",
        "notes": "",
        "targets": [{"value": "10.10.11.0/24"}],
        "own_addresses": [],
    } | fields


async def create(client: httpx.AsyncClient, **fields: Any) -> dict[str, Any]:
    response = await client.post("/api/labs", json=lab_body(**fields))
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


async def new_chat(client: httpx.AsyncClient, lab_id: str | None, model: str = "m") -> str:
    response = await client.post("/api/conversations", json={"model": model, "lab_id": lab_id})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def send(client: httpx.AsyncClient, chat: str, **body: Any) -> httpx.Response:
    return await client.post(f"/api/conversations/{chat}/messages", json={"content": "hola"} | body)


def code(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


# --- the lab and its targets -----------------------------------------------------------------


async def test_a_lab_is_saved_in_its_canonical_form(client: httpx.AsyncClient) -> None:
    lab = await create(
        client,
        name="  Mi\u200b   lab ",
        notes=" una\nnota ",
        targets=[{"value": v} for v in ("10.0.0.1-50", "Caja.HTB", "caja.htb", "10.0.0.9")],
        own_addresses=["10.10.14.7", "10.10.14.7"],
    )

    assert lab["name"] == "Mi lab" and lab["notes"] == "una\nnota"
    assert [(t["kind"], t["value"]) for t in lab["targets"]] == [
        ("range", "10.0.0.1-10.0.0.50"),
        ("domain", "caja.htb"),
        ("ip", "10.0.0.9"),
    ]
    assert lab["own_addresses"] == ["10.10.14.7"]
    assert (await client.get(f"/api/labs/{lab['id']}")).json() == lab | {"conversations": []}
    assert (await client.get("/api/labs")).json() == {"labs": [lab]}


async def test_a_lab_can_have_no_targets(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/labs", json={"name": "Vacío"})
    assert response.status_code == 201
    assert response.json()["targets"] == []


@pytest.mark.parametrize(
    ("change", "status", "expected"),
    [
        ({"targets": [{"value": "10.0.0.1"}, {"value": "nada"}]}, 400, "LAB_HOST_INVALID"),
        ({"targets": [{"value": "10.0.0.1"}, {"value": "8.8.8.8"}]}, 400, "LAB_TARGET_UNCONFIRMED"),
        ({"own_addresses": ["10.10.14.0/24"]}, 400, "LAB_HOST_INVALID"),
        ({"targets": [{"value": f"10.0.0.{n}"} for n in range(1, 52)]}, 422, "VALIDATION_ERROR"),
        ({"own_addresses": [f"10.0.0.{n}" for n in range(1, 12)]}, 422, "VALIDATION_ERROR"),
        ({"name": " "}, 422, "VALIDATION_ERROR"),
        ({"notes": "a" * 4001}, 422, "VALIDATION_ERROR"),
        ({"local_only": False}, 422, "VALIDATION_ERROR"),
    ],
)
async def test_a_rejected_change_leaves_the_lab_as_it_was(
    client: httpx.AsyncClient, change: dict[str, Any], status: int, expected: str
) -> None:
    lab = await create(client)
    path = f"/api/labs/{lab['id']}"
    before = (await client.get(path)).json()

    response = await client.put(path, json=lab_body(name="Otro") | change)

    assert (response.status_code, code(response)) == (status, expected)
    assert (await client.get(path)).json() == before


async def test_the_error_says_the_position_and_not_the_value(client: httpx.AsyncClient) -> None:
    targets = [{"value": "10.0.0.1"}, {"value": "empresa.com"}]
    response = await client.post("/api/labs", json=lab_body(targets=targets))
    message = response.json()["error"]["message"]
    assert "Objetivo 2" in message and "empresa.com" not in message


async def test_a_confirmed_target_is_not_asked_again(client: httpx.AsyncClient) -> None:
    lab = await create(client, targets=[{"value": "8.8.8.8", "confirmed": True}])
    path = f"/api/labs/{lab['id']}"
    assert lab["targets"][0]["needs_confirmation"] is True

    kept = await client.put(path, json=lab_body(targets=[{"value": "8.8.8.8"}]))
    wider = await client.put(path, json=lab_body(targets=[{"value": "8.8.8.0/24"}]))

    assert kept.status_code == 200
    assert code(wider) == "LAB_TARGET_UNCONFIRMED"


async def test_a_replacement_has_to_be_whole(client: httpx.AsyncClient) -> None:
    lab = await create(client)
    response = await client.put(f"/api/labs/{lab['id']}", json={"name": "Otro"})
    assert response.status_code == 422


async def test_the_targets_change_all_at_once(db: aiosqlite.Connection) -> None:
    repo = SqliteLabRepository(db, TEST_USER_ID)
    old = LabFields("a", targets=parse_targets(f"10.0.0.{n}" for n in range(1, 51)))
    new = LabFields("b", targets=parse_targets(f"10.0.1.{n}" for n in range(1, 51)))
    lab = await repo.create(old)
    assert lab is not None
    seen: list[LabFields] = []

    async def watch() -> None:
        for _ in range(200):
            current = await repo.get(lab.id)
            assert current is not None
            seen.append(current.fields)

    async def change() -> None:
        for n in range(50):
            await repo.replace(lab.id, old if n % 2 else new)

    await asyncio.gather(watch(), change())

    assert all(fields in (old, new) for fields in seen)
    assert old in seen and new in seen


async def test_there_is_a_maximum_of_labs(
    client: httpx.AsyncClient, db: aiosqlite.Connection
) -> None:
    repo = SqliteLabRepository(db, TEST_USER_ID)
    created = await asyncio.gather(*(repo.create(LabFields(str(n))) for n in range(MAX_LABS + 5)))
    assert sum(lab is not None for lab in created) == MAX_LABS
    response = await client.post("/api/labs", json=lab_body())
    assert (response.status_code, code(response)) == (409, "LAB_LIMIT")


# --- its chats -------------------------------------------------------------------------------


async def test_a_lab_chat_is_in_both_lists(client: httpx.AsyncClient) -> None:
    lab = await create(client)
    chat, draft = await new_chat(client, lab["id"]), await new_chat(client, lab["id"])
    normal = await new_chat(client, None)
    for each in (chat, normal):
        assert (await send(client, each)).status_code == 200

    listed = {c["id"]: c for c in (await client.get("/api/conversations")).json()["conversations"]}
    detail = (await client.get(f"/api/labs/{lab['id']}")).json()

    assert set(listed) == {chat, normal}
    assert listed[chat]["lab"] == {"id": lab["id"], "name": "Lab"}
    assert listed[normal]["lab"] is None
    assert [c["id"] for c in detail["conversations"]] == [chat]
    assert detail["conversation_count"] == 2
    assert (await client.get(f"/api/conversations/{draft}")).json()["lab"]["id"] == lab["id"]


async def test_a_chat_never_changes_of_lab(
    client: httpx.AsyncClient, db: aiosqlite.Connection
) -> None:
    lab = await create(client)
    for lab_id in (lab["id"], None):
        chat = await new_chat(client, lab_id)
        assert (
            await client.patch(f"/api/conversations/{chat}", json={"lab_id": None})
        ).status_code == 422
        with pytest.raises(aiosqlite.IntegrityError):
            await db.execute(
                "UPDATE conversations SET lab_id = ? WHERE id = ?",
                (None if lab_id else lab["id"], chat),
            )


async def test_an_unknown_lab_is_404(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/conversations", json={"model": "m", "lab_id": "0" * 32})
    assert (response.status_code, code(response)) == (404, "LAB_NOT_FOUND")


async def test_the_repository_refuses_a_lab_that_is_gone(
    repo: SqliteConversationRepository,
) -> None:
    with pytest.raises(LabNotFoundError):
        await repo.create("t", "m", lab_id="0" * 32)
    assert (await repo.create("t", "m")).lab is None


# --- only local models -----------------------------------------------------------------------


@pytest.mark.parametrize("model", [CLOUD, "alias"])
async def test_a_lab_refuses_cloud_models(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider, model: str
) -> None:
    fake_llm.remote_models = {"alias"}
    lab = await create(client)
    body = {"model": model, "lab_id": lab["id"]}
    refused = await client.post("/api/conversations", json=body)
    chat = await new_chat(client, lab["id"])
    upload = await client.post(
        f"/api/conversations/{chat}/attachments", files={"file": ("a.txt", b"hola", "text/plain")}
    )

    sent = await send(client, chat, model=model, attachment_ids=[upload.json()["id"]])

    for response in (refused, sent):
        assert (response.status_code, code(response)) == (409, "LAB_LOCAL_ONLY")
    assert fake_llm.calls == []
    detail = (await client.get(f"/api/conversations/{chat}")).json()
    assert detail["messages"] == [] and detail["model"] == "m"
    files = (await client.get(f"/api/conversations/{chat}/attachments")).json()["attachments"]
    assert [f["sent"] for f in files] == [False]
    assert (await client.get(f"/api/labs/{lab['id']}")).json()["conversation_count"] == 1


async def test_a_model_that_becomes_a_cloud_alias_is_refused(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider
) -> None:
    lab = await create(client)
    chat = await new_chat(client, lab["id"])
    assert (await send(client, chat)).status_code == 200
    fake_llm.remote_models = {"m"}
    assert code(await send(client, chat)) == "LAB_LOCAL_ONLY"
    assert len(fake_llm.calls) == 1


async def test_an_alias_created_while_preparing_the_message_is_refused(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = await new_chat(client, (await create(client))["id"])

    async def supports_vision(model: str) -> bool:  # it runs after the first check
        fake_llm.remote_models = {model}
        return False

    monkeypatch.setattr(fake_llm, "supports_vision", supports_vision)
    assert code(await send(client, chat)) == "LAB_LOCAL_ONLY"
    assert fake_llm.calls == []
    assert (await client.get(f"/api/conversations/{chat}")).json()["messages"] == []


async def test_a_chat_without_a_lab_does_not_change(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider
) -> None:
    await create(client, notes="secreto del lab")
    in_lab = await new_chat(client, (await create(client))["id"])
    normal = await new_chat(client, None)
    await send(client, in_lab)
    await send(client, normal)
    assert fake_llm.calls[0] == fake_llm.calls[1]
    assert "secreto del lab" not in "\n".join(m.content for m in fake_llm.calls[1][1])

    assert (await send(client, normal, model=CLOUD)).status_code == 200


# --- deleting it -----------------------------------------------------------------------------


async def test_deleting_a_lab_takes_its_chats_and_files(
    app: FastAPI, client: httpx.AsyncClient, db: aiosqlite.Connection, tmp_path: Path
) -> None:
    cancelled: list[str] = []

    async def cancel(conversation_id: str) -> None:
        cancelled.append(conversation_id)

    def on_disk() -> int:
        return sum(p.is_file() for p in (tmp_path / "uploads").rglob("*"))

    lab, other = await create(client), await create(client, name="Otro")
    chats = [await new_chat(client, lab["id"]) for _ in range(2)]
    kept = [await new_chat(client, other["id"]), await new_chat(client, None)]
    for chat in (*chats, *kept):
        files = {"file": ("a.txt", b"hola", "text/plain")}
        upload = await client.post(f"/api/conversations/{chat}/attachments", files=files)
        assert upload.status_code == 201
        await send(client, chat, attachment_ids=[upload.json()["id"]])
    assert on_disk() == 4
    app.state.summarizer = SimpleNamespace(cancel=cancel)
    path = f"/api/labs/{lab['id']}"

    assert (await client.delete(path)).status_code == 422
    wrong = await client.delete(f"{path}?conversations=1")
    assert (wrong.status_code, code(wrong)) == (409, "LAB_CHANGED")
    assert on_disk() == 4 and cancelled == []
    assert (await client.get(path)).json()["conversation_count"] == 2

    assert (await client.delete(f"{path}?conversations=2")).status_code == 204

    assert (await client.get(path)).status_code == 404
    assert set(cancelled) == set(chats)
    assert on_disk() == 2
    for table, column in (("conversations", "id"), ("messages", "conversation_id")):
        async with db.execute(f"SELECT DISTINCT {column} FROM {table}") as cursor:  # noqa: S608
            assert {row[0] for row in await cursor.fetchall()} == set(kept)
    async with db.execute("SELECT DISTINCT lab_id FROM lab_hosts") as cursor:
        assert [row[0] for row in await cursor.fetchall()] == [other["id"]]


async def test_a_chat_created_while_confirming_stops_the_deletion(
    db: aiosqlite.Connection, repo: SqliteConversationRepository
) -> None:
    labs = SqliteLabRepository(db, TEST_USER_ID)
    lab = await labs.create(LabFields("a"))
    assert lab is not None
    first = await repo.create("t", "m", lab_id=lab.id)
    assert await labs.delete(lab.id, [], []) is False
    second = await repo.create("t", "m", lab_id=lab.id)
    await repo.delete(first.id)
    assert await labs.delete(lab.id, [first.id], []) is False  # as many, but not the same
    assert await labs.get(lab.id) is not None
    assert await labs.delete(lab.id, [second.id], []) is True


async def test_a_file_uploaded_while_deleting_is_not_left_on_disk(
    app: FastAPI, client: httpx.AsyncClient, tmp_path: Path
) -> None:
    lab = await create(client)
    chat = await new_chat(client, lab["id"])
    calls: list[str] = []

    async def cancel(conversation_id: str) -> None:
        calls.append(conversation_id)
        if len(calls) == 1:
            files = {"file": ("a.txt", b"hola", "text/plain")}
            path = f"/api/conversations/{conversation_id}/attachments"
            assert (await client.post(path, files=files)).status_code == 201

    app.state.summarizer = SimpleNamespace(cancel=cancel)
    assert (await client.delete(f"/api/labs/{lab['id']}?conversations=1")).status_code == 204
    assert calls == [chat, chat]
    assert not [p for p in (tmp_path / "uploads").rglob("*") if p.is_file()]


async def test_a_file_the_deletion_did_not_see_stops_it(
    client: httpx.AsyncClient, db: aiosqlite.Connection
) -> None:
    lab = await create(client)
    chat = await new_chat(client, lab["id"])
    files = {"file": ("a.txt", b"hola", "text/plain")}
    await client.post(f"/api/conversations/{chat}/attachments", files=files)
    assert await SqliteLabRepository(db, TEST_USER_ID).delete(lab["id"], [chat], []) is False


# --- other users -----------------------------------------------------------------------------


async def test_a_lab_of_another_user_cannot_be_used(
    client: httpx.AsyncClient, db: aiosqlite.Connection, app: FastAPI, make_client: Any
) -> None:
    lab = await create(client)
    async with make_client(app) as intruder:
        account = {"username": "eva", "password": "una contraseña larga"}
        assert (await intruder.post("/api/auth/sign-up", json=account)).status_code == 201
        response = await intruder.post(
            "/api/conversations", json={"model": "m", "lab_id": lab["id"]}
        )
        assert (response.status_code, code(response)) == (404, "LAB_NOT_FOUND")
        eva = (await intruder.get("/api/auth/me")).json()["id"]

    with pytest.raises(LabNotFoundError):
        await SqliteConversationRepository(db, eva).create("t", "m", lab_id=lab["id"])
    labs = SqliteLabRepository(db, eva)
    assert await labs.replace(lab["id"], LabFields("robado")) is None
    assert await labs.delete(lab["id"], [], []) is False
    assert await labs.conversation_ids(lab["id"]) == []
    with pytest.raises(aiosqlite.IntegrityError):  # the database refuses it by itself too
        await db.execute(
            "INSERT INTO conversations (id, title, model, created_at, updated_at, user_id, lab_id)"
            " VALUES ('x', 't', 'm', '', '', ?, ?)",
            (eva, lab["id"]),
        )
    assert (await client.get(f"/api/labs/{lab['id']}")).json()["name"] == "Lab"


# --- updating from v0.7.0 --------------------------------------------------------------------


async def test_the_migration_keeps_the_chats(tmp_path: Path) -> None:
    path = str(tmp_path / "old.db")
    old = await aiosqlite.connect(path)
    for version, sql in enumerate(MIGRATIONS[:11], start=1):
        await old.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
    await old.executescript(
        "INSERT INTO users (id, username, username_key, password_hash, recovery_hash, is_owner,"
        " created_at, password_changed_at) VALUES ('u', 'void', 'void', '-', '-', 1, '', '');"
        "INSERT INTO conversations (id, title, model, created_at, updated_at, user_id) VALUES"
        " ('c', 'Vieja', 'm', '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00', 'u');"
        "INSERT INTO messages (conversation_id, role, content, status, created_at)"
        " VALUES ('c', 'user', 'hola', 'done', '2026-12-01T00:00:00+00:00');"
    )
    await old.close()

    db = await connect(path)
    try:
        [chat] = await SqliteConversationRepository(db, "u").list_all()
        assert (chat.id, chat.title, chat.lab) == ("c", "Vieja", None)
        assert len(await SqliteConversationRepository(db, "u").messages("c")) == 1
        async with db.execute("PRAGMA foreign_key_check") as cursor:
            assert await cursor.fetchall() == []
    finally:
        await db.close()
