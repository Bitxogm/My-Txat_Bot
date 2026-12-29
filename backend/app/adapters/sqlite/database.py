"""SQLite connection and schema: append-only migrations tracked with PRAGMA user_version."""

import logging
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

# Append-only: each entry upgrades the schema by one version (PRAGMA user_version).
MIGRATIONS: list[str] = [
    """
    CREATE TABLE conversations (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        model TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_conversations_updated ON conversations (updated_at DESC);
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant')),
        content TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('done', 'stopped', 'error')),
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_messages_conversation ON messages (conversation_id, id);
    """,
    # v2: personalities (ADR-013). Conversations keep a snapshot of the personality they were
    # created with; old conversations get NULL/'' (base layer only, model defaults).
    """
    CREATE TABLE personalities (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        icon TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        system_prompt TEXT NOT NULL,
        temperature REAL,
        top_p REAL,
        num_ctx INTEGER,
        default_model TEXT,
        builtin INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0, 1)),
        position INTEGER NOT NULL DEFAULT 1000,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    ALTER TABLE conversations ADD COLUMN personality_id TEXT
        REFERENCES personalities (id) ON DELETE SET NULL;
    ALTER TABLE conversations ADD COLUMN personality_name TEXT;
    ALTER TABLE conversations ADD COLUMN personality_icon TEXT;
    ALTER TABLE conversations ADD COLUMN system_prompt TEXT NOT NULL DEFAULT '';
    ALTER TABLE conversations ADD COLUMN temperature REAL;
    ALTER TABLE conversations ADD COLUMN top_p REAL;
    ALTER TABLE conversations ADD COLUMN num_ctx INTEGER;
    """,
    # v3: OSINT source catalog (ADR-014). The category is validated in code (domain/osint.py)
    # so adding one doesn't need a migration.
    """
    CREATE TABLE osint_sources (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        url TEXT NOT NULL,
        category TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        requires_api_key INTEGER NOT NULL DEFAULT 0 CHECK (requires_api_key IN (0, 1)),
        requires_payment INTEGER NOT NULL DEFAULT 0 CHECK (requires_payment IN (0, 1)),
        builtin INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0, 1)),
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        position INTEGER NOT NULL DEFAULT 1000,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_osint_sources_category ON osint_sources (category);
    """,
    # v4: file attachments (ADR-015). The bytes live in data/uploads under storage_key; the
    # extracted text is kept here. message_id is NULL until the file is sent with a message.
    """
    CREATE TABLE attachments (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
        message_id INTEGER REFERENCES messages (id) ON DELETE CASCADE,
        filename TEXT NOT NULL,
        mime TEXT NOT NULL,
        kind TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        storage_key TEXT NOT NULL UNIQUE,
        text TEXT NOT NULL DEFAULT '',
        truncated INTEGER NOT NULL DEFAULT 0 CHECK (truncated IN (0, 1)),
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_attachments_conversation ON attachments (conversation_id);
    CREATE INDEX idx_attachments_message ON attachments (message_id);
    """,
    # v5: ratings of the assistant's replies (ADR-024). Each reply now records the model, its
    # provider and the base layer fingerprint it was generated with (NULL on older replies and
    # on user messages). A rating keeps a copy of the turn as it was when rated.
    """
    ALTER TABLE messages ADD COLUMN model TEXT;
    ALTER TABLE messages ADD COLUMN provider TEXT;
    ALTER TABLE messages ADD COLUMN base_prompt_version TEXT;
    CREATE TABLE message_feedback (
        id TEXT PRIMARY KEY,
        message_id INTEGER NOT NULL UNIQUE REFERENCES messages (id) ON DELETE CASCADE,
        conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
        rating INTEGER NOT NULL CHECK (rating IN (-1, 1)),
        reasons TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(reasons)),
        correction TEXT,
        question TEXT NOT NULL,
        question_files TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(question_files)),
        answer TEXT NOT NULL,
        model TEXT NOT NULL,
        model_approximate INTEGER NOT NULL DEFAULT 0 CHECK (model_approximate IN (0, 1)),
        provider TEXT,
        personality_id TEXT,
        personality_name TEXT,
        base_prompt_version TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_feedback_conversation ON message_feedback (conversation_id);
    CREATE INDEX idx_feedback_created ON message_feedback (created_at DESC);
    """,
    # v6: persistent memory (ADR-025) and settings changed from the UI. The environment rule
    # that was in the base layer becomes an editable memory, created once: deleting it is final.
    # Its text must stay equal to domain/memory.py DEFAULT_ENVIRONMENT_MEMORY (tested).
    """
    CREATE TABLE memories (
        id TEXT PRIMARY KEY,
        category TEXT NOT NULL
            CHECK (category IN ('environment', 'level', 'preferences', 'in_progress')),
        text TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        archived_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE app_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    INSERT INTO memories (id, category, text, is_active, created_at, updated_at) VALUES (
        'memory-environment',
        'environment',
        'Uso Kali Linux / Ubuntu con zsh. Instalo con apt y el nombre exacto del paquete Debian.'
        || ' No quiero Homebrew ni instrucciones de macOS/Windows salvo que las pida.',
        1,
        strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'),
        strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now')
    );
    """,
    # v7: which memories each reply had (ADR-025), copied into its rating. JSON list of
    # {category, text}; NULL = saved before this was recorded, [] = answered without memory.
    """
    ALTER TABLE messages ADD COLUMN memories TEXT;
    ALTER TABLE message_feedback ADD COLUMN memories TEXT;
    """,
    # v8: the login user lives in the database (ADR-026). One row at most (id = 1), so two
    # concurrent sign-ups can't create two users. The generated session secret, when
    # SESSION_SECRET is not set, goes to app_settings under the key "session_secret".
    """
    CREATE TABLE auth_user (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        username TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        created_by_dev_login INTEGER NOT NULL DEFAULT 0 CHECK (created_by_dev_login IN (0, 1)),
        password_changed_at TEXT NOT NULL
    );
    """,
    # v9: RAG (ADR-027, docs/specs/rag.md). The per-conversation switch (on by default) and the
    # fragments each reply was sent, copied into its rating: JSON list of {n, source,
    # visibility, path, heading, url, score, source_version}, never the text; NULL = saved
    # before this was recorded, [] = answered without fragments. The cloud switch for private
    # sources goes to app_settings under "rag_private_to_remote".
    """
    ALTER TABLE conversations ADD COLUMN rag_enabled INTEGER NOT NULL DEFAULT 1
        CHECK (rag_enabled IN (0, 1));
    ALTER TABLE messages ADD COLUMN rag_chunks TEXT;
    ALTER TABLE message_feedback ADD COLUMN rag_chunks TEXT;
    """,
    # v10: summaries of old messages (ADR-030, docs/specs/history-summary.md). Derived data: the
    # triggers delete a summary, and the later ones of its conversation (their visibility depends
    # on what came before), in the same transaction that changes or deletes a message it covers.
    # messages.context: what a reply was sent of the history, JSON {summarized, dropped}; NULL =
    # everything, or saved before this was recorded.
    """
    CREATE TABLE conversation_summaries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
        first_message_id INTEGER NOT NULL,
        last_message_id INTEGER NOT NULL,
        summary TEXT NOT NULL,
        facts TEXT NOT NULL CHECK (json_valid(facts)),
        visibility TEXT NOT NULL CHECK (visibility IN ('public', 'private', 'local')),
        source_hash TEXT NOT NULL,
        model TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (first_message_id <= last_message_id),
        UNIQUE (conversation_id, first_message_id)
    );
    CREATE TRIGGER summaries_after_message_delete AFTER DELETE ON messages BEGIN
        DELETE FROM conversation_summaries
        WHERE conversation_id = OLD.conversation_id AND last_message_id >= OLD.id;
    END;
    CREATE TRIGGER summaries_after_message_update
    AFTER UPDATE OF content, status, role ON messages BEGIN
        DELETE FROM conversation_summaries
        WHERE conversation_id = OLD.conversation_id AND last_message_id >= OLD.id;
    END;
    ALTER TABLE messages ADD COLUMN context TEXT CHECK (context IS NULL OR json_valid(context));
    """,
    # v11: accounts and sessions (ADR-032). The single user of v8 is gone, with its password. Until
    # somebody signs up, what was already there has no owner (user_id NULL) and nobody sees it; the
    # first account takes all of it, in the same statement that creates it. A password change
    # closes the sessions of its account the same way. osint_source_states is what each user
    # switched on or off of the built-in sources, which are shared.
    """
    CREATE TABLE users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        username_key TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        recovery_hash TEXT NOT NULL,
        is_owner INTEGER NOT NULL CHECK (is_owner IN (0, 1)),
        created_at TEXT NOT NULL,
        password_changed_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX idx_users_one_owner ON users (is_owner) WHERE is_owner = 1;
    CREATE TABLE sessions (
        id TEXT PRIMARY KEY,
        token_hash TEXT NOT NULL UNIQUE,
        user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        device TEXT NOT NULL,
        remember INTEGER NOT NULL CHECK (remember IN (0, 1)),
        created_at TEXT NOT NULL,
        last_used_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE INDEX idx_sessions_user ON sessions (user_id);
    CREATE TABLE user_settings (
        user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (user_id, key)
    );
    CREATE TABLE osint_source_states (
        user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        source_id TEXT NOT NULL REFERENCES osint_sources (id) ON DELETE CASCADE,
        is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
        PRIMARY KEY (user_id, source_id)
    );
    ALTER TABLE conversations ADD COLUMN user_id TEXT REFERENCES users (id) ON DELETE CASCADE;
    ALTER TABLE memories ADD COLUMN user_id TEXT REFERENCES users (id) ON DELETE CASCADE;
    ALTER TABLE personalities ADD COLUMN user_id TEXT REFERENCES users (id) ON DELETE CASCADE;
    ALTER TABLE osint_sources ADD COLUMN user_id TEXT REFERENCES users (id) ON DELETE CASCADE;
    CREATE INDEX idx_conversations_user ON conversations (user_id, updated_at DESC);
    CREATE INDEX idx_memories_user ON memories (user_id);
    CREATE INDEX idx_personalities_user ON personalities (user_id);
    CREATE INDEX idx_osint_sources_user ON osint_sources (user_id);
    CREATE TRIGGER first_account_takes_existing_data AFTER INSERT ON users
    WHEN NEW.is_owner = 1 BEGIN
        UPDATE conversations SET user_id = NEW.id WHERE user_id IS NULL;
        UPDATE memories SET user_id = NEW.id WHERE user_id IS NULL;
        UPDATE personalities SET user_id = NEW.id WHERE user_id IS NULL AND builtin = 0;
        UPDATE osint_sources SET user_id = NEW.id WHERE user_id IS NULL AND builtin = 0;
        INSERT INTO osint_source_states (user_id, source_id, is_active)
            SELECT NEW.id, id, 0 FROM osint_sources WHERE builtin = 1 AND is_active = 0;
        UPDATE osint_sources SET is_active = 1 WHERE builtin = 1;
        INSERT INTO user_settings (user_id, key, value)
            SELECT NEW.id, key, value FROM app_settings
            WHERE key IN ('memory_to_remote', 'rag_private_to_remote');
        DELETE FROM app_settings WHERE key IN ('memory_to_remote', 'rag_private_to_remote');
    END;
    CREATE TRIGGER password_change_closes_sessions AFTER UPDATE OF password_hash ON users BEGIN
        DELETE FROM sessions WHERE user_id = NEW.id;
    END;
    DELETE FROM app_settings WHERE key = 'session_secret';
    DROP TABLE auth_user;
    """,
    # v12: labs (docs/specs/lab-sessions.md). A lab is saved through the lab_saves view, whose
    # triggers write its hosts in the same statement: the connection is shared, and with several
    # ones another request could see, or commit, a scope half written.
    """
    CREATE TABLE labs (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_labs_user ON labs (user_id, updated_at DESC);
    CREATE TABLE lab_hosts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lab_id TEXT NOT NULL REFERENCES labs (id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('target', 'own')),
        kind TEXT NOT NULL CHECK (kind IN ('ip', 'range', 'domain')),
        value TEXT NOT NULL,
        CHECK (role = 'target' OR kind = 'ip'),
        UNIQUE (lab_id, role, value)
    );
    CREATE VIEW lab_saves AS
        SELECT id, user_id, name, notes, created_at, updated_at, '[]' AS hosts FROM labs;
    CREATE TRIGGER lab_saves_insert INSTEAD OF INSERT ON lab_saves BEGIN
        INSERT INTO labs (id, user_id, name, notes, created_at, updated_at)
            VALUES (NEW.id, NEW.user_id, NEW.name, NEW.notes, NEW.created_at, NEW.updated_at);
        INSERT INTO lab_hosts (lab_id, role, kind, value)
            SELECT NEW.id, value ->> 'role', value ->> 'kind', value ->> 'value'
            FROM json_each(NEW.hosts) ORDER BY key;
    END;
    CREATE TRIGGER lab_saves_update INSTEAD OF UPDATE ON lab_saves BEGIN
        UPDATE labs SET name = NEW.name, notes = NEW.notes, updated_at = NEW.updated_at
            WHERE id = OLD.id;
        DELETE FROM lab_hosts WHERE lab_id = OLD.id;
        INSERT INTO lab_hosts (lab_id, role, kind, value)
            SELECT OLD.id, value ->> 'role', value ->> 'kind', value ->> 'value'
            FROM json_each(NEW.hosts) ORDER BY key;
    END;
    ALTER TABLE conversations ADD COLUMN lab_id TEXT REFERENCES labs (id) ON DELETE CASCADE;
    CREATE INDEX idx_conversations_lab ON conversations (lab_id);
    CREATE TRIGGER conversation_lab_is_fixed BEFORE UPDATE OF lab_id ON conversations
    WHEN NEW.lab_id IS NOT OLD.lab_id BEGIN
        SELECT RAISE(ABORT, 'lab_id is fixed');
    END;
    CREATE TRIGGER conversation_lab_same_user BEFORE INSERT ON conversations
    WHEN NEW.lab_id IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM labs WHERE id = NEW.lab_id AND user_id = NEW.user_id) BEGIN
        SELECT RAISE(ABORT, 'the lab belongs to another user');
    END;
    """,
]


