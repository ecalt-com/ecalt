"""EVE Phase 6: Track B publisher hub (plans/eve-visual-engine, D6).

Posts approved packs to Telegram (channel via the Bot API), LinkedIn
(organisation page, Posts API) and Facebook (Page, Graph API).

Nothing is ever posted unless ALL of these hold (`guard`):
- ENVIRONMENT == "production" (local and dev share prod infrastructure and
  once double-sent emails; README C10),
- EVE_TRACK_B_ENABLED is on and EVE_TRACK_B_DRY_RUN is off,
- the platform is listed in EVE_TRACK_B_PLATFORMS (default: none),
- no kill switch covers it ('eve', 'track:B', 'publisher:<platform>'),
- the platform's credentials are configured.
Otherwise the receipt records why ('dry_run' or 'skipped') and nothing leaves.

Idempotency: one publish_receipts row per pack + platform + variant; a posted
receipt is never posted again. Partial success is normal (each platform on
its own); a platform that fails track_b_max_attempts times is dead-lettered
('dead') and the pack is 'partial' or 'failed'.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Optional, Protocol

from app.core.config import settings
from app.core.database import get_db
from app.services import eve_cost_governor_service as governor

logger = logging.getLogger(__name__)

TERMINAL = ("posted", "dry_run", "dead", "skipped")


class PublishError(Exception):
    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Post:
    text: str
    link: str
    image_url: Optional[str]
    title: str


class Publisher(Protocol):
    platform: str

    def configured(self) -> bool: ...

    async def publish(self, post: Post) -> tuple[str, str]: ...


async def _post(url: str, *, data: dict | None = None, json_body: dict | None = None,
                headers: dict | None = None) -> "object":
    import httpx

    async with httpx.AsyncClient(timeout=30.0) as client:
        return await client.post(url, data=data, json=json_body, headers=headers or {})


def _raise_for(resp, platform: str) -> None:
    if 200 <= resp.status_code < 300:
        return
    retryable = resp.status_code == 429 or resp.status_code >= 500
    # Never log or store credentials; the body of an error is safe to keep short.
    raise PublishError(f"{platform} HTTP {resp.status_code}: {resp.text[:200]}", retryable=retryable)


class TelegramPublisher:
    platform = "telegram"

    def configured(self) -> bool:
        return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHANNEL_ID)

    async def publish(self, post: Post) -> tuple[str, str]:
        base = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}"
        chat = settings.TELEGRAM_CHANNEL_ID
        if post.image_url and len(post.text) <= 1024:
            resp = await _post(f"{base}/sendPhoto", data={"chat_id": chat, "photo": post.image_url, "caption": post.text})
        else:
            resp = await _post(f"{base}/sendMessage", data={"chat_id": chat, "text": post.text[:4096]})
        _raise_for(resp, self.platform)
        msg = resp.json().get("result") or {}
        msg_id = str(msg.get("message_id", ""))
        username = ((msg.get("chat") or {}).get("username")) or ""
        return msg_id, (f"https://t.me/{username}/{msg_id}" if username and msg_id else "")


class LinkedInPublisher:
    platform = "linkedin"
    API_VERSION = "202501"

    def configured(self) -> bool:
        return bool(settings.LINKEDIN_ACCESS_TOKEN and settings.LINKEDIN_ORG_URN)

    async def publish(self, post: Post) -> tuple[str, str]:
        body = {
            "author": settings.LINKEDIN_ORG_URN,
            "commentary": post.text,
            "visibility": "PUBLIC",
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        if post.link:
            body["content"] = {"article": {"source": post.link, "title": post.title[:200]}}
        resp = await _post("https://api.linkedin.com/rest/posts", json_body=body, headers={
            "Authorization": f"Bearer {settings.LINKEDIN_ACCESS_TOKEN}",
            "LinkedIn-Version": self.API_VERSION, "X-Restli-Protocol-Version": "2.0.0",
        })
        _raise_for(resp, self.platform)
        urn = resp.headers.get("x-restli-id", "")
        return urn, (f"https://www.linkedin.com/feed/update/{urn}" if urn else "")


class FacebookPublisher:
    platform = "facebook"
    GRAPH = "https://graph.facebook.com/v21.0"

    def configured(self) -> bool:
        return bool(settings.FACEBOOK_PAGE_ID and settings.FACEBOOK_PAGE_TOKEN)

    async def publish(self, post: Post) -> tuple[str, str]:
        page, token = settings.FACEBOOK_PAGE_ID, settings.FACEBOOK_PAGE_TOKEN
        if post.image_url:
            resp = await _post(f"{self.GRAPH}/{page}/photos",
                               data={"url": post.image_url, "caption": post.text, "access_token": token})
        else:
            resp = await _post(f"{self.GRAPH}/{page}/feed",
                               data={"message": post.text, "link": post.link, "access_token": token})
        _raise_for(resp, self.platform)
        data = resp.json()
        post_id = str(data.get("post_id") or data.get("id") or "")
        return post_id, (f"https://www.facebook.com/{post_id}" if post_id else "")


PUBLISHERS: dict[str, Publisher] = {p.platform: p for p in (TelegramPublisher(), LinkedInPublisher(),
                                                            FacebookPublisher())}


def enabled_platforms() -> set[str]:
    return {p.strip().lower() for p in (settings.EVE_TRACK_B_PLATFORMS or "").split(",") if p.strip()}


def guard(platform: str) -> tuple[str, str]:
    """('post', '') when posting is allowed, else (receipt status, reason)."""
    if settings.ENVIRONMENT != "production":
        return "dry_run", f"not production (ENVIRONMENT={settings.ENVIRONMENT})"
    if not settings.EVE_TRACK_B_ENABLED:
        return "dry_run", "EVE_TRACK_B_ENABLED is off"
    if settings.EVE_TRACK_B_DRY_RUN:
        return "dry_run", "EVE_TRACK_B_DRY_RUN is on"
    if platform not in PUBLISHERS:
        return "skipped", "unknown platform"
    if platform not in enabled_platforms():
        return "skipped", "platform not in EVE_TRACK_B_PLATFORMS"
    try:
        tripped = governor._tripped_switches()
    except Exception:
        return "skipped", "kill switches unreadable"  # fail closed
    for scope in ("eve", "track:B", f"publisher:{platform}"):
        if scope in tripped:
            return "skipped", f"kill switch {scope}"
    if not PUBLISHERS[platform].configured():
        return "skipped", "credentials not configured"
    return "post", ""


# ── Receipts ──────────────────────────────────────────────────────────────────

def _load(pack_id: str) -> Optional[dict]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, status, brief, variants, visual FROM content_packs WHERE id = %s", (pack_id,))
            pack = cur.fetchone()
            if not pack:
                return None
            cur.execute("SELECT platforms FROM pack_approvals WHERE pack_id = %s AND decision = 'approved' "
                        "ORDER BY id DESC LIMIT 1", (pack_id,))
            row = cur.fetchone()
            return {**dict(pack), "platforms": (row or {}).get("platforms") or []}


def _receipt(pack_id: str, platform: str, variant: str = "a") -> dict:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO publish_receipts (pack_id, platform, variant) VALUES (%s, %s, %s) "
                "ON CONFLICT (pack_id, platform, variant) DO NOTHING",
                (pack_id, platform, variant),
            )
            cur.execute("SELECT id, status, attempts FROM publish_receipts "
                        "WHERE pack_id = %s AND platform = %s AND variant = %s", (pack_id, platform, variant))
            return dict(cur.fetchone())


def _update_receipt(receipt_id: int, status: str, *, attempt: bool = False, external_id: str | None = None,
                    external_url: str | None = None, error: str | None = None) -> None:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE publish_receipts SET status = %s, attempts = attempts + %s, "
                "external_id = COALESCE(%s, external_id), external_url = COALESCE(%s, external_url), "
                "last_error = %s, updated_at = now() WHERE id = %s",
                (status, 1 if attempt else 0, external_id, external_url, (error or None) and error[:500], receipt_id),
            )


def _claim(pack_id: str) -> bool:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE content_packs SET status = 'publishing' WHERE id = %s "
                        "AND status IN ('approved', 'publishing') RETURNING id", (pack_id,))
            return cur.fetchone() is not None


def _finish(pack_id: str) -> str:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM publish_receipts WHERE pack_id = %s", (pack_id,))
            statuses = [r["status"] for r in cur.fetchall()]
            if any(s not in TERMINAL for s in statuses):
                final = "publishing"  # retried by the next run
            elif statuses and all(s == "posted" for s in statuses):
                final = "published"
            elif any(s == "posted" for s in statuses):
                final = "partial"
            elif statuses and all(s == "dry_run" for s in statuses):
                final = "published"  # a dry run: receipts say nothing left the building
            else:
                final = "failed"
            cur.execute("UPDATE content_packs SET status = %s WHERE id = %s", (final, pack_id))
            return final


async def publish_pack(pack_id: str) -> dict:
    pack = await asyncio.to_thread(_load, pack_id)
    if not pack or pack["status"] not in ("approved", "publishing"):
        return {"pack_id": pack_id, "status": (pack or {}).get("status", "not_found"), "receipts": {}}
    if not await asyncio.to_thread(_claim, pack_id):
        return {"pack_id": pack_id, "status": "not_claimed", "receipts": {}}
    cfg = await asyncio.to_thread(governor.get_budget_config)
    max_attempts = int(cfg.get("track_b_max_attempts", 3))
    variants = pack["variants"] if isinstance(pack["variants"], dict) else json.loads(pack["variants"])
    visual = pack["visual"] if isinstance(pack["visual"], (dict, type(None))) else json.loads(pack["visual"])
    brief = pack["brief"] if isinstance(pack["brief"], dict) else json.loads(pack["brief"])
    results = {}
    for platform in pack["platforms"]:
        variant = variants.get(platform)
        receipt = await asyncio.to_thread(_receipt, pack_id, platform)
        if receipt["status"] in TERMINAL:
            results[platform] = receipt["status"]  # idempotent: never post twice
            continue
        if not variant:
            await asyncio.to_thread(_update_receipt, receipt["id"], "skipped", error="no variant for platform")
            results[platform] = "skipped"
            continue
        action, reason = guard(platform)
        if action != "post":
            await asyncio.to_thread(_update_receipt, receipt["id"], action, error=reason)
            results[platform] = action
            continue
        post = Post(text=variant["final"], link=variant.get("link", ""),
                    image_url=(visual or {}).get("url"), title=brief.get("topic", ""))
        try:
            external_id, url = await PUBLISHERS[platform].publish(post)
            await asyncio.to_thread(_update_receipt, receipt["id"], "posted", attempt=True,
                                    external_id=external_id, external_url=url)
            results[platform] = "posted"
        except Exception as e:
            retryable = getattr(e, "retryable", True)
            dead = not retryable or receipt["attempts"] + 1 >= max_attempts
            status = "dead" if dead else "failed"
            await asyncio.to_thread(_update_receipt, receipt["id"], status, attempt=True,
                                    error=str(e) if isinstance(e, PublishError) else type(e).__name__)
            logger.warning("track b: %s publish %s for pack %s", platform, status, pack_id)
            results[platform] = status
    final = await asyncio.to_thread(_finish, pack_id)
    return {"pack_id": pack_id, "status": final, "receipts": results}


def due_packs(limit: int = 20) -> list[str]:
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM content_packs WHERE (status = 'approved' AND scheduled_for <= now()) "
                        "OR status = 'publishing' ORDER BY scheduled_for NULLS LAST LIMIT %s", (limit,))
            return [str(r["id"]) for r in cur.fetchall()]


async def publish_due() -> dict:
    """Scheduler body: expire stale packs, then publish approved ones."""
    from app.services.eve_track_b_service import enabled, expire_packs

    if not enabled():
        return {"skipped": "EVE_TRACK_B_ENABLED is off"}
    expired = await asyncio.to_thread(expire_packs)
    results = [await publish_pack(pid) for pid in await asyncio.to_thread(due_packs)]
    return {"expired": expired, "published": results}
