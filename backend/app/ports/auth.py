"""Port for the login credentials and the generated session secret (ADR-026)."""

from typing import Protocol

from app.domain.auth import StoredCredentials


class AuthRepository(Protocol):
    """The single user and the session secret, read on every login and authenticated request."""

    async def get_credentials(self) -> StoredCredentials | None:
        """The user, or None while none has been created.

        Raises CorruptCredentialsError if the stored row can't be read.
        """
        ...

    async def create_credentials(
        self, username: str, password_hash: str, *, created_by_dev_login: bool = False
    ) -> bool:
        """Create the user only if there is none (atomic). True if this call created it.

        Raises ValueError if `password_hash` is not a valid argon2id hash.
        """
        ...

    async def update_credentials(
        self,
        password_hash: str,
        username: str | None = None,
        *,
        expected_hash: str | None = None,
        created_by_dev_login: bool | None = None,
    ) -> bool:
        """Replace the hash (and the username, if given) and renew the change date.

        Never creates a user: False if there is none. With `expected_hash`, only updates if the
        stored hash is still that one (atomic), and returns False otherwise. With
        `created_by_dev_login`, also sets that mark (`dev-login --force` takes the user over).
        Raises ValueError if `password_hash` is not a valid argon2id hash.
        """
        ...

    async def get_or_create_session_secret(self, candidate: str) -> str:
        """The stored session secret; `candidate` is stored first only if there is none.

        An existing secret is never overwritten, so concurrent startups agree on one value.
        """
        ...
