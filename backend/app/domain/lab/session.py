"""A lab (docs/specs/lab-sessions.md): what the user authorizes, and the chats that work on it."""

from dataclasses import dataclass
from datetime import datetime

from app.domain.lab.targets import Target
from app.domain.text import clean_text

MAX_LABS = 100
LAB_NAME_MAX_CHARS = 80
LAB_NOTES_MAX_CHARS = 4000
MAX_OWN_ADDRESSES = 10


@dataclass(frozen=True, slots=True)
class LabFields:
    """What the user writes, already checked.

    Attributes:
        name: Its name, in one line.
        notes: Free text. The code doesn't check anything it says.
        targets: The authorized targets.
        own: The user's own addresses, single IPs.
    """

    name: str
    notes: str = ""
    targets: tuple[Target, ...] = ()
    own: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Lab:
    """A stored lab.

    Attributes:
        id: Random id.
        fields: What the user wrote.
        conversations: How many chats it has, also the ones without messages.
        created_at: When it was created.
        updated_at: When it was last saved.
    """

    id: str
    fields: LabFields
    conversations: int
    created_at: datetime
    updated_at: datetime


def clean_lab_name(text: str) -> str:
    """The name in one line, without invisible characters. ValueError if nothing is left or it
    is too long."""
    name = " ".join(clean_text(text).split())
    if not 1 <= len(name) <= LAB_NAME_MAX_CHARS:
        raise ValueError(f"El nombre debe tener entre 1 y {LAB_NAME_MAX_CHARS} caracteres")
    return name


def clean_lab_notes(text: str) -> str:
    """The notes without invisible characters. ValueError if they are too long."""
    notes = clean_text(text).strip()
    if len(notes) > LAB_NOTES_MAX_CHARS:
        raise ValueError(f"Las notas no pueden pasar de {LAB_NOTES_MAX_CHARS} caracteres")
    return notes
