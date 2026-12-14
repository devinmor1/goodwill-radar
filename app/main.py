"""Goodwill Radar web app: JSON API + installable PWA."""
from __future__ import annotations

import hmac
import os
import shutil
import sqlite3
from datetime import timedelta
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import (__version__, bidding, collector, db, digest, economics, notify, pipeline, profiles, sample, settings,
               sgw, valuation, vision)
from .timeutil import hours_until, iso, parse_iso, to_pacific, utcnow

STATIC = os.path.join(os.path.dirname(__file__), "..", "static")
app = FastAPI(title="Goodwill Radar", version=__version__, docs_url=None, redoc_url=None)

SECRET = settings.secret("SECRET_KEY") or "dev-only-secret-change-me"
signer = URLSafeTimedSerializer(SECRET, salt="gr-session")
COOKIE = "gr_session"
_login_attempts: dict[str, list[float]] = {}


@app.on_event("startup")
def _startup() -> None:
    db.migrate()
    notify.vapid_keys()
    # re-run matching on open listings whenever the built-in search profiles change
    PROFILE_RULES_VERSION = 3
    if (settings.get("x_profile_rules_version") or 0) < PROFILE_RULES_VERSION:
        for r in db.q("SELECT id, title, is_local FROM listings WHERE status='open'"):
            db.ex("DELETE FROM matches WHERE listing_id=?", (r["id"],))
            pipeline._classify(r["id"], r["title"], bool(r["is_local"]), None)
        db.ex("UPDATE economics SET computed_at=NULL")
        settings.put("x_profile_rules_version", PROFILE_RULES_VERSION)
    if settings.get("sample_mode") and not db.q1("SELECT 1 FROM listings WHERE is_sample=1"):
        if not db.q1("SELECT 1 FROM listings WHERE is_sample=0"):
            sample.load()


# ------------------------------------------------------------------ auth
def authed(request: Request) -> bool:
    if not settings.secret("APP_PASSWORD"):
        return True  # local dev only; production compose always sets APP_PASSWORD
    tok = request.cookies.get(COOKIE)
    if not tok:
        return False
    try:
        signer.loads(tok, max_age=60 * 60 * 24 * 120)
        return True
    except BadSignature:
        return False


def require(request: Request) -> None:
    if not authed(request):
        raise HTTPException(401, "login required")


@app.post("/api/login")
async def login(request: Request) -> Response:
    import time
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]
    recent = [t for t in _login_attempts.get(ip, []) if time.time() - t < 900]
    if len(recent) >= 10:
        raise HTTPException(429, "too many attempts, wait 15 minutes")
    body = await request.json()
    pw = settings.secret("APP_PASSWORD")
    if not pw or not hmac.compare_digest(str(body.get("password", "")), pw):
        _login_attempts[ip] = recent + [time.time()]
        raise HTTPException(401, "wrong password")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, signer.dumps("devin"), max_age=60 * 60 * 24 * 120, httponly=True, samesite="lax",
                    secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https")
    return resp


@app.post("/api/logout")
def logout() -> Response:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/api/me")
def me(request: Request) -> dict[str, Any]:
    return {"authed": authed(request), "version": __version__}


# ------------------------------------------------------------------ health (no auth, no secrets)
@app.get("/api/health")
def health() -> dict[str, Any]:
    db.migrate()
    row = db.q1("SELECT value FROM settings WHERE key='x_state_worker_heartbeat'")
    hb = parse_iso(db.jload(row["value"])) if row else None
    worker_ok = bool(hb and (utcnow() - hb).total_seconds() < 300)
    return {"ok": True, "version": __version__, "worker_alive": worker_ok, "time": iso(utcnow())}


# ------------------------------------------------------------------ item serialization
FEED_SQL = """
SELECT l.*, e.net_profit, e.roi, e.max_bid, e.acquisition_cost, e.resale_score, e.personal_score, e.breakdown,
       a.identified_product, a.confidence AS ai_confidence, a.visual_status, a.untested, a.stage1_reasons, a.risks,
       v.conservative_value, v.most_recent_price, v.most_recent_date, v.median AS comp_median, v.n AS comp_n,
       v.evidence_type, v.confidence AS val_confidence, v.liquidity, v.ai_likely, v.ai_low, v.ai_high, v.sold_search_url,
       COALESCE(u.saved,0) saved, COALESCE(u.favorite,0) favorite, COALESCE(u.dismissed,0) dismissed,
       COALESCE(u.archived,0) archived, u.notes, u.bid_limit, COALESCE(u.purchased,0) purchased, COALESCE(u.resold,0) resold,
       u.dismissed_price,
       (SELECT group_concat(m.profile_id) FROM matches m WHERE m.listing_id=l.id) AS profile_ids,
       (SELECT group_concat(m.feed) FROM matches m WHERE m.listing_id=l.id) AS feeds,
       (SELECT group_concat(m.tags) FROM matches m WHERE m.listing_id=l.id) AS tagjson,
       (SELECT MIN(m.priority) FROM matches m WHERE m.listing_id=l.id) AS best_priority,
       (SELECT b.status FROM bids b WHERE b.listing_id=l.id ORDER BY b.id DESC LIMIT 1) AS bid_status,
       (SELECT b.max_bid FROM bids b WHERE b.listing_id=l.id ORDER BY b.id DESC LIMIT 1) AS bid_max
FROM listings l
LEFT JOIN economics e ON e.listing_id=l.id
LEFT JOIN analyses a ON a.listing_id=l.id
LEFT JOIN valuations v ON v.listing_id=l.id
LEFT JOIN user_state u ON u.listing_id=l.id
"""


