"""GTFOBins entries (YAML) turned into markdown sections (ADR-029, docs/specs/rag-sources.md).

Each file of ``_gtfobins/`` describes one binary: its functions (``shell``, ``file-read``…), each
with examples (``code``, ``comment``) and the contexts where they work (sudo, suid…). The result is
``# <binary>`` plus one ``## <function>`` per function, for the usual chunker.

The YAML is untrusted (a cloned repo): pure Python SafeLoader without anchors or aliases, limited
in size and depth, and only the known fields of a strict schema are read. Headings come from the
file name (checked) and the function whitelist, never from the YAML.
"""

import re
from typing import Any

import yaml

from app.domain.rag import close_fence, demote_headings

MAX_YAML_BYTES = 256 * 1024
MAX_YAML_DEPTH = 12
MAX_ENTRY_CHARS = 20_000

BINARY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")

# Functions of GTFOBins and what each one is for, in our own words. The line opens every section:
# it tells the reader (and the embeddings) what a bare command does, and keeps one-line sections
# long enough for the chunker not to join them with the next function.
FUNCTIONS = {
    "shell": "abre una shell interactiva del sistema (sirve para escapar de una shell restringida)",
    "command": "ejecuta comandos del sistema de forma no interactiva",
    "reverse-shell": "envía una reverse shell a un equipo que está a la escucha",
    "bind-shell": "deja una shell escuchando en un puerto local a la espera de conexión",
    "file-read": "lee ficheros locales, también los protegidos si corre con privilegios",
    "file-write": "escribe datos en ficheros locales, también protegidos si corre con privilegios",
    "upload": "envía ficheros locales a otro equipo (exfiltración)",
    "download": "descarga ficheros de otro equipo al sistema local (traer herramientas)",
    "library-load": "carga una biblioteca compartida que puede ejecutar código propio",
    "privilege-escalation": "facilita la escalada de privilegios (p. ej. poner el bit SUID)",
    "inherit": "hereda las funciones de otro programa al que puede llamar",
}
# Contexts a function works in, in the order they are shown.
CONTEXTS = {
    "unprivileged": "sin privilegios",
    "sudo": "sudo",
    "suid": "SUID",
    "capabilities": "capabilities",
}
_CAPABILITY = re.compile(r"CAP_[A-Z_]{1,40}")


class GtfobinsError(ValueError):
    """The file is not a usable GTFOBins entry."""


class _Loader(yaml.SafeLoader):
    """SafeLoader that refuses anchors and aliases (billion laughs) and deep nesting."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()  # type: ignore[no-untyped-call]
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise GtfobinsError("anclas o alias YAML")
        self._depth += 1
        if self._depth > MAX_YAML_DEPTH:
            raise GtfobinsError("demasiados niveles")
        try:
            return super().compose_node(parent, index)  # type: ignore[no-untyped-call]
        finally:
            self._depth -= 1


def _load(text: str) -> dict[Any, Any]:
    if len(text.encode()) > MAX_YAML_BYTES:
        raise GtfobinsError("demasiado grande")
    loader = None
    try:
        loader = _Loader(text)
        # Only the first document: older entries close it with "---", like a front matter.
        entry = loader.get_data() if loader.check_data() else None  # type: ignore[no-untyped-call]
    except GtfobinsError:
        raise
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as exc:
        raise GtfobinsError(f"YAML no válido ({type(exc).__name__})") from exc
    finally:
        if loader is not None:
            loader.dispose()  # type: ignore[no-untyped-call]
    if not isinstance(entry, dict):
        raise GtfobinsError("no es un mapa")
    return entry


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _binary(value: object) -> str:
    name = _text(value)
    return name if BINARY_NAME.fullmatch(name) else ""


def _comment(value: object) -> str:
    # A comment may carry its own code block; it can't add headings nor leave a block open.
    return close_fence(demote_headings(_text(value)))


def _code(value: object) -> str:
    code = _text(value)
    if not code:
        return ""
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{code}\n{fence}"


def _example(item: dict[Any, Any]) -> list[str]:
    """The blocks of one example: where it works, comment, code and per-context variants."""
    code = _code(item.get("code"))
    if not code:
        return []
    raw = item.get("contexts")
    contexts: dict[Any, Any] = raw if isinstance(raw, dict) else {}
    names = [label for key, label in CONTEXTS.items() if key in contexts]
    facts = [f"Contextos: {', '.join(names)}."] if names else []
    if parent := _binary(item.get("from")):
        facts.append(f"Hereda de {parent}: valen las funciones de {parent}.")
    blocks = [" ".join(facts), _comment(item.get("comment")), code]
    for key, label in CONTEXTS.items():
        details = contexts.get(key)
        if not isinstance(details, dict):
            continue
        listed = details.get("list")
        needed = [
            c
            for c in (listed if isinstance(listed, list) else [])
            if isinstance(c, str) and _CAPABILITY.fullmatch(c)
        ]
        variant = _code(details.get("code"))
        note = _comment(details.get("comment"))
        if needed or variant or note:
            detail = f" ({', '.join(needed)})" if needed else ""
            blocks += [f"Con {label}{detail}:", note, variant]
    return [b for b in blocks if b]


def gtfobins_markdown(binary: str, text: str) -> str:
    """Markdown of a GTFOBins entry.

    Args:
        binary: Name of the binary (the file name), already matching ``BINARY_NAME``.
        text: The YAML.

    Returns:
        ``# <binary>`` with a ``## <function>`` section per known function with examples, at most
        ``MAX_ENTRY_CHARS`` (whole sections).

    Raises:
        GtfobinsError: Not valid YAML, over a limit, or without anything of the schema.
    """
    entry = _load(text)
    raw = entry.get("functions")
    functions: dict[Any, Any] = raw if isinstance(raw, dict) else {}
    intro = _comment(entry.get("comment"))
    sections: list[str] = []
    for name, purpose in FUNCTIONS.items():
        items = functions.get(name)
        blocks = [
            block
            for item in (items if isinstance(items, list) else [])
            if isinstance(item, dict)
            for block in _example(item)
        ]
        if blocks:
            opening = f"GTFOBins, función {name} de `{binary}`: {purpose}."
            sections.append("\n\n".join([f"## {name}", opening, *blocks]))
    if alias := _binary(entry.get("alias")):
        intro = (
            f"GTFOBins: `{binary}` es un alias de `{alias}`, así que sirven las mismas funciones"
            f" y los mismos comandos que en la entrada de {alias}."
        )
    if not sections and not alias:
        raise GtfobinsError("sin funciones conocidas")

    result = f"# {binary}"
    for part in [intro, *sections]:
        if part and len(result) + 2 + len(part) <= MAX_ENTRY_CHARS:
            result += f"\n\n{part}"
    return result + "\n"
