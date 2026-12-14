"""Runtime settings. Defaults live here; anything changed in the dashboard is stored in the DB."""
from __future__ import annotations

import copy
import os
from typing import Any

from . import db

DEFAULTS: dict[str, Any] = {
    # ---- collection ----
    "live_collection_enabled": False,      # OFF until Devin flips it (ToS unverified, see docs)
    "sample_mode": True,                   # labeled sample data shown until live data exists
    "request_spacing_seconds": 120,        # robots.txt Crawl-delay: 120 on shopgoodwill.com
    "max_concurrent_requests": 1,
    "hourly_request_budget": 30,
    "daily_request_budget": 400,
    "page_size": 40,
    "local_max_pages": 3,
    "broad_sweep_enabled": True,           # page through everything ending soonest, keep what looks valuable
    "broad_sweep_pages": 12,               # 12 pages x 40 = the next ~480 auctions to close, each scan                  # San Diego pickup scan: evaluate every listing (usually 1 page)
    "san_diego_seller_ids": [378],         # Goodwill San Diego & Imperial Counties (verified via getSellerByShortName/sandiego)
    "scan_times_pacific": ["08:00", "12:00", "15:30", "17:00"],
    "digest_time_pacific": "20:00",
    "personal_scan_times_pacific": ["08:00", "15:30"],  # personal wishlist searches run less often
    "resale_horizon_hours": 3,             # flips: focus on auctions ending within this many hours
    "resale_analysis_horizon_hours": 30,   # don't spend comps/vision on flips ending later than this
    "circuit_breaker_failures": 4,
    "circuit_breaker_cooldown_minutes": 90,
    "auto_optimize_schedule": False,
    # ---- AI ----
    "vision_enabled": True,
    "ollama_url": os.environ.get("OLLAMA_URL", "http://100.102.179.108:11434"),
    "ollama_model": os.environ.get("OLLAMA_MODEL", "qwen3-vl:8b"),       # sharper reader of labels / model numbers
    "ollama_fallback_model": "qwen2.5vl:7b",                              # used if the new one isn't pulled yet
    "ollama_proxy": os.environ.get("TAILNET_PROXY", ""),  # e.g. http://127.0.0.1:1055 (Tailscale userspace)
    # second opinion: on when a Gemini (or other OpenAI-compatible) key is in the environment
    "external_ai_enabled": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("EXTERNAL_AI_API_KEY")),
    "external_ai_base_url": ("https://generativelanguage.googleapis.com/v1beta/openai" if os.environ.get("GEMINI_API_KEY")
                             else "https://openrouter.ai/api/v1"),
    "external_ai_model": "gemini-2.5-flash" if os.environ.get("GEMINI_API_KEY") else "",
    "vision_second_opinion_below": 0.6,      # local confidence under this (or "unknown") asks the external model too
    "external_ai_monthly_budget_usd": 5.0,
    "stage2_min_score": 0.45,
    # ---- valuation ----
    "soldcomps_enabled": True,
    "soldcomps_monthly_request_cap": 95,   # free tier is 100/month
    "soldcomps_hydrate_best_offer": True,
    "discogs_enabled": True,
    "comp_cache_days": 7,
    "ebay_browse_enabled": True,           # free eBay API: ACTIVE listings (asking prices) only
    "asking_to_sold_factor": 0.70,         # value = 70% of typical asking price (asking runs above sold)
    "ai_estimate_enabled": True,           # local model gives a ballpark resale estimate (labeled, never a "sale")
    "ai_estimate_model": "gpt-oss:20b",
    "ai_estimate_haircut": 0.85,           # when only the AI estimate exists, value = 85% of its "likely" price
    "comp_windows_days": [30, 90, 180, 365],
    # ---- money ----
    "sales_tax_rate": 0.0775,              # San Diego base rate; ShopGoodwill charges tax by ship-to
    "sgw_handling_fee": 3.0,
    "default_inbound_shipping": 18.0,      # when search shows no shipping estimate
    "marketplace_fee_rate": 0.1325,        # eBay final value fee (most categories)
    "marketplace_fixed_fee": 0.40,
    "packaging_cost": 3.0,
    "outbound_shipping_small": 12.0,
    "outbound_shipping_medium": 25.0,
    "outbound_shipping_large": 60.0,
    "local_sale_fee_rate": 0.0,            # FB Marketplace / OfferUp local cash
    "pickup_transport_cost": 15.0,
    "testing_cost_untested": 5.0,
    "risk_allowance_untested": 0.15,       # fraction of resale value held back for untested items
    "bulk_unsold_fraction": 0.35,          # share of a bulk lot assumed not to sell
    "bulk_disposal_cost": 20.0,
    "min_profit": 100.0,
    "high_profit": 200.0,
    "min_roi": 0.30,
    "personal_discount_target": 0.30,
    # ---- bidding ----
    "default_bid_mode": "assisted",
    "bid_window_minutes": 180,
    "daily_spending_limit": 300.0,
    "max_concurrent_committed": 600.0,
    "per_item_max_total_default": 400.0,
    "emergency_stop": False,
    "auto_bid_submission_allowed": False,  # hard-off: no authorized mechanism exists (see docs)
    # ---- notifications ----
    "push_enabled": True,
    "email_enabled": False,
    "email_to": "",
    "notify_min_profit": 100.0,
    "notify_wu_tang": True,
    "notify_mac_miller": True,
    "notify_saved_closing_minutes": [180, 60, 15],
    "quiet_hours_pacific": ["23:30", "07:00"],
    # ---- UI ----
    "shoe_size": "10",
}

_cache: dict[str, Any] | None = None


def all_settings() -> dict[str, Any]:
    global _cache
    out = copy.deepcopy(DEFAULTS)
    try:
        for r in db.q("SELECT key, value FROM settings"):
            if r["key"] in out or r["key"].startswith("x_"):
                out[r["key"]] = db.jload(r["value"], out.get(r["key"]))
    except Exception:
        pass
    _cache = out
    return out


def get(key: str, default: Any = None) -> Any:
    s = all_settings()
    return s.get(key, DEFAULTS.get(key, default))


def put(key: str, value: Any) -> None:
    if key not in DEFAULTS and not key.startswith("x_"):
        raise KeyError(f"unknown setting {key}")
    expected = DEFAULTS.get(key)
    if expected is not None and not key.startswith("x_"):
        value = _coerce(value, expected)
    db.ex(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, db.jdump(value)),
    )


def _coerce(value: Any, expected: Any) -> Any:
    if isinstance(expected, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if isinstance(expected, int) and not isinstance(expected, bool):
        return int(float(value))
    if isinstance(expected, float):
        return float(value)
    if isinstance(expected, list):
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return list(value)
    return value


def secret(name: str, default: str = "") -> str:
    """Secrets come from the environment only; they are never stored in the DB or sent to the browser."""
    return os.environ.get(name, default)