def card(r: dict[str, Any]) -> dict[str, Any]:
    end = parse_iso(r.get("end_time"))
    h = hours_until(end)
    tags = set()
    for chunk in (r.get("tagjson") or "").split("],["):
        for t in chunk.replace("[", "").replace("]", "").replace('"', "").split(","):
            if t:
                tags.add(t)
    feeds = set((r.get("feeds") or "").split(",")) - {""}
    if r.get("is_local"):
        feeds.add("resale")
    pids = set((r.get("profile_ids") or "").split(",")) - {""}
    s = settings.all_settings()
    net = r.get("net_profit")
    badges = []
    if r.get("is_sample"):
        badges.append(("SAMPLE", "sample"))
    est = r.get("evidence_type") in ("sold", "asking", "ai_estimate")
    if net is not None and net >= s["high_profit"] and est:
        badges.append(("High profit", "profit-high"))
    elif net is not None and net >= s["min_profit"] and est:
        badges.append(("Profit", "profit"))
    if h is not None and 0 < h <= 3:
        badges.append(("Ending soon", "ending"))
    if "personal" in feeds:
        badges.append(("Wishlist", "wish"))
    if "alert" in tags or "purple-tape" in pids or "divine-feminine-uo" in pids:
        badges.append(("Rare", "rare"))
    if r.get("is_local"):
        badges.append(("SD pickup", "local"))
    if r.get("untested"):
        badges.append(("Untested", "warn"))
    if r.get("evidence_type") == "asking":
        badges.append(("From asking prices", "muted"))
    elif r.get("evidence_type") == "ai_estimate":
        badges.append(("AI estimate", "muted"))
    why = db.jload(r.get("stage1_reasons"), []) or []
    basis_value, basis = economics.resale_basis({**r, "median": r.get("comp_median")})
    return {
        "id": r["id"], "title": r["title"], "image_url": r.get("image_url"), "is_sample": bool(r.get("is_sample")),
        "identified": r.get("identified_product"), "ai_confidence": r.get("ai_confidence"),
        "visual_status": r.get("visual_status"),
        "current_price": r.get("current_price"), "num_bids": r.get("num_bids"), "minimum_bid": r.get("minimum_bid"),
        "shipping_price": r.get("shipping_price"), "pickup_only": bool(r.get("pickup_only")), "is_local": bool(r.get("is_local")),
        "acquisition_cost": r.get("acquisition_cost"), "most_recent_price": r.get("most_recent_price"),
        "most_recent_date": r.get("most_recent_date"), "comp_median": r.get("comp_median"), "comp_n": r.get("comp_n"),
        "resale_value": basis_value, "value_basis": basis, "evidence_type": r.get("evidence_type"),
        "val_confidence": r.get("val_confidence"), "liquidity": r.get("liquidity"),
        "ai_likely": r.get("ai_likely"), "ai_low": r.get("ai_low"), "ai_high": r.get("ai_high"),
        "sold_search_url": r.get("sold_search_url"),
        "net_profit": net, "roi": r.get("roi"), "max_bid": r.get("max_bid"),
        "personal_max_bid": (db.jload(r.get("breakdown"), {}) or {}).get("personal_max_bid"),
        "end_time": r.get("end_time"), "hours_left": h,
        "end_pacific": to_pacific(end).strftime("%a %-I:%M %p") if end else None,
        "status": r.get("status"), "feeds": sorted(feeds), "groups": sorted(tags - {"alert"}),
        "profiles": sorted(pids), "badges": badges, "why": "; ".join(why[:3]),
        "saved": bool(r.get("saved")), "favorite": bool(r.get("favorite")), "dismissed": bool(r.get("dismissed")),
        "archived": bool(r.get("archived")), "purchased": bool(r.get("purchased")), "resold": bool(r.get("resold")),
        "notes": r.get("notes"), "bid_limit": r.get("bid_limit"), "bid_status": r.get("bid_status"), "bid_max": r.get("bid_max"),
        "resale_score": r.get("resale_score"), "personal_score": r.get("personal_score"),
        "stale_price": _stale(r),
        "url": sgw.item_url(r["id"]) if not r.get("is_sample") else None,
    }


def _stale(r: dict[str, Any]) -> bool:
    ls = parse_iso(r.get("last_seen"))
    return bool(ls and (utcnow() - ls) > timedelta(hours=6) and not r.get("is_sample"))


