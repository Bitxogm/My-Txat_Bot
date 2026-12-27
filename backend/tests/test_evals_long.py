"""The battery of long conversations: it measures what it says, checked without a model."""

import re

import pytest

from app.cli import EVALS_DIR
from app.domain.personality import GenerationParams
from app.evals.long import NUM_CTX, LongConversation, load_conversations, run_conversation
from tests.conftest import make_settings
from tests.test_history_summarizer import Model

BATTERY = load_conversations(EVALS_DIR / "long-conversations.yaml")
SETTINGS = make_settings(ollama_num_ctx=NUM_CTX)


def test_the_battery_is_the_one_of_the_spec() -> None:
    ids = [c.question.id for c in BATTERY]
    assert ids == ["L1", "L2", "L3", "L4", "L5", "L5b", "L6", "L7", "L7b", "L8"]


@pytest.mark.parametrize("summary", [True, False])
@pytest.mark.parametrize("conversation", BATTERY, ids=lambda c: c.question.id)
async def test_every_conversation_is_valid(conversation: LongConversation, summary: bool) -> None:
    model = Model()
    result = await run_conversation(
        model, "m", conversation, SETTINGS, summary=summary, passes=1, personality="Pentester"
    )

    assert result.invalid is None
    assert len(result.passes) == 1
    assert bool(result.parts) == (summary and not conversation.fits)
    params = [p for p in model.params if p and p.max_tokens is None]
    assert params == [GenerationParams(temperature=0.2, num_ctx=NUM_CTX)]


@pytest.mark.parametrize(
    "conversation",
    [c for c in BATTERY if c.question.kind == "literal"],
    ids=lambda c: c.question.id,
)
async def test_the_exact_data_is_always_in_the_summary(conversation: LongConversation) -> None:
    """Copied by code, whatever the model writes."""
    result = await run_conversation(
        Model(), "m", conversation, SETTINGS, summary=True, passes=0, personality="Pentester"
    )

    block = "\n".join(result.parts)
    for group in conversation.question.must_any:
        assert any(re.search(p, block, re.IGNORECASE) for p in group), group
