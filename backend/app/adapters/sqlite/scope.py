"""The owner filter of every query on personal data (ADR-032), in one place."""

from app.domain.user import AllUsers, Scope

_EVERYTHING = "1 = 1"


def owned(scope: Scope, column: str = "user_id") -> tuple[str, tuple[str, ...]]:
    """Condition on a table with its own ``user_id``, and its parameters.

    Rows without an owner (before the first sign-up) are only seen with ``ALL_USERS``.
    """
    if isinstance(scope, AllUsers):
        return _EVERYTHING, ()
    return f"{column} = ?", (scope,)


def in_own_conversation(
    scope: Scope, column: str = "conversation_id"
) -> tuple[str, tuple[str, ...]]:
    """Condition on a table that belongs to a conversation (messages, files, ratings)."""
    if isinstance(scope, AllUsers):
        return _EVERYTHING, ()
    return f"{column} IN (SELECT id FROM conversations WHERE user_id = ?)", (scope,)  # noqa: S608


def owner_of(scope: Scope) -> str:
    """The user new rows belong to. ValueError with ``ALL_USERS``: nothing is created ownerless."""
    if isinstance(scope, AllUsers):
        raise ValueError("a repository of all users can't create anything")
    return scope
