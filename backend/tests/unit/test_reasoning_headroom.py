"""complete_text gives GPT-5/GPT-6 models room to reason on top of the answer budget.

Production 2026-12-12: visual_planner (max 900), visual_recipe (700), visual_qa (300),
quiz (60) and content_critic (200) returned finish=length with every token spent on
reasoning, so plans fell back to text-only and diagrams were dropped.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services import provider_service
from app.services.provider_service import REASONING_HEADROOM_TOKENS, complete_text


def _resp():
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"ok": true}'))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=20, prompt_tokens_details=None,
                              completion_tokens_details=None),
    )


def _run(model: str, **kw):
    create = AsyncMock(return_value=_resp())
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    with patch.object(provider_service, "get_config", return_value={"provider": "openai", "model": model}), \
         patch.object(provider_service, "_get_openai", return_value=client), \
         patch("app.services.language_service.apply", side_effect=lambda s, _i: s), \
         patch("app.services.language_service.scale_tokens", side_effect=lambda t, _i: t):
        asyncio.run(complete_text("visual_planner", "sys", "user", **kw))
    return create.call_args.kwargs


def test_reasoning_model_gets_headroom():
    kw = _run("gpt-6-luna", max_tokens=900)
    assert kw["max_completion_tokens"] == 900 + REASONING_HEADROOM_TOKENS
    assert "reasoning_effort" not in kw


def test_reasoning_effort_passed_through():
    kw = _run("gpt-6-luna", max_tokens=300, reasoning_effort="low")
    assert kw["reasoning_effort"] == "low"
    assert kw["max_completion_tokens"] == 300 + REASONING_HEADROOM_TOKENS


def test_non_reasoning_model_unchanged():
    kw = _run("gpt-4o-mini", max_tokens=900, reasoning_effort="low")
    assert kw["max_completion_tokens"] == 900
    assert "reasoning_effort" not in kw


def test_retired_image_model_not_default():
    assert provider_service.DEFAULT_CONFIG["journey_image"]["model"] == "gpt-image-2.5-flare"
    assert provider_service.DEFAULT_CONFIG["visual_image"]["model"] == "gpt-image-2.5-flare"
    assert "gpt-image-2.5-flare" in provider_service.COST_PER_IMAGE


# ── Production 2026-12-12, first course after the headroom change ─────────────

def test_loader_keeps_first_object_when_model_keeps_writing():
    from app.services.ai_service import _loads_ai_json
    raw = '{"content": "Electrons drift slowly.", "n": 1}\n\n{"content": "revised", "n": 2}'
    assert _loads_ai_json(raw) == {"content": "Electrons drift slowly.", "n": 1}


def test_loader_still_rejects_broken_json():
    import json
    import pytest
    from app.services.ai_service import _loads_ai_json
    with pytest.raises(json.JSONDecodeError):
        _loads_ai_json('{"content": "cut off')


def test_planner_drops_unknown_fallback_modality():
    from app.services.visual_planner_service import _normalize_plan_data
    data = _normalize_plan_data({"fallbackModalities": ["native_diagram", "reusable_ecalt_visual"]})
    assert data["fallbackModalities"] == ["native_diagram"]
