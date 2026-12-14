from fastapi import APIRouter, Request

from app.core.geo import detect_country_async

router = APIRouter()


@router.get("/country")
async def get_country(request: Request):
    """Detect user country from IP. Returns ISO 3166-1 alpha-2 code.
    Checkout uses the same lookup (core/geo.py), so the currency shown is the one charged."""
    return {"country": await detect_country_async(request)}
