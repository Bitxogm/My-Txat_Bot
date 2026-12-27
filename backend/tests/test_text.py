import time

import pytest

from app.domain.text import neutralize_tags

TAGS = [
    "fragmentos",
    "fragmento",
    "memoria",
    "fichero",
    "personalidad",
    "catalogo_osint",
    "resumen",
    "conversacion",
]


@pytest.mark.parametrize("tag", TAGS)
@pytest.mark.parametrize("form", ["</{}>", "<{} n='1'>", "< / {}>", "<\n{}>", "<{}"])
def test_every_block_tag_is_broken(tag: str, form: str) -> None:
    text = neutralize_tags("a " + form.format(tag.upper()) + " b")

    assert "<\\" in text


@pytest.mark.parametrize(
    "hidden",
    [
        "\uff1c/resumen\uff1e",  # full width
        "<\u200b/resu\u200bmen>",  # zero width
        "</\u202eresumen>",
        "</\U0001d42besumen>",  # mathematical bold r
        # The first one stops being a tag once cleaned (the accent joins its last letter), so
        # counting tags before and after would miss the second.
        "<fichero\u0301> <\u200b/resumen>",
    ],
)
def test_a_hidden_tag_is_broken_too(hidden: str) -> None:
    import re
    import unicodedata

    text = neutralize_tags("a " + hidden + " b")

    seen = "".join(
        c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf"
    )
    assert not re.search(r"<\s*/?\s*resumen", seen)


def test_other_text_keeps_its_characters() -> None:
    payload = "Prueba \uff1cscript\uff1e y e\u200bval, x < y, <b>, ½"

    assert neutralize_tags(payload) == payload


def test_many_spaces_take_linear_time() -> None:
    start = time.perf_counter()
    neutralize_tags("<" + " " * 100_000 + "x" + "< / " * 25_000)

    assert time.perf_counter() - start < 2