# ------------------------------------------------------------------ feeds
@app.get("/api/feed", dependencies=[Depends(require)])
def feed(view: str = "resale", group: str = "", q: str = "", sort: str = "", limit: int = 80,
         include_sample: int = 1, profile: str = "") -> dict[str, Any]:
    where = ["1=1"]
    args: list[Any] = []
    now = iso(utcnow())
    show_hidden = view in ("history", "dismissed", "purchases")
    if not include_sample or not settings.get("sample_mode"):
        where.append("l.is_sample=0")
    if not show_hidden:
        where.append("COALESCE(u.dismissed,0)=0 AND COALESCE(u.archived,0)=0")
    if view in ("resale", "personal", "today", "ending", "local", "bulk", "saved", "search"):
        where.append("l.status='open' AND l.end_time > ?")
        args.append(now)
    order = "l.end_time ASC"
    if view == "resale":
        where.append("(l.is_local=1 OR EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.feed='resale'))")
        order = "COALESCE(e.resale_score,-1) DESC, l.end_time ASC"
    elif view == "personal":
        where.append("EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.feed='personal')")
        order = "COALESCE(e.personal_score,0) DESC, l.end_time ASC"
    elif view == "local":
        where.append("l.is_local=1")
        order = "COALESCE(e.resale_score,0) DESC, l.end_time ASC"
    elif view == "bulk":
        where.append("l.is_local=1 AND (l.title LIKE '%lot%' OR l.title LIKE '%collection%' OR l.title LIKE '%bulk%' "
                     "OR l.title LIKE '%box of%' OR l.title LIKE '%assorted%' OR l.title LIKE '%estate%')")
        order = "COALESCE(e.resale_score,0) DESC"
    elif view == "ending":
        where.append("l.end_time <= ? AND (COALESCE(e.resale_score,0)>0 OR COALESCE(e.personal_score,0)>0 OR l.is_local=1)")
        args.append(iso(utcnow() + timedelta(hours=3)))
    elif view == "today":
        where.append("l.first_seen >= ? AND EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id)")
        args.append(iso(utcnow() - timedelta(hours=24)))
        order = "COALESCE(e.resale_score,0)+COALESCE(e.personal_score,0) DESC"
    elif view == "saved":
        where.append("(COALESCE(u.saved,0)=1 OR COALESCE(u.favorite,0)=1)")
    elif view == "search":
        order = "COALESCE(e.resale_score,0)+COALESCE(e.personal_score,0) DESC, l.end_time ASC"
    if profile:
        where.append("EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.profile_id=?)")
        args.append(profile)
    elif view == "history":
        where.append("l.status='ended' AND EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id)")
        order = "l.end_time DESC"
    elif view == "purchases":
        where.append("COALESCE(u.purchased,0)=1")
        order = "u.purchased_at DESC"
    elif view == "dismissed":
        where.append("COALESCE(u.dismissed,0)=1")
        order = "u.updated_at DESC"
    if group:
        where.append("EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.tags LIKE ?)")
        args.append(f'%"{group}"%')
    if q:
        where.append("(l.title LIKE ? OR a.identified_product LIKE ?)")
        args += [f"%{q}%", f"%{q}%"]
    sorts = {"profit": "COALESCE(e.net_profit,-1e9) DESC", "roi": "COALESCE(e.roi,-1e9) DESC", "ending": "l.end_time ASC",
             "newest": "l.first_seen DESC", "price": "l.current_price ASC"}
    if sort in sorts:
        order = sorts[sort]
    # local pickup always comes first, whatever the sort (history-style views keep their own order)
    if view not in ("history", "purchases", "dismissed"):
        order = "COALESCE(l.pickup_only,0) DESC, " + order
    sql = FEED_SQL + " WHERE " + " AND ".join(where) + f" ORDER BY {order} LIMIT ?"
    rows = db.q(sql, args + [min(limit, 300)])
    return {"view": view, "items": [card(r) for r in rows], "meta": meta()}


def meta() -> dict[str, Any]:
    st = sgw.breaker_status()
    return {"last_success": st["last_success"], "sample_mode": settings.get("sample_mode"),
            "live": settings.get("live_collection_enabled"), "paused": bool(st["open_until"] and parse_iso(st["open_until"]) > utcnow()),
            "pause_reason": st["reason"], "has_local_seller": bool(settings.get("san_diego_seller_ids")),
            "counts": counts()}


def counts() -> dict[str, int]:
    now = iso(utcnow())
    r = db.q1("""SELECT
        SUM(CASE WHEN l.is_local=1 THEN 1 ELSE 0 END) local,
        SUM(CASE WHEN l.end_time <= ? THEN 1 ELSE 0 END) ending,
        SUM(CASE WHEN COALESCE(u.saved,0)=1 THEN 1 ELSE 0 END) saved
        FROM listings l LEFT JOIN user_state u ON u.listing_id=l.id
        WHERE l.status='open' AND l.end_time > ? AND COALESCE(u.dismissed,0)=0""" +
              ("" if settings.get("sample_mode") else " AND l.is_sample=0"),
              (iso(utcnow() + timedelta(hours=3)), now)) or {}
    return {k: int(v or 0) for k, v in r.items()}


