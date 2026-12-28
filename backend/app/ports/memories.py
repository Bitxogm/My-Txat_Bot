"""Ports for the user's persistent memory and the settings changed from the UI (ADR-025)."""

from datetime import datetime
from typing import Protocol

from app.domain.memory import Memory, MemoryCategory


class MemoryRepository(Protocol):
    """Memory entries about the user; the active, non-archived ones go into every prompt."""

    def for_user(self, user_id: str) -> "MemoryRepository":
        """The same repository, bound to a user: it only reads and writes what is theirs."""
        ...

    async def list_all(self, now: datetime) -> list[Memory]:
        """Every entry (active, inactive and archived), after archiving the expired ones."""
        ...

    async def in_use(self, now: datetime) -> list[Memory]:
        """The entries sent to the model: active and not archived (expired ones archived first)."""
        ...

    async def get(self, memory_id: str) -> Memory | None:
        """One entry, or None if it doesn't exist."""

    async def create(self, category: MemoryCategory, text: str, is_active: bool) -> Memory:
        """Create an entry. The route checks the limits before calling it."""

    async def replace(
        self, memory_id: str, category: MemoryCategory, text: str, is_active: bool
    ) -> Memory | None:
        """Full update. Takes the entry out of the archive and renews its date."""
        ...

    async def delete(self, memory_id: str) -> bool:
        """Delete an entry. Replies that used it keep their copy. False if it didn't exist."""


class AppSettingsRepository(Protocol):
    """Settings the user changes from the app (not deployment configuration)."""

    def for_user(self, user_id: str) -> "AppSettingsRepository":
        """The same repository, bound to a user: it only reads and writes what is theirs."""
        ...

    async def memory_to_remote(self) -> bool:
        """Whether the memory is also sent to cloud models (off by default)."""
        ...

    async def set_memory_to_remote(self, enabled: bool) -> None:
        """Turn sending the memory to cloud models on or off."""
        ...

    async def rag_private_to_remote(self) -> bool:
        """Whether private RAG sources (corrections...) also go to cloud models (off by default)."""
        ...

    async def set_rag_private_to_remote(self, enabled: bool) -> None:
        """Turn sending private RAG sources to cloud models on or off."""
