from __future__ import annotations

from datetime import date
from typing import Dict, Optional
from urllib.parse import urlparse

from listings_validator import ALLOWED_ASSET_HOSTS


def resolve_asset_url(
    listing: Dict[str, object],
    exact_asset_key: str,
) -> Optional[str]:
    assets = listing.get("collateral_assets")
    if not isinstance(assets, dict):
        return None
    asset = assets.get(exact_asset_key)
    if not isinstance(asset, dict):
        return None
    url = asset.get("url")
    if not isinstance(url, str) or not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http"):
        return None
    if parsed.hostname not in ALLOWED_ASSET_HOSTS:
        return None
    if str(exact_asset_key).lower().startswith("floorplan"):
        if asset.get("balcony_screen_drawings_verified") is not True:
            return None
    raw_ver = str(asset.get("asset_version_date", "")).strip()
    if not raw_ver:
        return None
    try:
        if date.fromisoformat(raw_ver[:10]) < date(2026, 12, 31):
            return None
    except ValueError:
        return None
    return url
