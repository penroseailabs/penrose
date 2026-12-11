"""The A2UI trial's prompt text (agent_prompts/shared/surfaces.md) is part of the orchestrator's prompt only while
`reply_surfaces` is on."""

from app.agents import prompts
from app.config import settings


def test_surfaces_are_left_out_of_the_prompt_while_the_setting_is_off(monkeypatch):
    monkeypatch.setattr(settings, "reply_surfaces", False)
    prompt = prompts.load("orchestrator")
    assert "<a2ui>" not in prompt and "{{" not in prompt


def test_surfaces_and_their_generated_signatures_are_in_the_prompt_while_the_setting_is_on(monkeypatch):
    off = prompts.load("orchestrator")
    monkeypatch.setattr(settings, "reply_surfaces", True)
    prompt = prompts.load("orchestrator")
    assert "<a2ui>" in prompt and "Positional Component Signatures" in prompt and "{{" not in prompt
    # No picture, video or sound component, and nothing that opens an address: the window's catalog has none
    # (frontend/src/lib/surfaceCatalog.ts), and the text is generated from it.
    added = prompt.replace(off, "") if off in prompt else prompt
    for name in ("• Image(", "• Video(", "• AudioPlayer(", "• Icon(", "• openUrl("):
        assert name not in added


def test_only_the_orchestrator_is_told_of_surfaces(monkeypatch):
    monkeypatch.setattr(settings, "reply_surfaces", True)
    assert "<a2ui>" not in prompts.load("gate")
