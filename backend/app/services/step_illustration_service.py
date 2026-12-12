"""One text-free AI illustration per lesson step (owner decision 2026-12-12).

Separate from the visual engine's routed visual (a code-drawn diagram, photo or
routed picture): every step gets a picture of a real-world scene or example of
its idea, shown above the lesson, and keeps its labelled diagram where one helps.

Stored in step_content.image_url (an unused column until now), so a picture is
made once per step and shared by everyone who opens it. Generation goes through
visual_image_service.generate_step_visual, which applies provider admission,
the learner's budget, the EVE T2 budget and kill switches, uploads the image and
records the cost. Each picture also passes the free moderation check before it
is attached. Never raises: a missing picture just means the lesson shows none.
"""
import asyncio
import logging
import re

from app.core.config import settings
from app.core.database import get_db

logger = logging.getLogger(__name__)

# Steps being illustrated in this process, so two requests for the same step
# (warm-up plus a learner opening it) don't pay twice.
_in_flight: set[tuple[str, str]] = set()

_MD = re.compile(r"[#*_`>\[\]]|```.*?```", re.S)


def enabled() -> bool:
    return settings.STEP_ILLUSTRATIONS_ENABLED and settings.VISUAL_IMAGE_GENERATION_ENABLED


def illustration_brief(step_title: str, learning_objective: str | None, content: str | None) -> str:
    """What the image model is asked to draw. Text-free by construction:
    visual_image_service adds 'no text, letters or numbers' to every prompt."""
    lead = ""
    if content:
        body = _MD.sub("", content.split("```", 1)[0])
        lead = " ".join(body.split())[:280]
    idea = (learning_objective or step_title).strip()
    brief = (f"An illustration for a lesson called \"{step_title.strip()}\". Show a real-world scene, object "
             f"or everyday example that helps a learner picture this idea: {idea}.")
    if lead:
        brief += f" Context: {lead}"
    return brief


def _existing(journey_id: str, step_id: str) -> tuple[bool, str | None]:
    """(row exists, image_url) for a step's stored lesson."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT image_url FROM step_content WHERE journey_id = %s AND step_id = %s",
                        (journey_id, step_id))
            row = cur.fetchone()
    return (row is not None, row["image_url"] if row else None)


def _attach(journey_id: str, step_id: str, url: str) -> bool:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE step_content SET image_url = %s "
                        "WHERE journey_id = %s AND step_id = %s AND image_url IS NULL",
                        (url, journey_id, step_id))
            return cur.rowcount > 0


async def illustrate_step(journey_id: str, step_id: str, step_title: str, learning_objective: str | None,
                          content: str | None, age_group: str | None, uid: str | None) -> str | None:
    """Make and attach the step's picture if it has none. Returns the URL or None."""
    if not enabled():
        return None
    key = (journey_id, step_id)
    if key in _in_flight:
        return None
    _in_flight.add(key)
    try:
        from app.services.journey_access import journey_school_id

        if await asyncio.to_thread(journey_school_id, journey_id):
            return None  # school courses show only what the teacher published
        exists, url = await asyncio.to_thread(_existing, journey_id, step_id)
        if not exists or url:
            return url

        from app.services import eve_cost_governor_service as governor
        from app.services import eve_qa_service, visual_image_service

        minor = (age_group or "all") in eve_qa_service.MINOR_BANDS
        brief = illustration_brief(step_title, learning_objective, content)
        result = await visual_image_service.generate_step_visual(brief, uid, minor=minor)
        if result is None:
            return None
        safety = await eve_qa_service.safety_gate(brief, result["url"], minor, governor.get_budget_config())
        if not safety.passed:
            logger.warning("step illustration rejected by moderation journey=%s step=%s detail=%s",
                           journey_id, step_id, safety.detail)
            return None
        if await asyncio.to_thread(_attach, journey_id, step_id, result["url"]):
            logger.info("step illustration attached journey=%s step=%s bytes=%d",
                        journey_id, step_id, result["size_bytes"])
            return result["url"]
        return None
    except Exception:
        logger.warning("step illustration failed journey=%s step=%s", journey_id, step_id, exc_info=True)
        return None
    finally:
        _in_flight.discard(key)