@app.get("/api/item/{lid}", dependencies=[Depends(require)])
def item(lid: int) -> dict[str, Any]:
    r = db.q1(FEED_SQL + " WHERE l.id=?", (lid,))
    if not r:
        raise HTTPException(404)
    c = card(r)
    a = db.q1("SELECT * FROM analyses WHERE listing_id=?", (lid,)) or {}
    v = db.q1("SELECT * FROM valuations WHERE listing_id=?", (lid,)) or {}
    c["analysis"] = {k: (db.jload(a.get(k), []) if k in ("items_found", "alternatives", "risks", "stage1_reasons") else a.get(k))
                     for k in ("identified_product", "brand", "model", "observations", "items_found", "confidence",
                               "alternatives", "condition", "risks", "needs_more_photos", "untested", "visual_status",
                               "model_used", "stage1_score", "stage1_reasons", "updated_at")}
    c["valuation"] = {**{k: v.get(k) for k in ("query", "source", "evidence_type", "most_recent_price", "most_recent_date",
                                                "median", "mean", "low", "high", "n", "window_days", "conservative_value",
                                                "as_is_value", "liquidity", "confidence", "method_note", "updated_at",
                                                "ai_low", "ai_likely", "ai_high", "ai_note", "ai_model", "sold_search_url")},
                      "comps": db.jload(v.get("comps"), [])}
    c["economics"] = db.jload(r.get("breakdown"), {}) or {}
    c["manual_comps"] = db.q("SELECT * FROM manual_comps WHERE listing_id=? ORDER BY id DESC", (lid,))
    c["bids"] = db.q("SELECT * FROM bids WHERE listing_id=? ORDER BY id DESC", (lid,))
    c["cat_full"] = r.get("cat_full")
    c["first_seen"] = r.get("first_seen")
    c["last_seen"] = r.get("last_seen")
    c["bid_advice"] = bidding.advice(r, c.get("max_bid") or r.get("current_price") or 0)
    c["gpu"] = None
    if "gpu-16gb" in c["profiles"]:
        vram, name = profiles.gpu_vram(r["title"])
        c["gpu"] = {"model": name, "vram_gb": vram, "meets_16gb": bool(vram and vram >= 16),
                    "note": None if name else "Model not recognized; VRAM not verified."}
    db.ex("INSERT INTO user_state(listing_id, viewed, updated_at) VALUES(?,1,?) ON CONFLICT(listing_id) DO UPDATE SET viewed=1",
          (lid, iso(utcnow())))
    return c


def _ensure_state(lid: int) -> None:
    db.ex("INSERT OR IGNORE INTO user_state(listing_id, updated_at) VALUES(?,?)", (lid, iso(utcnow())))


@app.post("/api/item/{lid}/action", dependencies=[Depends(require)])
async def item_action(lid: int, request: Request) -> dict[str, Any]:
    body = await request.json()
    act = body.get("action")
    if not db.q1("SELECT 1 FROM listings WHERE id=?", (lid,)):
        raise HTTPException(404)
    _ensure_state(lid)
    now = iso(utcnow())
    simple = {"save": ("saved", 1), "unsave": ("saved", 0), "favorite": ("favorite", 1), "unfavorite": ("favorite", 0),
              "archive": ("archived", 1), "unarchive": ("archived", 0), "undismiss": ("dismissed", 0)}
    if act in simple:
        col, val = simple[act]
        db.ex(f"UPDATE user_state SET {col}=?, updated_at=? WHERE listing_id=?", (val, now, lid))
    elif act == "dismiss":
        price = db.q1("SELECT current_price FROM listings WHERE id=?", (lid,))["current_price"]
        db.ex("UPDATE user_state SET dismissed=1, dismissed_price=?, saved=0, updated_at=? WHERE listing_id=?", (price, now, lid))
    elif act == "note":
        db.ex("UPDATE user_state SET notes=?, updated_at=? WHERE listing_id=?", (str(body.get("value", ""))[:4000], now, lid))
    elif act == "bid_limit":
        db.ex("UPDATE user_state SET bid_limit=?, updated_at=? WHERE listing_id=?", (_num(body.get("value")), now, lid))
    elif act == "purchased":
        db.ex("UPDATE user_state SET purchased=1, purchase_price=?, purchase_costs=?, purchased_at=?, updated_at=? WHERE listing_id=?",
              (_num(body.get("price")), _num(body.get("costs")) or 0, now, now, lid))
        bidding.audit("purchased", lid, f"price={body.get('price')} costs={body.get('costs')}")
    elif act == "resold":
        db.ex("UPDATE user_state SET resold=1, resale_revenue=?, resale_costs=?, resold_at=?, updated_at=? WHERE listing_id=?",
              (_num(body.get("revenue")), _num(body.get("costs")) or 0, now, now, lid))
    else:
        raise HTTPException(400, "unknown action")
    db.ex("INSERT INTO events(listing_id,action,ts,detail) VALUES(?,?,?,?)", (lid, act, now, db.jdump(body)))
    return {"ok": True}


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@app.post("/api/item/{lid}/comp", dependencies=[Depends(require)])
async def add_comp(lid: int, request: Request) -> dict[str, Any]:
    b = await request.json()
    price = _num(b.get("price"))
    if price is None or price <= 0:
        raise HTTPException(400, "price required")
    ev = "asking" if b.get("evidence_type") == "asking" else "sold"
    db.ex("INSERT INTO manual_comps(listing_id,price,sold_date,source,url,note,evidence_type,created_at) VALUES(?,?,?,?,?,?,?,?)",
          (lid, price, b.get("sold_date") or None, b.get("source") or "eBay sold (entered by you)", b.get("url") or None,
           b.get("note") or None, ev, iso(utcnow())))
    _revalue(lid, allow_paid=False)
    return {"ok": True}


