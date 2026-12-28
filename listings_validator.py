from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


FIVE_CEA_FIELDS = (
    "salesperson_name",
    "cea_reg_no",
    "contact_number",
    "agency_name",
    "agency_licence_no",
)

DYNAMIC_DAYS = 7
SEMI_DYNAMIC_DAYS = 14
STATIC_DAYS = 90

REJECT_TEXT = re.compile(r"\b(?:nego|negotiable|valuation|ura)\b|minimum\s+\d+\s+months?", re.IGNORECASE)
ALLOWED_ASSET_HOSTS = {
    "cdn.property.example",
    "assets.example.com",
}


class ListingValidationError(ValueError):
    pass


def _parse_iso(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
        return parsed
    except (TypeError, ValueError):
        return None


def validate_listing(row: Dict[str, Any]) -> None:
    missing = [key for key in FIVE_CEA_FIELDS if not str(row.get(key, "")).strip()]
    if missing:
        raise ListingValidationError("missing CEA identifiers: " + ", ".join(missing))

    representation = row.get("representation")
    listing_category = str(row.get("listing_category", "")).strip().lower()
    allowed_representation = (
        ("developer_appointed", "buyer_agent")
        if listing_category == "new_launch"
        else ("seller", "landlord")
    )
    if representation not in allowed_representation:
        raise ListingValidationError(
            "representation must be developer_appointed or buyer_agent"
            if listing_category == "new_launch"
            else "representation must be seller or landlord"
        )

    listing_id = str(row.get("listing_id", "")).strip()
    if not listing_id:
        raise ListingValidationError("listing_id is required")

    transaction_type = str(row.get("transaction_type", "")).strip().lower()
    if transaction_type not in ("sale", "rent"):
        raise ListingValidationError("transaction_type must be sale or rent")

    if listing_category == "new_launch":
        project_status = str(row.get("project_status", "")).strip().lower()
        if project_status not in ("pre_eoi", "launched", "fully_sold", "halted"):
            raise ListingValidationError("invalid project_status")
        if row.get("approval_for_sale_verified") is not True:
            raise ListingValidationError("new launch requires approval_for_sale_verified")
        required_launch_fields = (
            "street_name",
            "lease_commencement_date",
            "lease_term",
            "top_csc_status",
        )
        missing_launch = [key for key in required_launch_fields if not str(row.get(key, "")).strip()]
        if missing_launch:
            raise ListingValidationError("missing new-launch particulars: " + ", ".join(missing_launch))
        if "indicative_from_price" not in row or not isinstance(row["indicative_from_price"], int):
            raise ListingValidationError("new launch requires typed indicative_from_price")
        assets = row.get("collateral_assets")
        if assets is not None:
            if not isinstance(assets, dict):
                raise ListingValidationError("collateral_assets must be a dictionary")
            for asset_key, asset in assets.items():
                if not isinstance(asset, dict):
                    raise ListingValidationError("invalid collateral asset")
                asset_version = str(asset.get("asset_version_date", "")).strip()
                if asset_version:
                    try:
                        parsed_ver = date.fromisoformat(asset_version[:10])
                    except ValueError as exc:
                        raise ListingValidationError("invalid asset_version_date format") from exc
                    if parsed_ver < date(2026, 12, 31):
                        raise ListingValidationError("asset_version_date predates 2026-12-31")
                if str(asset_key).lower().startswith("floorplan") and asset.get("balcony_screen_drawings_verified") is not True:
                    raise ListingValidationError("floorplan balcony-screen drawings require verification")
                url = str(asset.get("url", "")).strip()
                if url:
                    try:
                        from urllib.parse import urlparse
                        host = urlparse(url).hostname or ""
                    except Exception:
                        host = ""
                    if host not in ALLOWED_ASSET_HOSTS:
                        raise ListingValidationError("collateral asset URL host is not allowlisted")

    if listing_category != "new_launch":
        if not isinstance(row.get("asking_price" if transaction_type == "sale" else "asking_rent"), int):
            raise ListingValidationError("asking_price/asking_rent must be an integer")
        if transaction_type == "sale":
            price = row["asking_price"]
            if price < 50000 or price > 100000000:
                raise ListingValidationError("sale asking_price magnitude out of range")
            if "asking_rent" in row:
                raise ListingValidationError("sale listing cannot contain asking_rent")
        else:
            rent = row["asking_rent"]
            if rent < 100 or rent > 500000:
                raise ListingValidationError("rental asking_rent magnitude out of range")
            if "asking_price" in row:
                raise ListingValidationError("rental listing cannot contain asking_price")

    for key, value in row.items():
        if isinstance(value, str) and REJECT_TEXT.search(value):
            raise ListingValidationError(f"rule/negotiation string rejected in {key}")


def validate_catalog(catalog: Iterable[Dict[str, Any]]) -> None:
    rows = list(catalog)
    seen_identifiers: set[str] = set()
    for row in rows:
        validate_listing(row)
        listing_id = str(row["listing_id"]).strip().lower()
        if listing_id in seen_identifiers:
            raise ListingValidationError(f"duplicate listing_id: {listing_id}")
        seen_identifiers.add(listing_id)
        aliases = row.get("aliases") or []
        if isinstance(aliases, (list, tuple, set)):
            for alias in aliases:
                norm_alias = str(alias).strip().lower()
                if not norm_alias:
                    continue
                if norm_alias in seen_identifiers:
                    raise ListingValidationError(f"listing_id alias collision: {norm_alias}")
                seen_identifiers.add(norm_alias)


def freshness_days(row: Dict[str, Any]) -> int:
    tier = str(row.get("freshness_tier", "")).lower()
    if tier == "dynamic":
        return DYNAMIC_DAYS
    if tier == "semi_dynamic":
        return SEMI_DYNAMIC_DAYS
    if tier == "static":
        return STATIC_DAYS
    return DYNAMIC_DAYS if str(row.get("transaction_type", "")).lower() == "sale" else SEMI_DYNAMIC_DAYS


def is_listing_fresh(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(timezone(timedelta(hours=8)))
    verified = _parse_iso(row.get("verified_at"))
    if not verified:
        return False
    if verified.tzinfo is None:
        verified = verified.replace(tzinfo=timezone(timedelta(hours=8)))
    return now - verified <= timedelta(days=freshness_days(row))


def load_catalog(path: str = "listings.json") -> Tuple[Dict[str, Dict[str, Any]], int]:
    file_path = Path(path)
    if not file_path.exists():
        return {}, 0
    raw = json.loads(file_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        version = 0
        rows = raw
    else:
        version = int(raw.get("cache_version", 0))
        rows = raw.get("listings", [])
    validate_catalog(rows)
    return {str(row["listing_id"]): row for row in rows}, version


def atomic_write_catalog(
    path: str,
    listings: List[Dict[str, Any]],
    cache_version: int,
    audit: Optional[Any] = None,
) -> int:
    validate_catalog(listings)
    parent = Path(path).parent
    parent.mkdir(parents=True, exist_ok=True)
    new_version = cache_version + 1
    payload = {"cache_version": new_version, "listings": listings}
    fd, temp_path = tempfile.mkstemp(prefix=".listings-", suffix=".tmp", dir=str(parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, str(Path(path).with_name("listings.json.tmp")))
        os.replace(str(Path(path).with_name("listings.json.tmp")), path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return new_version
