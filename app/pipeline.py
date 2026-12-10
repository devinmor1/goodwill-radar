"""Turn raw search results into ranked, valued, explained opportunities.

ingest -> classify (feeds) -> stage 1 text score -> stage 2 photo analysis (promising only)
       -> valuation (budgeted) -> deterministic economics -> alerts
"""
from __future__ import annotations

import re
from typing import Any

from . import db, economics, notify, profiles, settings, sgw, valuation, vision
from .timeutil import hours_until, iso, parse_iso, utcnow

VALUE_WORDS = re.compile(
    r"snap[\s\-]?on|festool|matco|milwaukee|fluke|flir|tektronix|mcintosh|marantz|sansui|technics|pioneer|rane|"
    r"akai|mpc|sp-?404|moog|roland|fender|gibson|martin|taylor|herman miller|steelcase|aeron|rtx|jetson|synology|"
    r"unifi|bambu|prusa|sony a7|leica|hasselblad|nintendo|gamecube|game boy|sega|bose|klipsch|jbl|shure|neumann|"
    r"universal audio|focusrite|test press|promo|white label|first press", re.I)
BULK_WORDS = re.compile(r"\blot\b|\bbulk\b|collection|estate|assorted|\bbox of\b|crate|pallet|mixed|bundle", re.I)


# ---------------------------------------------------------------- ingest
def ingest(items: list[dict[str, Any]], *, is_local: bool, pickup_only: bool, profile_id: str | None,
           sample: bool = False) -> tuple[int, int]:
    new = updated = 0
    now = iso(utcnow())
    local_ids = set(int(x) for x in settings.get("san_diego_seller_ids") or [])
    for it in items:
        local = is_local or (it.get("seller_id") in local_ids and pickup_only)
        row = db.q1("SELECT id, current_price, num_bids, end_time FROM listings WHERE id=?", (it["id"],))
        if row is None:
            db.ex("""INSERT INTO listings(id,title,category_id,category_name,cat_full,seller_id,current_price,minimum_bid,
                     num_bids,buy_now_price,shipping_price,start_time,end_time,image_url,pickup_only,is_local,status,
                     first_seen,last_seen,price_at_first_seen,is_sample,raw_json)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?)""",
                  (it["id"], it["title"], it.get("category_id"), it.get("category_name"), it.get("cat_full"),
                   it.get("seller_id"), it["current_price"], it["minimum_bid"], it["num_bids"], it["buy_now_price"],
                   it.get("shipping_price"), it.get("start_time"), it.get("end_time"), it.get("image_url"),
                   1 if pickup_only else 0, 1 if local else 0, now, now, it["current_price"], 1 if sample else 0,
                   sgw.dumps_raw(it)))
            new += 1
            db.ex("INSERT INTO events(listing_id,action,ts) VALUES(?,?,?)", (it["id"], "discovered", now))
        else:
            changed = abs((row["current_price"] or 0) - it["current_price"]) > 0.009 or row["num_bids"] != it["num_bids"]
            db.ex("""UPDATE listings SET current_price=?, minimum_bid=?, num_bids=?, end_time=?, last_seen=?, image_url=?,
                     pickup_only=MAX(pickup_only,?), is_local=MAX(is_local,?),
                     last_price_change=CASE WHEN ? THEN ? ELSE last_price_change END WHERE id=?""",
                  (it["current_price"], it["minimum_bid"], it["num_bids"], it.get("end_time"), now, it.get("image_url"),
                   1 if pickup_only else 0, 1 if local else 0, 1 if changed else 0, now, it["id"]))
            if changed:
                updated += 1
        _classify(it["id"], it["title"], local, profile_id)
    return new, updated


