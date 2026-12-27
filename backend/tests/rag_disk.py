"""What stays on disk of the RAG index, with Chroma's known leak set apart.

chromadb writes its vector files with memory it never initialised, so they can hold any text the
process had (docs/security.md, "Restos de memoria en los ficheros de Chroma"). Whether a given text
lands there is chance: checking them with the rest makes the tests fail now and then.
``test_chroma_writes_process_memory_to_its_vector_files`` keeps the leak in sight.
"""

from pathlib import Path

LEAKY = frozenset({"length.bin", "data_level0.bin"})


def on_disk(folder: Path, text: str) -> list[str]:
    """Names of the files under a folder that contain a text, except the ``LEAKY`` ones."""
    needle = text.encode()
    return [
        p.name
        for p in folder.rglob("*")
        if p.is_file() and p.name not in LEAKY and needle in p.read_bytes()
    ]
