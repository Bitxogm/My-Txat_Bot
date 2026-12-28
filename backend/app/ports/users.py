"""Ports for the accounts and their open sessions (ADR-032)."""

from datetime import datetime
from typing import Protocol

from app.domain.user import Session, SessionInfo, User


class UserRepository(Protocol):
    """The accounts."""

    async def any(self) -> bool:
        """Whether there is at least one account."""
        ...

    async def create(self, username: str, password_hash: str, recovery_hash: str) -> User | None:
        """Create an account, or None if the name is taken (whatever its case).

        The first one is the owner: in the same statement it takes the data there was before the
        accounts existed.
        """
        ...

    async def by_username(self, username: str) -> User | None:
        """The account with that name, whatever its case."""
        ...

    async def get(self, user_id: str) -> User | None:
        """One account by id."""
        ...

    async def set_password(
        self,
        user_id: str,
        password_hash: str,
        *,
        expected_hash: str,
    ) -> bool:
        """Change the password only if the hash is still `expected_hash`. In the same statement,
        every session of the account is closed. False if it had changed."""
        ...

    async def recover(
        self, user_id: str, password_hash: str, recovery_hash: str, *, expected_recovery: str
    ) -> bool:
        """Change the password and the recovery code only if the code is still the expected one,
        so each code works once. Every session of the account is closed."""
        ...

    async def set_recovery(
        self, user_id: str, recovery_hash: str, *, expected_password: str
    ) -> bool:
        """Replace the recovery code, only if the password is still the expected one."""
        ...


class SessionRepository(Protocol):
    """The open sessions. Only the hash of each token is stored."""

    async def create(
        self,
        user: User,
        token_hash: str,
        device: str,
        now: datetime,
        expires_at: datetime,
        *,
        remember: bool,
    ) -> bool:
        """Open a session, only if the password is still the one of `user`: one checked just
        before a password change must not open a session after it."""
        ...

    async def find(self, token_hash: str, now: datetime) -> Session | None:
        """The session of a token, if it hasn't expired. Records its last use."""
        ...

    async def list_for(self, user_id: str, now: datetime) -> list[SessionInfo]:
        """The open sessions of a user, most recently used first."""
        ...

    async def close(self, user_id: str, session_id: str) -> bool:
        """Close a session of this user. False if it isn't theirs or doesn't exist."""
        ...

    async def close_others(self, user_id: str, keep: str) -> int:
        """Close every session of the user but one. Returns how many."""
        ...

    async def delete_expired(self, now: datetime) -> None:
        """Delete the sessions that have expired, of any user."""
        ...