def _classify(listing_id: int, title: str, is_local: bool, found_by: str | None) -> None:
    now = iso(utcnow())
    for m in profiles.classify(title, is_local, found_by):
        db.ex("""INSERT INTO matches(listing_id,profile_id,feed,priority,tags,matched,created_at) VALUES(?,?,?,?,?,?,?)
                 ON CONFLICT(listing_id,profile_id,feed) DO UPDATE SET priority=excluded.priority,
                 tags=excluded.tags, matched=excluded.matched""",
              (listing_id, m["profile_id"], m["feed"], m["priority"],
               db.jdump([m["group"]] + (["alert"] if m.get("alert_always") else [])), m["matched"], now))


# ---------------------------------------------------------------- stage 1
def stage1(listing: dict[str, Any], matches: list[dict[str, Any]]) -> tuple[float, list[str]]:
    """Cheap text score in [0,1]. Decides who gets photo analysis and paid comps."""
    title = listing["title"]
    score, why = 0.0, []
    if matches:
        best = min(m["priority"] for m in matches)
        score += {1: 0.5, 2: 0.4, 3: 0.35, 4: 0.3, 5: 0.25, 6: 0.2}.get(best, 0.15)
        names = []
        for m in sorted(matches, key=lambda m: m["priority"]):
            prof = profiles.by_id(m["profile_id"])
            nm = ((prof or {}).get("short") or (prof or {}).get("name") or m["profile_id"]).split(" (")[0]
            if nm not in names and m["profile_id"] != "sd-local-all":
                names.append(nm)
        if names:
            why.append(", ".join(names[:2]))
    if listing.get("is_local"):
        score += 0.15
        why.append("San Diego pickup")
    if BULK_WORDS.search(title):
        score += 0.15
        why.append("bulk lot / collection")
    if VALUE_WORDS.search(title):
        score += 0.15
        why.append("valuable brand/keyword")
    if len(title) < 25 or re.search(r"\bmisc|\bstuff|\bunknown|\bassorted\b", title, re.I):
        score += 0.05
        why.append("vague title (could hide value)")
    if any("alert" in (db.jload(m.get("tags"), []) or []) for m in matches):
        score += 0.3
        why.append("on your always-alert list")
    h = hours_until(parse_iso(listing.get("end_time")))
    if h is not None and 0 < h <= 3:
        score += 0.05
    if (listing.get("num_bids") or 0) >= 15:
        score -= 0.05
        why.append("heavy bidding already")
    return round(max(0.0, min(1.0, score)), 3), why


# ---------------------------------------------------------------- full pass
def process_pending(limit: int = 60) -> dict[str, int]:
    """Analyze, value and score open listings that are new or changed. Safe to call often."""
    stats = {"stage1": 0, "vision": 0, "valued": 0, "scored": 0, "alerts": 0}
    rows = db.q("""SELECT l.* FROM listings l LEFT JOIN economics e ON e.listing_id=l.id
                   WHERE l.status='open' AND l.end_time > ? AND (e.computed_at IS NULL OR e.computed_at < l.last_seen)
                   ORDER BY l.is_local DESC, l.end_time ASC LIMIT ?""", (iso(utcnow()), limit))
    for listing in rows:
        try:
            _process_one(listing, stats)
        except Exception as e:  # noqa: BLE001
            db.ex("INSERT INTO audit_log(ts,actor,action,listing_id,detail) VALUES(?,?,?,?,?)",
                  (iso(utcnow()), "pipeline", "error", listing["id"], f"{e.__class__.__name__}: {e}"[:300]))
    return stats


