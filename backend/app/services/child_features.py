"""Parent-approved features and kid-safe content bands for child profiles.

A parent-managed profile (a `users` row with a `child_settings` row) may only use
the features its parent allows. Anyone without a `child_settings` row (ordinary
accounts, guests) is unrestricted. Enforcement is server-side: the frontend hides
entry points, but every gated route calls `ensure_feature_allowed`.

Plan: backend/plans/family-profiles/netflix-profiles-v2.md (G3, G4).
"""
import logging
from typing import Optional

from fastapi import HTTPException

from app.core.database import get_db

logger = logging.getLogger(__name__)

FEATURES = ("chat", "explore", "marketplace", "quiz", "mind_signature", "spark")

FEATURE_LABELS = {
    "chat": "AI chat",
    "explore": "Explore",
    "marketplace": "Community journeys",
    "quiz": "Quizzes",
    "mind_signature": "Mind Signature",
    "spark": "Spark",
}

# Defaults by profile age group, used for every feature the parent hasn't set.
# 'chat' is not stored in the jsonb: child_settings.chat_enabled stays its single
# source of truth (it is already enforced by core.auth.ensure_chat_allowed).
_CHILD_DEFAULTS = {
    "chat": False, "explore": True, "marketplace": False,
    "quiz": True, "mind_signature": False, "spark": True,
}


def default_features(age_group: Optional[str]) -> dict[str, bool]:
    if age_group == "child":
        return dict(_CHILD_DEFAULTS)
    return {k: True for k in FEATURES}


def effective_features(age_group: Optional[str], stored: Optional[dict],
                       chat_enabled: Optional[bool]) -> dict[str, bool]:
    """Age defaults overlaid with the parent's explicit choices."""
    out = default_features(age_group)
    for key, value in (stored or {}).items():
        if key in out and key != "chat" and isinstance(value, bool):
            out[key] = value
    if chat_enabled is not None:
        out["chat"] = bool(chat_enabled)
    return out


def validate_feature_keys(features: dict) -> None:
    unknown = sorted(k for k in features if k not in FEATURES)
    if unknown:
        raise HTTPException(status_code=400, detail={
            "error": "unknown_feature",
            "message": f"Unknown feature: {', '.join(unknown)}.",
        })
    if any(not isinstance(v, bool) for v in features.values()):
        raise HTTPException(status_code=400, detail={
            "error": "unknown_feature", "message": "Feature values must be true or false.",
        })


def _load(uid: str) -> Optional[dict]:
    """The profile's settings row joined to its age group, or None when `uid` has
    no child_settings row (an unrestricted account)."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT cs.features, cs.chat_enabled, cs.content_age_band, cs.managed, u.age_group_flag
                  FROM child_settings cs
                  JOIN users u ON u.uid = cs.child_uid
                 WHERE cs.child_uid = %s
                """,
                (uid,),
            )
            return cur.fetchone()


def features_for(uid: str) -> Optional[dict[str, bool]]:
    """Effective features for a managed profile, None for an unrestricted uid."""
    row = _load(uid)
    if row is None:
        return None
    return effective_features(row.get("age_group_flag"), row.get("features"), row.get("chat_enabled"))


def ensure_feature_allowed(uid: Optional[str], feature: str) -> None:
    """Raise 403 feature_disabled when the managing parent turned `feature` off.
    A no-op for accounts and guests. A failed settings lookup fails open, the same
    as ensure_chat_allowed: a database blip must not lock every learner out."""
    if not uid or feature not in FEATURES:
        return
    try:
        feats = features_for(uid)
    except Exception:
        logger.warning("child feature lookup failed uid=%s", uid, exc_info=True)
        return
    if feats is not None and not feats.get(feature, True):
        raise HTTPException(status_code=403, detail={
            "error": "feature_disabled",
            "feature": feature,
            "message": f"{FEATURE_LABELS.get(feature, feature)} is turned off for this profile. "
                       "Ask your parent to turn it on.",
        })


def feature_enabled(uid: Optional[str], feature: str) -> bool:
    """True unless this is a managed profile whose parent turned `feature` off.
    Fails open on a lookup error."""
    try:
        ensure_feature_allowed(uid, feature)
    except HTTPException:
        return False
    return True


# ── Kid-safe content bands ───────────────────────────────────────────────────

_BAND_TO_GROUPS = {
    "kids": ["kids", "all"],
    "teens": ["kids", "teens", "all"],
}


def allowed_age_groups(uid: Optional[str]) -> Optional[list[str]]:
    """Journey `age_group` values this uid may see, or None for no restriction.

    A linked child follows the parent's `content_age_band`. A parent-managed profile
    without one follows its own age group (child -> kids, teen -> teens); a teen with
    their own login is only restricted by an explicit band. Fails open on a lookup
    error, like the other parental controls."""
    if not uid:
        return None
    try:
        row = _load(uid)
    except Exception:
        logger.warning("age band lookup failed uid=%s", uid, exc_info=True)
        return None
    if row is None:
        return None
    band = row.get("content_age_band")
    if not band and row.get("managed"):
        band = {"child": "kids", "teen": "teens"}.get(row.get("age_group_flag") or "")
    return _BAND_TO_GROUPS.get(band or "")


def ensure_journey_age_ok(uid: Optional[str], journey_id: str, age_group: Optional[str] = None) -> None:
    """404 when a managed profile opens someone else's journey outside its age band.
    A profile's own journeys always pass (it generated them under its own band).
    Same response as a missing journey, so it doesn't reveal the journey exists."""
    groups = allowed_age_groups(uid)
    if groups is None:
        return
    owner = None
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT uid, age_group FROM journeys WHERE id = %s", (journey_id,))
                row = cur.fetchone()
        if row:
            owner = row.get("uid")
            age_group = row.get("age_group") or age_group
    except Exception:
        logger.warning("journey age check failed uid=%s", uid, exc_info=True)
        return
    if owner == uid:
        return
    if (age_group or "all") not in groups:
        raise HTTPException(status_code=404, detail="Journey not found")
