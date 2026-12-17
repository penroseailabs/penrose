"""The A2UI surfaces' prompt text (agent_prompts/shared/surfaces.md) is part of the prompts of the two agents that
write to the user, the gate and the orchestrator, only while `reply_surfaces` is on."""

import pytest

from app.agents import prompts
from app.config import settings

WRITERS = ("gate", "orchestrator")


@pytest.mark.parametrize("agent", WRITERS)
def test_surfaces_are_left_out_of_the_prompt_while_the_setting_is_off(monkeypatch, agent):
    monkeypatch.setattr(settings, "reply_surfaces", False)
    prompt = prompts.load(agent)
    assert "<a2ui>" not in prompt and "{{" not in prompt


@pytest.mark.parametrize("agent", WRITERS)
def test_surfaces_and_their_generated_signatures_are_in_the_prompt_while_the_setting_is_on(monkeypatch, agent):
    monkeypatch.setattr(settings, "reply_surfaces", False)
    off = prompts.load(agent)
    monkeypatch.setattr(settings, "reply_surfaces", True)
    prompt = prompts.load(agent)
    assert "<a2ui>" in prompt and "Positional Component Signatures" in prompt and "{{" not in prompt
    # A picture and a page to open, but no video, sound or icon: the window's catalog has none
    # (frontend/src/lib/surfaceCatalog.ts), and the text is generated from it.
    added = prompt
    for part in off.split("\n\n"):
        added = added.replace(part, "")
    for name in ("• Image(", "• openUrl("):
        assert name in added
    for name in ("• Video(", "• AudioPlayer(", "• Icon("):
        assert name not in added


def test_the_shared_text_names_no_tool_of_one_agent(monkeypatch):
    """Both agents read it, and each has its own tools: the gate has no `ask_user` or `finish`."""
    text = (prompts.PROMPTS / "shared" / "surfaces.md").read_text(encoding="utf-8")
    for tool in ("ask_user", "finish", "`reply`", "`answer`", "delegate"):
        assert tool not in text


def test_no_other_agent_is_told_of_surfaces(monkeypatch):
    monkeypatch.setattr(settings, "reply_surfaces", True)
    for path in prompts.PROMPTS.glob("*.md"):
        if path.stem not in WRITERS:
            assert "{{surfaces}}" not in path.read_text(encoding="utf-8")
