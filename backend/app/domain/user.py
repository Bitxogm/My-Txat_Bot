"""Accounts and sessions (ADR-032): the entities and the rules of names, passwords and codes."""

import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Final

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 32
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 1024

# Letters and digits of any language plus . _ - : no spaces, control or invisible characters.
_USERNAME = re.compile(r"[\w.\-]+")
# Letters for Unicode, but drawn as nothing: the Hangul fillers.
_INVISIBLE = re.compile("[\u115f\u1160\u3164\uffa0]")

# Crockford's base32: no I, L, O or U, so a code copied by hand has no look-alikes.
_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_LOOKALIKES = str.maketrans("OIL", "011")
_CODE_GROUPS = 5
_CODE_GROUP_LENGTH = 5


class AllUsers:
    """Scope of a repository that isn't bound to a user. See :data:`ALL_USERS`."""


# Only for the background work of the backend (startup sweeps, corrections sync, summaries). It has
# to be written out: a repository without a scope doesn't exist, and the routes never get this one.
ALL_USERS: Final = AllUsers()

# Whose data a repository reads and writes: one user's id, or ALL_USERS.
Scope = str | AllUsers


@dataclass(frozen=True, slots=True)
class User:
    """An account. The hashes never leave the backend.

    Attributes:
        id: Random id.
        username: As typed at sign-up (NFC).
        password_hash: argon2id hash of the password.
        recovery_hash: argon2id hash of the recovery code.
        is_owner: The first account of the installation: it took the data there was before the
            accounts, and it is the only one that uses the personal RAG sources.
    """

    id: str
    username: str
    password_hash: str
    recovery_hash: str
    is_owner: bool


@dataclass(frozen=True, slots=True)
class Session:
    """The open session of a request.

    Attributes:
        id: Public id of the session (not the token).
        user_id: Its user.
        username: Name of the user.
        is_owner: See :class:`User`.
        remember: Whether it outlives the browser ("Recordarme").
    """

    id: str
    user_id: str
    username: str
    is_owner: bool
    remember: bool


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """An open session, as listed in the settings."""

    id: str
    device: str
    created_at: datetime
    last_used_at: datetime


def normalize_username(value: str) -> str:
    """Check a new username and return it in NFC, the form it is stored in.

    Args:
        value: The username as typed.

    Returns:
        The username in NFC.

    Raises:
        ValueError: Wrong length or characters. The message never includes the value.
    """
    username = unicodedata.normalize("NFC", value)
    if not USERNAME_MIN_LENGTH <= len(username) <= USERNAME_MAX_LENGTH:
        raise ValueError(
            f"debe tener entre {USERNAME_MIN_LENGTH} y {USERNAME_MAX_LENGTH} caracteres"
        )
    if not _USERNAME.fullmatch(username) or _INVISIBLE.search(username):
        raise ValueError("solo puede tener letras, números, puntos, guiones y guiones bajos")
    return username


def username_key(value: str) -> str:
    """The form usernames are compared in: "Void" and "void" are the same account."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", value).casefold())


def new_recovery_code() -> str:
    """A random recovery code (125 bits), in groups that are easy to copy."""
    return "-".join(
        "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_GROUP_LENGTH))
        for _ in range(_CODE_GROUPS)
    )


def normalize_recovery_code(value: str) -> str:
    """The form recovery codes are hashed in: without case, separators or look-alikes."""
    code = "".join(ch for ch in value.upper() if ch.isascii() and ch.isalnum())
    return code.translate(_CODE_LOOKALIKES)


_BROWSERS = (
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("Chrome/", "Chrome"),
    ("CriOS/", "Chrome"),
    ("Safari/", "Safari"),
)
_SYSTEMS = (
    ("Android", "Android"),
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Windows", "Windows"),
    ("Mac OS X", "macOS"),
    ("Linux", "Linux"),
)


def device_label(user_agent: str) -> str:
    """ "Firefox en Linux", from the User-Agent. Only this label is stored, never the header."""
    browser = next((name for mark, name in _BROWSERS if mark in user_agent), None)
    system = next((name for mark, name in _SYSTEMS if mark in user_agent), None)
    if browser and system:
        return f"{browser} en {system}"
    return browser or system or "Dispositivo desconocido"
