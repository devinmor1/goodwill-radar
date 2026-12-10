"""ShopGoodwill search client.

Uses only the public search endpoint that shopgoodwill.com's own search page calls. No login, no item-detail
scraping (that endpoint sits behind Azure WAF for server IPs, and we do not try to get around it).

Guard rails (all enforced here, not in callers):
- one request at a time, spacing from settings (default 120 s, matching robots.txt Crawl-delay)
- hourly and daily budgets
- honors Retry-After, exponential backoff
- circuit breaker: repeated failures, a WAF/CAPTCHA page or 403/429 stops collection and raises an alert
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import timedelta
from typing import Any

import httpx

from . import db, settings
from .timeutil import iso, parse_iso, sgw_local_to_utc, utcnow

SEARCH_URL = "https://buyerapi.shopgoodwill.com/api/Search/ItemListing"
ITEM_URL = "https://shopgoodwill.com/item/{id}"
USER_AGENT = "Mozilla/5.0 (compatible; GoodwillRadar/1.0; personal auction alerts; low volume)"

_lock = threading.Lock()


class CollectionBlocked(Exception):
    """Raised when we must stop: budget spent, breaker open, or the site pushed back."""


def base_body() -> dict[str, Any]:
    return {
        "isSize": False, "isWeddingCatagory": "false", "isMultipleCategoryIds": False,
        "isFromHeaderMenuTab": False, "layout": "", "isFromHomePage": False, "searchText": "",
        "selectedGroup": "", "selectedCategoryIds": "", "selectedSellerIds": "", "lowPrice": "0",
        "highPrice": "999999", "searchBuyNowOnly": "", "searchPickupOnly": "false", "searchNoPickupOnly": "false",
        "searchOneCentShippingOnly": "false", "searchDescriptions": "false", "searchClosedAuctions": "false",
        "closedAuctionEndingDate": "1/1/0001", "closedAuctionDaysBack": "7", "searchCanadaShipping": "false",
        "searchInternationalShippingOnly": "false", "sortColumn": "1", "page": "1", "pageSize": "40",
        "sortDescending": "false", "savedSearchId": 0, "useBuyerPrefs": "true", "searchUSOnlyShipping": "false",
        "categoryLevelNo": "1", "categoryLevel": 1, "categoryId": 0, "partNumber": "", "catIds": "",
    }


# ------------------------------------------------------------------ breaker + budget state
def _state(key: str, default: Any = None) -> Any:
    r = db.q1("SELECT value FROM settings WHERE key=?", (f"x_state_{key}",))
    return db.jload(r["value"], default) if r else default


def _set_state(key: str, value: Any) -> None:
    db.ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          (f"x_state_{key}", db.jdump(value)))


def breaker_status() -> dict[str, Any]:
    return {
        "open_until": _state("breaker_open_until"),
        "reason": _state("breaker_reason"),
        "consecutive_failures": _state("consecutive_failures", 0),
        "last_success": _state("last_success"),
        "last_request": _state("last_request"),
    }


def reset_breaker() -> None:
    _set_state("breaker_open_until", None)
    _set_state("breaker_reason", None)
    _set_state("consecutive_failures", 0)


def _trip(reason: str, minutes: int | None = None, hard: bool = False) -> None:
    mins = minutes or settings.get("circuit_breaker_cooldown_minutes")
    until = utcnow() + timedelta(days=3650 if hard else 0, minutes=0 if hard else mins)
    _set_state("breaker_open_until", iso(until))
    _set_state("breaker_reason", reason)
    db.ex("INSERT INTO audit_log(ts,actor,action,detail) VALUES(?,?,?,?)",
          (iso(utcnow()), "collector", "breaker_open", reason))
    try:
        from . import notify
        notify.system_alert("Collection paused", f"{reason}. Open Goodwill Radar > System to review and resume.",
                            fingerprint=f"breaker:{reason[:40]}:{iso(utcnow())[:13]}")
    except Exception:
        pass


def budget_status() -> dict[str, Any]:
    now = utcnow()
    hour = db.q1("SELECT COUNT(*) c FROM request_log WHERE host='sgw' AND ts>=?", (iso(now - timedelta(hours=1)),))["c"]
    day = db.q1("SELECT COUNT(*) c FROM request_log WHERE host='sgw' AND ts>=?", (iso(now - timedelta(days=1)),))["c"]
    return {"last_hour": hour, "last_day": day,
            "hourly_budget": settings.get("hourly_request_budget"),
            "daily_budget": settings.get("daily_request_budget")}


def can_request() -> tuple[bool, str]:
    if not settings.get("live_collection_enabled"):
        return False, "live collection is switched off"
    until = parse_iso(_state("breaker_open_until"))
    if until and until > utcnow():
        return False, f"paused: {_state('breaker_reason')}"
    b = budget_status()
    if b["last_hour"] >= b["hourly_budget"]:
        return False, "hourly request budget used"
    if b["last_day"] >= b["daily_budget"]:
        return False, "daily request budget used"
    return True, "ok"


def _log(path: str, status: int, ms: int, note: str = "") -> None:
    db.ex("INSERT INTO request_log(ts,host,path,status,ms,note) VALUES(?,?,?,?,?,?)",
          (iso(utcnow()), "sgw", path, status, ms, note[:200]))


def _looks_blocked(resp: httpx.Response) -> str | None:
    ct = resp.headers.get("content-type", "")
    if resp.status_code in (403, 429, 503):
        return f"ShopGoodwill returned HTTP {resp.status_code}"
    if "text/html" in ct:
        body = resp.text[:4000].lower()
        if "captcha" in body or "azure waf" in body or "access denied" in body or "are you a robot" in body:
            return "ShopGoodwill showed a firewall/CAPTCHA page"
        return "unexpected HTML response from search API"
    return None


def search(body_overrides: dict[str, Any], *, client: httpx.Client | None = None) -> dict[str, Any]:
    """One search request, fully guarded. Returns parsed JSON."""
    with _lock:
        ok, why = can_request()
        if not ok:
            raise CollectionBlocked(why)
        spacing = max(2, int(settings.get("request_spacing_seconds")))
        last = parse_iso(_state("last_request"))
        if last:
            wait = spacing - (utcnow() - last).total_seconds()
            if wait > 0:
                time.sleep(wait)
        body = base_body()
        for k, v in body_overrides.items():
            base = body.get(k)
            if isinstance(base, bool):
                body[k] = bool(v)
            elif isinstance(base, int):
                body[k] = int(v)
            else:
                body[k] = str(v).lower() if isinstance(v, bool) else str(v)
        own = client is None
        client = client or httpx.Client(timeout=30)
        attempt = 0
        try:
            while True:
                attempt += 1
                t0 = time.time()
                _set_state("last_request", iso(utcnow()))
                try:
                    resp = client.post(SEARCH_URL, json=body, headers={
                        "User-Agent": USER_AGENT, "Accept": "application/json",
                        "Content-Type": "application/json", "Origin": "https://shopgoodwill.com",
                        "Referer": "https://shopgoodwill.com/",
                    })
                except httpx.HTTPError as e:
                    _log("search", 0, int((time.time() - t0) * 1000), str(e))
                    _fail(f"network error: {e.__class__.__name__}")
                    if attempt >= 3:
                        raise CollectionBlocked(f"network error after {attempt} tries")
                    time.sleep(min(300, spacing * (2 ** attempt)))
                    continue
                ms = int((time.time() - t0) * 1000)
                _log("search", resp.status_code, ms, body.get("searchText", "")[:80])
                blocked = _looks_blocked(resp)
                if resp.status_code == 429 or resp.status_code == 503:
                    ra = resp.headers.get("Retry-After")
                    wait_s = int(ra) if ra and ra.isdigit() else 0
                    _trip(f"{blocked} (rate limited)", minutes=max(settings.get("circuit_breaker_cooldown_minutes"),
                                                                   wait_s // 60 + 1))
                    raise CollectionBlocked(blocked or "rate limited")
                if blocked:
                    hard = "captcha" in blocked.lower() or "firewall" in blocked.lower() or resp.status_code == 403
                    _trip(blocked, hard=hard)
                    raise CollectionBlocked(blocked)
                if resp.status_code >= 400:
                    _fail(f"HTTP {resp.status_code}")
                    if attempt >= 3:
                        raise CollectionBlocked(f"HTTP {resp.status_code}")
                    time.sleep(min(300, spacing * (2 ** attempt)))
                    continue
                try:
                    data = resp.json()
                except ValueError:
                    _fail("bad JSON")
                    raise CollectionBlocked("bad JSON from search API")
                _set_state("consecutive_failures", 0)
                _set_state("last_success", iso(utcnow()))
                return data
        finally:
            if own:
                client.close()


def _fail(reason: str) -> None:
    n = int(_state("consecutive_failures", 0)) + 1
    _set_state("consecutive_failures", n)
    if n >= int(settings.get("circuit_breaker_failures")):
        _trip(f"{n} failures in a row ({reason})")


# ------------------------------------------------------------------ parsing
def clean_image_url(u: str | None) -> str | None:
    if not u:
        return None
    return u.replace("\\", "/")


def parse_items(data: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    sr = (data or {}).get("searchResults") or {}
    items = sr.get("items") or []
    out = []
    for it in items:
        if it.get("listingType", 0) not in (0, None):
            pass  # keep buy-now listings too; they still show up as opportunities
        out.append({
            "id": int(it["itemId"]),
            "title": (it.get("title") or "").strip(),
            "category_id": it.get("categoryId"),
            "category_name": it.get("categoryName"),
            "cat_full": it.get("catFullName"),
            "seller_id": it.get("sellerId"),
            "current_price": float(it.get("currentPrice") or 0),
            "minimum_bid": float(it.get("minimumBid") or 0),
            "num_bids": int(it.get("numBids") or 0),
            "buy_now_price": float(it.get("buyNowPrice") or 0),
            "shipping_price": float(it.get("shippingPrice") or 0),
            "start_time": iso(sgw_local_to_utc(it.get("startTime"))),
            "end_time": iso(sgw_local_to_utc(it.get("endTime"))),
            "image_url": clean_image_url(it.get("imageURL")),
            "raw": it,
        })
    return out, int(sr.get("itemCount") or 0)


def parse_seller_ids_from_url(url: str) -> list[int]:
    """Accept a pasted ShopGoodwill advanced-search URL and pull seller IDs out of it."""
    import re
    from urllib.parse import parse_qs, unquote, urlparse

    u = unquote(url.strip())
    if re.fullmatch(r"[\d,\s]+", u):
        return sorted({int(x) for x in re.findall(r"\d+", u)})
    ids: list[int] = []
    try:
        qs = parse_qs(urlparse(u).query)
        for k, vals in qs.items():
            if "seller" in k.lower() or k.lower() in ("s", "sid", "sids"):
                for v in vals:
                    ids += [int(x) for x in re.findall(r"\d+", v)]
    except Exception:
        pass
    if not ids:
        m = re.search(r"seller[a-z]*[=:\"]+([\d,\s]+)", u, re.I)
        if m:
            ids = [int(x) for x in re.findall(r"\d+", m.group(1))]
    return sorted(set(ids))


# ------------------------------------------------------------------ images (CDN, not the auction site)
IMAGE_DIR = os.path.join(db.DATA_DIR, "images")


def cached_image(url: str | None, client: httpx.Client | None = None) -> tuple[str | None, str | None]:
    """Download a listing image once; returns (path, sha1). Unchanged URLs are never re-downloaded."""
    if not url:
        return None, None
    row = db.q1("SELECT path, sha1, status FROM image_cache WHERE url=?", (url,))
    if row and row["path"] and os.path.exists(row["path"]):
        return row["path"], row["sha1"]
    if row and row["status"] and row["status"] >= 400:
        return None, None
    os.makedirs(IMAGE_DIR, exist_ok=True)
    own = client is None
    client = client or httpx.Client(timeout=30)
    try:
        r = client.get(url, headers={"User-Agent": USER_AGENT})
        if r.status_code != 200 or not r.content:
            db.ex("INSERT OR REPLACE INTO image_cache(url,path,sha1,bytes,fetched_at,status) VALUES(?,?,?,?,?,?)",
                  (url, None, None, 0, iso(utcnow()), r.status_code))
            return None, None
        sha = hashlib.sha1(r.content).hexdigest()
        path = os.path.join(IMAGE_DIR, sha[:2], sha + ".jpg")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(r.content)
        db.ex("INSERT OR REPLACE INTO image_cache(url,path,sha1,bytes,fetched_at,status) VALUES(?,?,?,?,?,?)",
              (url, path, sha, len(r.content), iso(utcnow()), 200))
        return path, sha
    except httpx.HTTPError:
        return None, None
    finally:
        if own:
            client.close()


def item_url(item_id: int) -> str:
    return ITEM_URL.format(id=item_id)


def dumps_raw(it: dict[str, Any]) -> str:
    return json.dumps(it.get("raw", {}), separators=(",", ":"))
