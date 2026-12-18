"""Citation parsing for the evaluation battery (docs/specs/rag-hybrid.md, Citas; ADR-028).

The canonical format is ``[n]`` (``[1][3]`` for several), but small models also write
``[1, 3]``, ``[fragmento 2]`` or ``[fragmento n=2]``. The same variants are accepted by the
chat's ``remark-citations``; both implementations share the cases in
``evals/citation-cases.json``.
"""

import re

# The reply is model output (it may echo hostile text): the pattern is bounded and linear, with
# no nested open-ended quantifiers (ReDoS). The numbers are extracted afterwards.
_CITATION = re.compile(
    r"\[(?:fragmento\s{0,3}(?:n\s?=\s?)?)?\d{1,2}(?:\s{0,2},\s{0,2}\d{1,2}){0,9}\]",
    re.IGNORECASE | re.ASCII,  # \d and \s as in JavaScript (remark-citations.ts)
)
_NUMBER = re.compile(r"\d{1,2}", re.ASCII)


def parse_citations(text: str, sent: set[int]) -> tuple[list[int], list[int]]:
    """Fragment numbers cited in a reply.

    Args:
        text: The model's reply.
        sent: Numbers of the fragments sent with the question.

    Returns:
        ``(cited, invalid)``: the sent numbers cited and the bracketed numbers that were not
        sent, each in order of appearance and without repeats. Without fragments nothing counts,
        not even as invalid (``[1]`` is then just text).
    """
    cited: list[int] = []
    invalid: list[int] = []
    if not sent:
        return cited, invalid
    for match in _CITATION.finditer(text):
        for raw in _NUMBER.findall(match.group(0)):
            number = int(raw)
            target = cited if number in sent else invalid
            if number not in target:
                target.append(number)
    return cited, invalid