@app.delete("/api/item/{lid}/comp/{cid}", dependencies=[Depends(require)])
def del_comp(lid: int, cid: int) -> dict[str, Any]:
    db.ex("DELETE FROM manual_comps WHERE id=? AND listing_id=?", (cid, lid))
    _revalue(lid, allow_paid=False)
    return {"ok": True}


def _revalue(lid: int, allow_paid: bool) -> None:
    listing = db.q1("SELECT * FROM listings WHERE id=?", (lid,))
    analysis = db.q1("SELECT * FROM analyses WHERE listing_id=?", (lid,))
    if listing["is_sample"] and not db.q1("SELECT 1 FROM manual_comps WHERE listing_id=?", (lid,)):
        return
    import re as _re
    v = valuation.value_listing(listing, analysis, allow_paid=allow_paid and not listing["is_sample"],
                                is_vinyl=bool(_re.search(r"vinyl|\blp\b|record", listing["title"], _re.I)))
    valuation.save_valuation(lid, v)
    db.ex("UPDATE economics SET computed_at=NULL WHERE listing_id=?", (lid,))
    pipeline._process_one(db.q1("SELECT * FROM listings WHERE id=?", (lid,)), {"stage1": 0, "vision": 0, "valued": 0, "scored": 0, "alerts": 0})


@app.post("/api/item/{lid}/revalue", dependencies=[Depends(require)])
def revalue(lid: int) -> dict[str, Any]:
    _revalue(lid, allow_paid=True)
    return {"ok": True, "soldcomps": valuation.soldcomps_usage()}


@app.post("/api/item/{lid}/reanalyze", dependencies=[Depends(require)])
async def reanalyze(lid: int, request: Request) -> dict[str, Any]:
    b = await request.json() if (await request.body()) else {}
    listing = db.q1("SELECT * FROM listings WHERE id=?", (lid,))
    if not listing or listing["is_sample"]:
        raise HTTPException(400, "not available for sample items")
    path, sha = sgw.cached_image(listing["image_url"])
    if not path:
        vision.save_analysis(lid, {"ok": False}, None)
        return {"ok": False, "error": "image not accessible: marked not visually verified"}
    res = vision.analyze_image(listing, path, escalate=bool(b.get("escalate")))
    vision.save_analysis(lid, res, sha if res.get("ok") else None)
    _revalue(lid, allow_paid=False)
    return {"ok": res.get("ok", False), "error": res.get("error")}


# ------------------------------------------------------------------ bidding
@app.get("/api/bids", dependencies=[Depends(require)])
def bids() -> dict[str, Any]:
    rows = db.q("""SELECT b.*, l.title, l.end_time, l.current_price, l.image_url, l.is_sample FROM bids b
                   JOIN listings l ON l.id=b.listing_id ORDER BY CASE WHEN b.status IN ('approved','simulated','placed_manually')
                   THEN 0 ELSE 1 END, l.end_time ASC LIMIT 200""")
    for r in rows:
        end = parse_iso(r["end_time"])
        r["hours_left"] = hours_until(end)
        r["end_pacific"] = to_pacific(end).strftime("%a %-I:%M %p") if end else None
        r["item_url"] = sgw.item_url(r["listing_id"])
    s = settings.all_settings()
    return {"bids": rows, "committed": bidding.committed_total(), "spent_today": bidding.spent_today(),
            "limits": {k: s[k] for k in ("daily_spending_limit", "max_concurrent_committed", "per_item_max_total_default",
                                         "default_bid_mode", "bid_window_minutes", "emergency_stop", "min_profit")},
            "auto_submission": "disabled: ShopGoodwill offers no authorized automated bidding. Auto mode = simulation.",
            "audit": db.q("SELECT * FROM audit_log WHERE action LIKE 'bid%' OR action IN ('emergency_stop','auto_bid_simulated','purchased') "
                          "ORDER BY id DESC LIMIT 60")}


