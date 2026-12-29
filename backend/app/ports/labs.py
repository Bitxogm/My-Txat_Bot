"""Port for labs: what the user authorizes in each one (docs/specs/lab-sessions.md)."""

from collections.abc import Sequence
from typing import Protocol

from app.domain.lab.session import Lab, LabFields


class LabRepository(Protocol):
    """The labs of a user, with their targets."""

    def for_user(self, user_id: str) -> "LabRepository":
        """The same repository, bound to a user: it only reads and writes what is theirs."""
        ...

    async def list_all(self) -> list[Lab]:
        """Last saved first."""
        ...

    async def get(self, lab_id: str) -> Lab | None:
        """One lab, or None if it doesn't exist."""

    async def create(self, fields: LabFields) -> Lab | None:
        """None if the user already has MAX_LABS."""

    async def replace(self, lab_id: str, fields: LabFields) -> Lab | None:
        """Save everything at once: nobody sees a mix of the old and the new targets. None if it
        doesn't exist."""

    async def conversation_ids(self, lab_id: str) -> list[str]:
        """Every chat of the lab, also the ones without messages."""
        ...

    async def delete(
        self, lab_id: str, conversations: Sequence[str], storage_keys: Sequence[str]
    ) -> bool:
        """Delete it with its chats, only if they are exactly those and have no other files."""
        ...