def sqlite_path(database_url: str) -> str:
    """sqlite:///relative/path.db or sqlite:////absolute/path.db -> filesystem path."""
    prefix = "sqlite:///"
    if not database_url.startswith(prefix):
        raise ValueError("DATABASE_URL must start with sqlite:///")
    path = database_url.removeprefix(prefix)
    if not path:
        raise ValueError("DATABASE_URL has no file path")
    return path


async def connect(path: str) -> aiosqlite.Connection:
    """Open the database (creating its folder), with foreign keys and WAL on, and migrate it."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    await db.execute("PRAGMA journal_mode = WAL")
    # What is deleted (a chat, a session, the password of v10) is overwritten, not just unlinked.
    await db.execute("PRAGMA secure_delete = ON")
    if await migrate(db):
        # The old pages leave the write-ahead log too.
        await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return db


async def migrate(db: aiosqlite.Connection) -> bool:
    """Apply the migrations newer than the database's user_version, each in its own transaction.
    Returns whether there was any."""
    async with db.execute("PRAGMA user_version") as cursor:
        row = await cursor.fetchone()
    current = int(row[0]) if row else 0
    for version, sql in enumerate(MIGRATIONS[current:], start=current + 1):
        logger.info("Applying database migration %d", version)
        await db.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
    return current < len(MIGRATIONS)
