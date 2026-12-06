"""The single login user stored in the database (ADR-026, spec docs/specs/first-run-auth.md)."""

import unicodedata
from dataclasses import dataclass
from datetime import datetime

from argon2 import extract_parameters
from argon2.exceptions import InvalidHashError


def is_valid_password_hash(value: str) -> bool:
    """Whether the value looks like an argon2id hash this app can verify (not a plain password)."""
    if not value.startswith("$argon2id$"):
        return False
    try:
        extract_parameters(value)
    except InvalidHashError:
        return False
    return True


USERNAME_MAX_LENGTH = 100
# Control (Cc), format (Cf: bidi marks and overrides, zero-width characters, BOM), private use
# (Co), unassigned (Cn), surrogates (Cs) and line or paragraph separators (Zl, Zp): invisible,
# misleading or unrenderable in a username. Other spaces (Zs) are checked apart: only " " is valid.
_FORBIDDEN_USERNAME_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cn", "Cs", "Zl", "Zp"})


def _forbidden_in_username(char: str) -> bool:
    category = unicodedata.category(char)
    return category in _FORBIDDEN_USERNAME_CATEGORIES or (category == "Zs" and char != " ")


def normalize_username(value: str) -> str:
    """Check a new username and return it normalized to NFC, the form it is stored in.

    Used by the first-run setup and by `reset-password --username`. The error messages never
    include the value received.

    Args:
        value: The username as typed.

    Returns:
        The username in NFC.

    Raises:
        ValueError: Empty, longer than 100 characters, with leading or trailing whitespace, or
            with control, invisible or unassigned characters, or spaces other than U+0020.
    """
    if value != value.strip():
        raise ValueError("no puede empezar ni terminar con espacios")
    if any(_forbidden_in_username(char) for char in value):
        raise ValueError("no puede contener caracteres de control ni invisibles")
    normalized = unicodedata.normalize("NFC", value)
    if not 1 <= len(normalized) <= USERNAME_MAX_LENGTH:
        raise ValueError(f"debe tener entre 1 y {USERNAME_MAX_LENGTH} caracteres")
    return normalized


class CorruptCredentialsError(Exception):
    """The stored user row can't be read (e.g. an unparsable date): login fails closed (503)."""


@dataclass(frozen=True, slots=True)
class StoredCredentials:
    """The only user of the app: name, argon2id hash and when the password last changed.

    `created_by_dev_login` marks a throwaway user made by `app.cli dev-login`, which that command
    may replace without --force.
    """

    username: str
    password_hash: str
    created_by_dev_login: bool
    password_changed_at: datetime
