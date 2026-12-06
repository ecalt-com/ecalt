"""Visual Intelligence Layer — Phase 6: image generation gateway.

Modeled directly on app/services/image_service.py (hero images) — same
client, same budget-check-before-spend pattern, same "never raise, degrade
silently" contract. The one difference: hero images are keyed by journey_id
(one per journey), these are keyed by content hash (shareable across any
step that plans the same concept/description), matching how a VLO is meant
to be reusable (spec section 4).

Disabled unless SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY are set (same gate
image_service uses) AND VISUAL_IMAGE_GENERATION_ENABLED is true — the
orchestrator checks the flag; images_enabled() here checks storage.
"""
import asyncio
import hashlib
import logging

import httpx

from app.core.config import settings
from app.services import eve_cost_governor_service as governor
from app.services.provider_service import cost_for_images, generate_image, get_config

logger = logging.getLogger(__name__)

_BUCKET = "visual-assets"
_IMAGE_SIZE = "1024x1024"
_IMAGE_QUALITY = "low"  # step illustrations are smaller/cheaper than hero images

_VISUAL_STYLE = (
    "Flat modern educational illustration, minimal vector style, soft gradient "
    "background, 2-4 harmonious colors, one clear central visual metaphor. "
    "Strictly no text, no letters, no numbers, no watermarks, no logos, "
    "no real people or recognizable likenesses."
)


def images_enabled() -> bool:
    return bool(settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY)


def _prompt(visual_description: str) -> str:
    return f"{visual_description.strip()}. {_VISUAL_STYLE}"


def prompt_hash(visual_description: str) -> str:
    return hashlib.sha256(_prompt(visual_description).encode("utf-8")).hexdigest()[:16]


async def generate_visual_image(visual_description: str) -> tuple[bytes, str, str]:
    """Generate an image; returns (bytes, model, content_type). Raises on failure."""
    return await generate_image("visual_image", _prompt(visual_description), size=_IMAGE_SIZE, quality=_IMAGE_QUALITY)


async def upload_visual_image(content_hash: str, data: bytes, content_type: str = "image/webp") -> str:
    """Content-addressed upload — same description hashes to the same path,
    so re-planning an identical visual reuses the object instead of
    re-uploading (mirrors the VLO reuse principle at the storage layer)."""
    ext = content_type.rsplit("/", 1)[-1]
    path = f"{content_hash}.{ext}"
    async with httpx.AsyncClient(timeout=30) as http:
        resp = await http.post(
            f"{settings.SUPABASE_URL}/storage/v1/object/{_BUCKET}/{path}",
            content=data,
            headers={
                "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
                # New sb_secret_ keys are not JWTs: Storage needs them as apikey too (d1751fb).
                "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
                "Content-Type": content_type,
                "x-upsert": "true",
                "cache-control": "max-age=31536000",
            },
        )
        resp.raise_for_status()
    return f"{settings.SUPABASE_URL}/storage/v1/object/public/{_BUCKET}/{path}"


async def generate_step_visual(visual_description: str, uid: str | None, *,
                               minor: bool = True, region: str | None = None) -> dict | None:
    """Budget-checked, best-effort. Returns
    {"url", "model", "content_type", "content_hash", "size_bytes", "cost_cents",
    "prompt_hash"} on success, None on any failure (storage disabled, learner
    budget or EVE cap exhausted, kill switch, breaker open, provider error) --
    callers must treat None as "fall back to a cheaper strategy" (spec section 27)."""
    from app.services.subscription_service import check_budget, record_image_usage

    from app.services.eve_routing_service import provider_allowed, sanitize_outbound

    if not images_enabled():
        logger.debug("visual image generation skipped: storage not configured")
        return None
    # EVE Phase 3 / C4: only an admitted provider, and only the sanitised brief.
    provider = get_config("visual_image")["provider"]
    if not provider_allowed(provider, region, minor):
        logger.info("visual image generation skipped: provider %s not admitted", provider)
        return None
    visual_description = sanitize_outbound(visual_description)
    if not visual_description:
        return None
    if uid:
        allowed, _ = check_budget(uid)
        if not allowed:
            logger.info("visual image generation skipped: budget exhausted uid=%s", uid)
            return None

    est_cents = cost_for_images(get_config("visual_image")["model"], 1, _IMAGE_QUALITY)
    reservation, crossings = await asyncio.to_thread(governor.reserve, "A", "T2", est_cents, "openai")
    await governor.send_alerts(crossings)
    if reservation is None:
        logger.info("visual image generation skipped: EVE governor denied T2")
        return None

    try:
        data, model, content_type = await generate_visual_image(visual_description)
    except Exception:
        logger.warning("visual image generation failed", exc_info=True)
        governor.record_provider_result("openai", False)
        await asyncio.to_thread(governor.release, reservation)
        return None
    governor.record_provider_result("openai", True)
    cost_cents = cost_for_images(model, 1, _IMAGE_QUALITY)
    await asyncio.to_thread(governor.settle, reservation, cost_cents)

    try:
        content_hash = hashlib.sha256(data).hexdigest()[:16]
        url = await upload_visual_image(content_hash, data, content_type)
    except Exception:
        # The image was paid for; the spend stays recorded.
        logger.warning("visual image upload failed", exc_info=True)
        return None
    if uid:
        record_image_usage(uid, model, interaction_type="visual_image", quality=_IMAGE_QUALITY)
    return {"url": url, "model": model, "content_type": content_type, "content_hash": content_hash,
            "size_bytes": len(data), "cost_cents": cost_cents, "prompt_hash": prompt_hash(visual_description)}