@app.post("/api/bids", dependencies=[Depends(require)])
async def create_bid(request: Request) -> dict[str, Any]:
    b = await request.json()
    try:
        return bidding.plan(int(b["listing_id"]), float(b["max_bid"]), b.get("mode"), _num(b.get("max_total")),
                            b.get("window_minutes"), str(b.get("note") or ""))
    except bidding.BidRejected as e:
        raise HTTPException(400, str(e)) from e
    except (KeyError, ValueError) as e:
        raise HTTPException(400, "listing_id and max_bid required") from e


@app.post("/api/bids/{bid_id}/{op}", dependencies=[Depends(require)])
def bid_op(bid_id: int, op: str) -> dict[str, Any]:
    try:
        if op == "cancel":
            bidding.cancel(bid_id)
        elif op == "placed":
            bidding.mark_placed(bid_id)
        else:
            raise HTTPException(400)
    except bidding.BidRejected as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.post("/api/emergency-stop", dependencies=[Depends(require)])
async def emergency(request: Request) -> dict[str, Any]:
    b = await request.json()
    bidding.set_emergency_stop(bool(b.get("on")))
    return {"ok": True, "emergency_stop": settings.get("emergency_stop")}


# ------------------------------------------------------------------ digest + stats
@app.get("/api/digest", dependencies=[Depends(require)])
def get_digest(day: str = "") -> dict[str, Any]:
    if day:
        r = db.q1("SELECT payload FROM digests WHERE day=?", (day,))
        if not r:
            raise HTTPException(404)
        d = db.jload(r["payload"], {})
    else:
        d = digest.build()
    for key, items in d.items():
        if isinstance(items, list):
            for c in items:
                end = parse_iso(c.get("end_time"))
                c["end_pacific"] = to_pacific(end).strftime("%a %-I:%M %p") if end else None
    d["days"] = [r["day"] for r in db.q("SELECT day FROM digests ORDER BY day DESC LIMIT 60")]
    return d


@app.get("/api/stats", dependencies=[Depends(require)])
def stats() -> dict[str, Any]:
    return {"performance": digest.performance(), "closing": collector.closing_time_report()}


# ------------------------------------------------------------------ settings + profiles
PUBLIC_SETTING_KEYS = [k for k in settings.DEFAULTS]


@app.get("/api/settings", dependencies=[Depends(require)])
def get_settings() -> dict[str, Any]:
    s = settings.all_settings()
    return {"settings": {k: s[k] for k in PUBLIC_SETTING_KEYS},
            "secrets_present": {k: bool(settings.secret(k)) for k in
                                ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "SOLDCOMPS_API_KEY", "DISCOGS_TOKEN", "EBAY_MI_OAUTH_TOKEN", "SMTP_USER", "SMTP_PASSWORD",
                                 "EXTERNAL_AI_API_KEY", "APP_PASSWORD")},
            "groups": profiles.groups()}


@app.put("/api/settings", dependencies=[Depends(require)])
async def put_settings(request: Request) -> dict[str, Any]:
    body = await request.json()
    errors = {}
    for k, v in body.items():
        if k not in settings.DEFAULTS:
            errors[k] = "unknown"
            continue
        if k == "auto_bid_submission_allowed" and v:
            errors[k] = "stays off: no authorized automated bidding exists on ShopGoodwill"
            continue
        try:
            settings.put(k, v)
        except (ValueError, TypeError) as e:
            errors[k] = str(e)
    if "live_collection_enabled" in body:
        bidding.audit("live_collection", None, f"set to {body['live_collection_enabled']}")
    return {"ok": not errors, "errors": errors, "settings": settings.all_settings()}


@app.post("/api/settings/seller-url", dependencies=[Depends(require)])
async def seller_url(request: Request) -> dict[str, Any]:
    b = await request.json()
    ids = sgw.parse_seller_ids_from_url(str(b.get("url", "")))
    if not ids:
        raise HTTPException(400, "No seller ID found in that link. Use ShopGoodwill advanced search, pick the San Diego "
                                 "seller and Pickup only, run the search, then copy the address bar. You can also type the seller number.")
    settings.put("san_diego_seller_ids", ids)
    db.ex("UPDATE listings SET is_local=1 WHERE pickup_only=1 AND seller_id IN (%s)" % ",".join("?" * len(ids)), ids)
    return {"ok": True, "san_diego_seller_ids": ids}


# ------------------------------------------------------------------ store-wide search + saved searches
def _search_id(text: str) -> str:
    import re as _re
    return "saved-" + (_re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "search")


def _search_rows() -> list[dict[str, Any]]:
    out = []
    for s in profiles.saved_searches():
        n = db.q1("""SELECT COUNT(DISTINCT m.listing_id) c FROM matches m JOIN listings l ON l.id=m.listing_id
                     WHERE m.profile_id=? AND l.status='open' AND l.end_time > ?""", (s["id"], iso(utcnow())))
        out.append({**s, "open_items": (n or {}).get("c", 0)})
    return out


