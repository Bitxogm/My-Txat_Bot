"""The single login user stored in the database (ADR-026, spec docs/specs/first-run-auth.md)."""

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
