"""Citation parser of the battery against the cases shared with the frontend."""

import json
import time
from pathlib import Path

import pytest

from app.evals.citations import parse_citations

CASES_FILE = Path(__file__).resolve().parents[2] / "evals" / "citation-cases.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_shared_citation_cases(case: dict) -> None:
    cited, invalid = parse_citations(case["text"], set(case["sent"]))

    assert cited == case["cited"]
    assert invalid == case["invalid"]


def test_the_shared_file_has_the_redos_case() -> None:
    assert "redos" in {c["name"] for c in CASES}


def test_hostile_input_is_linear() -> None:
    redos = next(c for c in CASES if c["name"] == "redos")

    start = time.perf_counter()
    parse_citations(redos["text"], set(redos["sent"]))
    assert time.perf_counter() - start < 0.1

    start = time.perf_counter()
    parse_citations("[fragmento n=1, " + "1, " * 50_000 + "x", {1})
    assert time.perf_counter() - start < 0.1


def test_groups_accept_at_most_ten_numbers() -> None:
    ten = "[" + ", ".join(["1"] * 10) + "]"
    eleven = "[" + ", ".join(["1"] * 11) + "]"

    assert parse_citations(ten, {1}) == ([1], [])
    assert parse_citations(eleven, {1}) == ([], [])
