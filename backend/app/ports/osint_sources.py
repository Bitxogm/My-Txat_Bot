"""Port for the OSINT source catalog used by the Auditor de Huella Digital (ADR-014)."""

from typing import Protocol

from app.domain.osint import OsintCategory, OsintSource, OsintSourceFields


class OsintSourceRepository(Protocol):
    """Built-in and custom OSINT sources; the active ones go into the Auditor's prompt."""

    def for_user(self, user_id: str) -> "OsintSourceRepository":
        """The same repository, bound to a user: it only reads and writes what is theirs."""
        ...

    async def list_all(
        self, category: OsintCategory | None = None, active_only: bool = False
    ) -> list[OsintSource]:
        """Built-ins first in their fixed order, then custom sources by creation date."""
        ...

    async def get(self, source_id: str) -> OsintSource | None:
        """One source, built-in or custom, or None."""

    async def create(self, fields: OsintSourceFields, is_active: bool = True) -> OsintSource:
        """Always creates a custom (non built-in) source."""
        ...

    async def update(
        self, source_id: str, fields: OsintSourceFields, is_active: bool
    ) -> OsintSource | None:
        """Updates a custom source. None if missing or built-in."""
        ...

    async def set_active(self, source_id: str, is_active: bool) -> OsintSource | None:
        """Works for built-ins too: it's the only change they allow."""
        ...

    async def toggle(self, source_id: str) -> OsintSource | None:
        """Flip is_active atomically. Works for built-ins too."""
        ...

    async def count_custom(self) -> int:
        """How many custom sources exist (they are capped)."""

    async def delete(self, source_id: str) -> bool:
        """Deletes a custom source. False if missing or built-in."""
        ...

    async def seed_builtins(self, builtins: dict[str, OsintSourceFields]) -> None:
        """Create or refresh the built-ins without touching is_active (idempotent)."""
        ...
