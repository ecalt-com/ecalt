"""Where a request comes from: one answer for the pricing page and for checkout.

Both must agree, or a visitor is shown one currency and charged in another.
Order: an IP lookup on the caller's real address (core/limiter.client_ip),
then GEO_DEFAULT_COUNTRY. The Cloudflare `cf-ipcountry` header is NOT trusted:
nothing sits in front of Vercel/Railway that would set it, so any browser could
send it and pick its own currency.
"""
import ipaddress
import logging
import time

import httpx
from fastapi import Request

from app.core.config import settings
from app.core.limiter import client_ip

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[float, str]] = {}
_CACHE_TTL = 3600.0
_CACHE_MAX = 5000


def _lookup_url(ip: str) -> str:
    return f"http://ip-api.com/json/{ip}?fields=countryCode"


def _cached(ip: str) -> str | None:
    hit = _CACHE.get(ip)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    return None


def _remember(ip: str, code: str) -> str:
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.clear()
    _CACHE[ip] = (time.monotonic() + _CACHE_TTL, code)
    return code


def _usable_ip(request: Request) -> str | None:
    """A public IP worth looking up; None for private, loopback or garbage."""
    raw = client_ip(request)
    try:
        ip = ipaddress.ip_address((raw or "").strip())
    except ValueError:
        return None
    if not ip.is_global:
        return None
    return str(ip)


def detect_country(request: Request) -> str:
    """Blocking form, for plain `def` endpoints (they run in the threadpool)."""
    ip = _usable_ip(request)
    if not ip:
        return settings.GEO_DEFAULT_COUNTRY
    hit = _cached(ip)
    if hit:
        return hit
    try:
        r = httpx.get(_lookup_url(ip), timeout=2.0)
        if r.status_code == 200 and r.json().get("countryCode"):
            return _remember(ip, r.json()["countryCode"].upper())
    except Exception as e:
        logger.warning("geo.lookup_failed error=%s", type(e).__name__)
    return settings.GEO_DEFAULT_COUNTRY


async def detect_country_async(request: Request) -> str:
    ip = _usable_ip(request)
    if not ip:
        return settings.GEO_DEFAULT_COUNTRY
    hit = _cached(ip)
    if hit:
        return hit
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(_lookup_url(ip))
        if r.status_code == 200 and r.json().get("countryCode"):
            return _remember(ip, r.json()["countryCode"].upper())
    except Exception as e:
        logger.warning("geo.lookup_failed error=%s", type(e).__name__)
    return settings.GEO_DEFAULT_COUNTRY