def _process_one(listing: dict[str, Any], stats: dict[str, int]) -> None:
    lid = listing["id"]
    matches = db.q("SELECT * FROM matches WHERE listing_id=?", (lid,))
    if not matches and not listing.get("is_local"):
        db.ex("INSERT OR REPLACE INTO economics(listing_id, computed_at) VALUES(?,?)", (lid, iso(utcnow())))
        return
    analysis = db.q1("SELECT * FROM analyses WHERE listing_id=?", (lid,))
    s1, why = stage1(listing, matches)
    db.ex("""INSERT INTO analyses(listing_id, stage1_score, stage1_reasons, visual_status, updated_at) VALUES(?,?,?,?,?)
             ON CONFLICT(listing_id) DO UPDATE SET stage1_score=excluded.stage1_score, stage1_reasons=excluded.stage1_reasons""",
          (lid, s1, db.jdump(why), "pending", iso(utcnow())))
    stats["stage1"] += 1
    hours = hours_until(parse_iso(listing.get("end_time")))
    feeds = {m["feed"] for m in matches} | ({"resale"} if listing.get("is_local") else set())
    in_horizon = hours is not None and hours <= settings.get("resale_analysis_horizon_hours")
    personal = "personal" in feeds
    worth_deep = s1 >= settings.get("stage2_min_score") and (in_horizon or personal or listing.get("is_local") or s1 >= 0.8)

    # ---- stage 2: photo (only once per image)
    analysis = db.q1("SELECT * FROM analyses WHERE listing_id=?", (lid,))
    if worth_deep and settings.get("vision_enabled") and listing.get("image_url") and not listing.get("is_sample"):
        path, sha = sgw.cached_image(listing["image_url"])
        if path and (analysis or {}).get("image_hash") != sha:
            res = vision.analyze_image(listing, path)
            vision.save_analysis(lid, res, sha if res.get("ok") else None)
            stats["vision"] += 1
        elif not path:
            db.ex("UPDATE analyses SET visual_status='not_visually_verified' WHERE listing_id=?", (lid,))
    elif not worth_deep and (analysis or {}).get("visual_status") == "pending":
        db.ex("UPDATE analyses SET visual_status='skipped' WHERE listing_id=?", (lid,))
    analysis = db.q1("SELECT * FROM analyses WHERE listing_id=?", (lid,))

    # ---- valuation (comps are budgeted: only promising listings get paid lookups)
    val = db.q1("SELECT * FROM valuations WHERE listing_id=?", (lid,))
    age_h = (utcnow() - parse_iso(val["updated_at"])).total_seconds() / 3600 if val else None
    stale = val is None or age_h >= 24 * int(settings.get("comp_cache_days")) or (
        val.get("evidence_type") in (None, "none") and age_h >= 2)
    if worth_deep and stale and not listing.get("is_sample"):
        is_vinyl = bool(re.search(r"vinyl|\blp\b|record|12\"|45 rpm", listing["title"], re.I)) or any(
            m["profile_id"].startswith("vinyl") for m in matches)
        v = valuation.value_listing(listing, analysis, allow_paid=True, is_vinyl=is_vinyl)
        valuation.save_valuation(lid, v)
        stats["valued"] += 1
        val = db.q1("SELECT * FROM valuations WHERE listing_id=?", (lid,))

    # ---- economics + scores
    econ = economics.compute(listing, val, analysis)
    r_score = economics.resale_score(econ, val, listing, hours) if "resale" in feeds else None
    p_match = [m for m in matches if m["feed"] == "personal"]
    p_score = None
    if p_match:
        best = min(p_match, key=lambda m: m["priority"])
        p_score = economics.personal_score(best["priority"], val, listing, hours,
                                           "alert" in (db.jload(best.get("tags"), []) or []))
    db.ex("""INSERT OR REPLACE INTO economics(listing_id,bid_basis,acquisition_cost,selling_costs,net_profit,roi,max_bid,
             resale_score,personal_score,breakdown,computed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
          (lid, econ.get("bid_basis"), econ.get("acquisition_cost"), econ.get("selling_costs"), econ.get("net_profit"),
           econ.get("roi"), econ.get("max_bid"), r_score, p_score, db.jdump(econ), iso(utcnow())))
    stats["scored"] += 1
    if not listing.get("is_sample"):
        stats["alerts"] += alerts_for(listing, matches, econ, val, hours)


# ---------------------------------------------------------------- alerts
def alerts_for(listing: dict[str, Any], matches: list[dict[str, Any]], econ: dict[str, Any],
               val: dict[str, Any] | None, hours: float | None) -> int:
    s = settings.all_settings()
    sent = 0
    lid = listing["id"]
    state = db.q1("SELECT dismissed FROM user_state WHERE listing_id=?", (lid,)) or {}
    if state.get("dismissed"):
        return 0
    groups = {g for m in matches for g in (db.jload(m.get("tags"), []) or [])}
    pids = {m["profile_id"] for m in matches}
    price = listing.get("current_price") or 0
    t_left = _fmt_hours(hours)
    url = f"/#/item/{lid}"
    img = listing.get("image_url")

    def go(kind: str, title: str, body: str, fp: str, urgent: bool = False) -> None:
        nonlocal sent
        if notify.send(kind, title, body, listing_id=lid, url=url, image=img, fingerprint=fp, urgent=urgent):
            sent += 1

    if "purple-tape" in pids:
        go("purple_tape", "Possible Purple Tape", f"{listing['title']}\nBid ${price:.2f} · {t_left} left",
           f"purple:{lid}", urgent=True)
    if "divine-feminine-uo" in pids:
        go("divine_feminine", "Divine Feminine alternate cover?", f"{listing['title']}\nBid ${price:.2f} · {t_left} left",
           f"dfuo:{lid}", urgent=True)
    if "wu-tang" in groups and s["notify_wu_tang"]:
        go("wu_tang", "New Wu-Tang find", f"{listing['title']}\nBid ${price:.2f} · {t_left} left", f"wu:{lid}")
    if "mac-miller" in groups and s["notify_mac_miller"]:
        go("mac_miller", "New Mac Miller find", f"{listing['title']}\nBid ${price:.2f} · {t_left} left", f"mac:{lid}")

    net = econ.get("net_profit")
    ev = (val or {}).get("evidence_type")
    if net is not None and ev in ("sold", "asking", "ai_estimate"):
        tier = "high" if net >= s["high_profit"] else "normal" if net >= s["notify_min_profit"] else None
        if ev != "sold" and tier != "high":
            tier = None  # estimates only alert when the margin is big enough to survive being wrong
        roi_ok = (econ.get("roi") or 0) >= s["min_roi"]
        if tier and roi_ok:
            label = ("High-profit flip" if tier == "high" else "Flip opportunity") + (
                "" if ev == "sold" else " (est. from asking prices)" if ev == "asking" else " (AI estimate)")
            local = " · San Diego pickup" if listing.get("is_local") else ""
            body = (f"{listing['title']}\nBid ${price:.2f} → resale ~${econ['resale_value']:.0f} · net ~${net:.0f}"
                    f" · max bid ${econ.get('max_bid') or 0:.0f}{local}\n{t_left} left")
            # re-alert only if the tier changes or price moves past the max bid
            go("profit", label, body, f"profit:{lid}:{tier}")
    if listing.get("is_local") and econ.get("bulk") and net is not None and net >= s["notify_min_profit"]:
        go("local_bulk", "San Diego bulk lot worth a look",
           f"{listing['title']}\nBid ${price:.2f} · est. net ~${net:.0f} · {t_left} left", f"localbulk:{lid}")
    if "personal" in {m["feed"] for m in matches} and val and val.get("median") and price:
        disc = (val["median"] - price) / val["median"]
        if disc >= s["personal_discount_target"] and val.get("evidence_type") == "sold":
            go("wishlist_deal", "Wishlist deal", f"{listing['title']}\n${price:.2f} vs ~${val['median']:.0f} typical"
               f" ({disc*100:.0f}% under) · {t_left} left", f"wish:{lid}")
    return sent


def _fmt_hours(h: float | None) -> str:
    if h is None:
        return "?"
    if h < 1:
        return f"{max(1, int(h * 60))}m"
    if h < 48:
        return f"{h:.1f}h"
    return f"{h / 24:.1f}d"


def mark_ended() -> int:
    cur = db.ex("UPDATE listings SET status='ended' WHERE status='open' AND end_time <= ?", (iso(utcnow()),))
    return cur.rowcount
