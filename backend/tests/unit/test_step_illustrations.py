"""One text-free AI picture per lesson step (owner decision 2026-12-12)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import settings
from app.services import step_illustration_service as svc

SVC = "app.services.step_illustration_service"
RESULT = {"url": "https://x/visual-assets/abc.webp", "size_bytes": 1000, "model": "gpt-image-2.5-flare"}


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    monkeypatch.setattr(settings, "STEP_ILLUSTRATIONS_ENABLED", True)
    monkeypatch.setattr(settings, "VISUAL_IMAGE_GENERATION_ENABLED", True)
    svc._in_flight.clear()


def _run(existing=(True, None), school=None, result=RESULT, safe=True, attached=True):
    gen = AsyncMock(return_value=result)
    gate = AsyncMock(return_value=SimpleNamespace(passed=safe, detail={}))
    with patch("app.services.journey_access.journey_school_id", return_value=school), \
         patch(f"{SVC}._existing", return_value=existing), \
         patch(f"{SVC}._attach", return_value=attached) as attach, \
         patch("app.services.visual_image_service.generate_step_visual", new=gen), \
         patch("app.services.eve_qa_service.safety_gate", new=gate), \
         patch("app.services.eve_cost_governor_service.get_budget_config", return_value={}):
        url = asyncio.run(svc.illustrate_step("j1", "s1", "Rusting iron", "Why does iron rust?",
                                              "## Rust\n\nIron reacts with **oxygen** and water.\n```mermaid\nflowchart LR\n```",
                                              "teens", "u1"))
    return url, gen, attach


def test_attaches_a_picture_to_a_step_without_one():
    url, gen, attach = _run()
    assert url == RESULT["url"]
    attach.assert_called_once_with("j1", "s1", RESULT["url"])
    assert gen.call_args.kwargs["minor"] is True  # teens


def test_step_that_already_has_a_picture_is_not_paid_twice():
    url, gen, _ = _run(existing=(True, "https://x/old.webp"))
    assert url == "https://x/old.webp"
    gen.assert_not_called()


def test_no_lesson_row_yet_means_no_picture():
    _, gen, _ = _run(existing=(False, None))
    gen.assert_not_called()


def test_school_courses_are_never_illustrated():
    _, gen, _ = _run(school="school-1")
    gen.assert_not_called()


def test_flagged_picture_is_not_attached():
    url, _, attach = _run(safe=False)
    assert url is None
    attach.assert_not_called()


def test_budget_or_kill_switch_refusal_attaches_nothing():
    url, _, attach = _run(result=None)
    assert url is None
    attach.assert_not_called()


def test_flag_off_does_nothing(monkeypatch):
    monkeypatch.setattr(settings, "STEP_ILLUSTRATIONS_ENABLED", False)
    _, gen, _ = _run()
    gen.assert_not_called()


def test_same_step_in_flight_is_skipped():
    svc._in_flight.add(("j1", "s1"))
    _, gen, _ = _run()
    gen.assert_not_called()


def test_brief_drops_markdown_and_diagram_code():
    brief = svc.illustration_brief("Rusting iron", "Why does iron rust?",
                                   "## Rust\n\nIron reacts with **oxygen**.\n```mermaid\nflowchart LR\n A-->B\n```")
    assert "Why does iron rust?" in brief and "oxygen" in brief
    assert "**" not in brief and "##" not in brief and "mermaid" not in brief and "flowchart" not in brief