@app.get("/api/searches", dependencies=[Depends(require)])
def list_searches() -> dict[str, Any]:
    return {"searches": _search_rows(), "cadences": list(profiles.CADENCES), "live": bool(settings.get("live_collection_enabled"))}


@app.post("/api/searches", dependencies=[Depends(require)])
async def run_search(request: Request) -> dict[str, Any]:
    """Search the whole ShopGoodwill store for some words. The search is queued as one request (same spacing and
    budgets as every other search) and kept in the list, so it can be set to repeat."""
    b = await request.json()
    text = " ".join(str(b.get("text", "")).split())[:80]
    if len(text) < 2:
        raise HTTPException(400, "Type what to search for")
    cadence = b.get("cadence") or None
    if cadence and cadence not in profiles.CADENCES:
        raise HTTPException(400, "bad schedule")
    sid = _search_id(text)
    rows = profiles.saved_searches()
    cur = next((s for s in rows if s["id"] == sid), None)
    if cur:
        if cadence:
            cur["cadence"] = cadence
        cur["last_run"] = iso(utcnow())
    else:
        cur = {"id": sid, "text": text, "cadence": cadence or "none", "created": iso(utcnow()), "last_run": iso(utcnow())}
        rows.append(cur)
    settings.put("x_saved_searches", rows)
    queued = collector.enqueue("search", {"searchText": text}, priority=-1, profile_id=sid)
    return {"ok": True, "search": cur, "queued": queued, "live": bool(settings.get("live_collection_enabled")),
            "spacing_seconds": int(settings.get("request_spacing_seconds"))}


@app.put("/api/searches/{sid}", dependencies=[Depends(require)])
async def update_search(sid: str, request: Request) -> dict[str, Any]:
    b = await request.json()
    rows = profiles.saved_searches()
    cur = next((s for s in rows if s["id"] == sid), None)
    if not cur:
        raise HTTPException(404, "no such search")
    if b.get("cadence") not in profiles.CADENCES:
        raise HTTPException(400, "bad schedule")
    cur["cadence"] = b["cadence"]
    settings.put("x_saved_searches", rows)
    return {"ok": True, "search": cur}


@app.delete("/api/searches/{sid}", dependencies=[Depends(require)])
def delete_search(sid: str) -> dict[str, Any]:
    rows = [s for s in profiles.saved_searches() if s["id"] != sid]
    settings.put("x_saved_searches", rows)
    return {"ok": True}


@app.get("/api/profiles", dependencies=[Depends(require)])
def get_profiles() -> dict[str, Any]:
    ps = [p for p in profiles.profiles() if p.get("kind") != "saved"]
    total = sum(len(p.get("searches", [])) for p in ps)
    return {"profiles": ps, "requests_per_full_pass": total,
            "is_default": not isinstance(settings.get("x_profiles"), list)}


@app.put("/api/profiles", dependencies=[Depends(require)])
async def put_profiles(request: Request) -> dict[str, Any]:
    b = await request.json()
    ps = b.get("profiles")
    if b.get("reset"):
        db.ex("DELETE FROM settings WHERE key='x_profiles'")
        return {"ok": True, "reset": True}
    if not isinstance(ps, list) or not all(isinstance(p, dict) and p.get("id") and p.get("feed") for p in ps):
        raise HTTPException(400, "profiles must be a list of objects with id and feed")
    import re as _re
    for p in ps:
        for pat in (p.get("match") or []) + (p.get("exclude") or []):
            try:
                _re.compile(pat)
            except _re.error as e:
                raise HTTPException(400, f"bad pattern in {p['id']}: {pat} ({e})") from e
    ps = [p for p in ps if p.get("kind") != "saved"]
    settings.put("x_profiles", ps)
    profiles._rx.cache_clear()
    # reclassify open listings with the new rules
    for r in db.q("SELECT id, title, is_local FROM listings WHERE status='open'"):
        db.ex("DELETE FROM matches WHERE listing_id=?", (r["id"],))
        pipeline._classify(r["id"], r["title"], bool(r["is_local"]), None)
    db.ex("UPDATE economics SET computed_at=NULL")
    return {"ok": True}


# ------------------------------------------------------------------ system
@app.get("/api/system", dependencies=[Depends(require)])
def system() -> dict[str, Any]:
    hb = db.q1("SELECT value FROM settings WHERE key='x_state_worker_heartbeat'")
    return {
        "version": __version__,
        "breaker": sgw.breaker_status(), "budget": sgw.budget_status(), "can_request": sgw.can_request(),
        "queue": collector.queue_status(), "worker_heartbeat": db.jload(hb["value"]) if hb else None,
        "ollama": vision.ollama_status() if settings.get("vision_enabled") else {"disabled": True},
        "soldcomps": valuation.soldcomps_usage(),
        "runs": db.q("SELECT * FROM runs ORDER BY id DESC LIMIT 20"),
        "requests": db.q("SELECT ts, status, ms, path, note FROM request_log ORDER BY id DESC LIMIT 25"),
        "audit": db.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 40"),
        "notifications": db.q("SELECT * FROM notifications ORDER BY id DESC LIMIT 30"),
        "push_devices": db.q1("SELECT COUNT(*) c FROM push_subscriptions WHERE failures<5")["c"],
        "listings": db.q1("SELECT COUNT(*) c, SUM(is_sample) s, SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) o FROM listings"),
        "backups": sorted(os.listdir(os.path.join(db.DATA_DIR, "backups")))[-10:] if os.path.isdir(os.path.join(db.DATA_DIR, "backups")) else [],
        "limitations": LIMITATIONS,
    }


