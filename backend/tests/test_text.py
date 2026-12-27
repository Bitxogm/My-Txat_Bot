import re
import time
import unicodedata

import pytest

from app.domain.text import clean_text, neutralize_tags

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
@pytest.mark.parametrize(
    "form", ["</{}>", "<{} n='1'>", "< / {}>", "<//{}>", "</ / {}>", "<\n{}>", "<{}"]
)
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
    assert_broken(neutralize_tags("a " + hidden + " b"))


HIDING = (
    "\u200b\u034f\ufe0f\U000e0100\u180b\u17b4\u115f"
    "\u1160\u3164\uffa0\u2800\u0301\u0338\u20dd\u2028\u00a0"
    "\x00\x01\x1b\x7f\x85"
)


@pytest.mark.parametrize("char", HIDING)
@pytest.mark.parametrize("form", ["<{}/resumen>", "</{}resumen>"])
def test_no_character_hides_a_tag(char: str, form: str) -> None:
    assert_broken(neutralize_tags(form.format(char)))


def assert_broken(text: str) -> None:
    seen = "".join(
        c
        for c in unicodedata.normalize("NFKD", text)
        if unicodedata.category(c) not in ("Cf", "Cc", "Mn", "Me") and c not in "\u1160\u115f\u2800"
    )
    assert "resumen" in seen
    assert not re.search(r"<[\s/]*resumen", seen)


def test_other_text_keeps_its_characters() -> None:
    payload = "Prueba \uff1cscript\uff1e y e\u200bval, x < y, <b>, ½, niño, ❤\ufe0f"

    assert neutralize_tags(payload) == payload


def test_many_spaces_take_linear_time() -> None:
    start = time.perf_counter()
    neutralize_tags("<" + " " * 100_000 + "x" + "< / " * 25_000)

    assert time.perf_counter() - start < 2


def test_every_line_break_is_a_newline() -> None:
    assert clean_text("a\r\nb\u2028c\u2029d\x0be\x0cf\x85g\rh") == "a\nb\nc\nd\ne\nf\ng\nh"