LIMITATIONS = [
    "ShopGoodwill: only the public search endpoint is used. Item-detail pages are behind a firewall for server IPs, so "
    "descriptions, extra photos and exact shipping quotes aren't collected. Shipping is estimated unless search shows it.",
    "ShopGoodwill terms of use could not be retrieved for review. Live collection stays off until you turn it on.",
    "Photos: search returns one small thumbnail per listing. Photo analysis uses that image only.",
    "eBay sold prices come from SoldComps (third party) or comps you paste in. eBay's own sold-price API is limited release.",
    "Discogs only exposes asking prices. They are labeled 'asking' and never treated as sales.",
    "Automatic bidding: no authorized mechanism exists, so auto mode is simulation only.",
    "Auction results: public search can't tell who won. Mark wins yourself with 'Purchased'.",
]


@app.post("/api/system/{op}", dependencies=[Depends(require)])
async def system_op(op: str, request: Request) -> dict[str, Any]:
    body = await request.json() if (await request.body()) else {}
    if op == "scan-now":
        return {"ok": True, "enqueued": collector.enqueue_scan(body.get("slot", "every_scan"))}
    if op == "resume":
        sgw.reset_breaker()
        bidding.audit("breaker_reset", None, "collection resumed by user")
        return {"ok": True}
    if op == "sample":
        on = bool(body.get("on"))
        settings.put("sample_mode", on)
        if on:
            sample.load()
        else:
            sample.clear()
        return {"ok": True, "sample_mode": on}
    if op == "process":
        return {"ok": True, "stats": pipeline.process_pending(limit=200)}
    if op == "backup":
        return {"ok": True, "file": backup_now()}
    if op == "pull-model":
        import threading
        threading.Thread(target=vision.pull_model, daemon=True).start()
        return {"ok": True, "started": settings.get("ollama_model")}
    if op == "clear-queue":
        db.ex("UPDATE task_queue SET status='skipped' WHERE status='queued'")
        return {"ok": True}
    raise HTTPException(400)


def backup_now() -> str:
    d = os.path.join(db.DATA_DIR, "backups")
    os.makedirs(d, exist_ok=True)
    name = f"radar-{utcnow().strftime('%Y%m%d-%H%M%S')}.db"
    dst = sqlite3.connect(os.path.join(d, name))
    db.get().backup(dst)
    dst.close()
    files = sorted(f for f in os.listdir(d) if f.startswith("radar-"))
    for f in files[:-14]:
        os.remove(os.path.join(d, f))
    return name


@app.get("/api/backup", dependencies=[Depends(require)])
def download_backup() -> FileResponse:
    name = backup_now()
    return FileResponse(os.path.join(db.DATA_DIR, "backups", name), filename=name)


# ------------------------------------------------------------------ push
@app.get("/api/push/key")
def push_key() -> dict[str, str]:
    return {"publicKey": notify.vapid_keys()["public_key"]}


@app.post("/api/push/subscribe", dependencies=[Depends(require)])
async def push_subscribe(request: Request) -> dict[str, Any]:
    sub = await request.json()
    if not sub.get("endpoint"):
        raise HTTPException(400)
    notify.subscribe(sub, request.headers.get("user-agent", ""))
    return {"ok": True}


@app.post("/api/push/test", dependencies=[Depends(require)])
def push_test() -> dict[str, Any]:
    ok = notify.send("test", "Goodwill Radar test", "Push notifications are working.", url="/",
                     fingerprint=f"test:{iso(utcnow())}", urgent=True)
    last = db.q1("SELECT channels FROM notifications ORDER BY id DESC LIMIT 1")
    return {"ok": ok, "channels": last["channels"] if last else None}


# ------------------------------------------------------------------ static / PWA
@app.get("/api/sample-image/{lid}")
def sample_image(lid: int) -> Response:
    return Response(sample.svg_for(lid), media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


@app.get("/sw.js")
def sw() -> FileResponse:
    return FileResponse(os.path.join(STATIC, "sw.js"), media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    return FileResponse(os.path.join(STATIC, "manifest.webmanifest"), media_type="application/manifest+json")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.exception_handler(404)
async def nf(request: Request, exc: Exception) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": getattr(exc, "detail", "not found")}, status_code=404)
    return RedirectResponse("/")
