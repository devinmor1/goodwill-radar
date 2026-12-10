"""Bid manager: manual, assisted (default), and automatic (simulation only).

Verified facts that shape this module (Dec 2026):
- ShopGoodwill runs proxy bidding on every auction: you enter a maximum and the site raises your bid in
  increments only as needed. Stepping your bid up manually in small chunks gets you nothing that proxy
  bidding doesn't already do. Entering the maximum late (final minutes) keeps you from signaling interest early.
- ShopGoodwill offers no public bidding API or any documented authorization for automated bids.
  So real automated submission is hard-disabled. Auto mode runs as a simulation: it records exactly
  what it would have done and when, so you can judge it before anything real is ever built.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import db, economics, notify, settings, sgw
from .timeutil import iso, parse_iso, to_pacific, utcnow

ACTIVE = ("planned", "approved", "simulated", "placed_manually")


class BidRejected(Exception):
    pass


def audit(action: str, listing_id: int | None, detail: str, actor: str = "user") -> None:
    db.ex("INSERT INTO audit_log(ts,actor,action,listing_id,detail) VALUES(?,?,?,?,?)",
          (iso(utcnow()), actor, action, listing_id, detail[:1000]))


def committed_total() -> float:
    rows = db.q("""SELECT b.max_bid, b.max_total, l.* FROM bids b JOIN listings l ON l.id=b.listing_id
                   WHERE b.status IN ('approved','placed_manually','simulated') AND l.status='open'""")
    total = 0.0
    for r in rows:
        total += float(r["max_total"] or economics.compute(r, None, None, bid=r["max_bid"])["acquisition_cost"])
    return round(total, 2)


def spent_today() -> float:
    start = to_pacific(utcnow()).replace(hour=0, minute=0, second=0, microsecond=0)
    r = db.q1("SELECT COALESCE(SUM(purchase_price + COALESCE(purchase_costs,0)),0) s FROM user_state WHERE purchased_at >= ?",
              (iso(start),))
    return float(r["s"] or 0)


def plan(listing_id: int, max_bid: float, mode: str | None = None, max_total: float | None = None,
         window_minutes: int | None = None, note: str = "") -> dict[str, Any]:
    s = settings.all_settings()
    mode = mode or s["default_bid_mode"]
    if mode not in ("manual", "assisted", "auto"):
        raise BidRejected("unknown mode")
    if s["emergency_stop"]:
        raise BidRejected("Emergency stop is on. Turn it off in Bid manager first.")
    listing = db.q1("SELECT * FROM listings WHERE id=?", (listing_id,))
    if not listing:
        raise BidRejected("listing not found")
    if listing["status"] != "open" or (parse_iso(listing["end_time"]) or utcnow()) <= utcnow():
        raise BidRejected("auction has ended")
    if max_bid <= 0:
        raise BidRejected("max bid must be above zero")
    if max_bid < float(listing["minimum_bid"] or 0):
        raise BidRejected(f"max bid is below the current minimum bid (${listing['minimum_bid']:.2f})")
    econ = economics.compute(listing, None, None, bid=max_bid)
    total = round(econ["acquisition_cost"], 2)
    cap_total = max_total if max_total is not None else s["per_item_max_total_default"]
    if total > cap_total:
        raise BidRejected(f"total with tax/shipping/handling would be ${total:.2f}, over the per-item cap ${cap_total:.2f}")
    # resale minimum-profit check (only when we have a valuation)
    val = db.q1("SELECT * FROM valuations WHERE listing_id=?", (listing_id,))
    is_resale = db.q1("SELECT 1 FROM matches WHERE listing_id=? AND feed='resale'", (listing_id,)) and not \
        db.q1("SELECT 1 FROM matches WHERE listing_id=? AND feed='personal'", (listing_id,))
    if is_resale and val and val.get("conservative_value"):
        e2 = economics.compute(listing, val, db.q1("SELECT * FROM analyses WHERE listing_id=?", (listing_id,)), bid=max_bid)
        if e2["net_profit"] is not None and e2["net_profit"] < s["min_profit"] and "override" not in note.lower():
            raise BidRejected(f"at ${max_bid:.0f} the estimated profit is ${e2['net_profit']:.0f}, under your "
                              f"${s['min_profit']:.0f} minimum. Lower the bid or add 'override' to the note.")
    if committed_total() + total > s["max_concurrent_committed"]:
        raise BidRejected(f"would push committed spending past ${s['max_concurrent_committed']:.0f}")
    if spent_today() + total > s["daily_spending_limit"]:
        raise BidRejected(f"would exceed today's ${s['daily_spending_limit']:.0f} spending limit")
    status = "simulated" if mode == "auto" else "approved"
    with db.tx() as conn:
        # duplicate / race protection: one active plan per listing (unique partial index backs this up)
        existing = conn.execute("SELECT id FROM bids WHERE listing_id=? AND status IN ('planned','approved','simulated','placed_manually')",
                                (listing_id,)).fetchone()
        if existing:
            conn.execute("UPDATE bids SET max_bid=?, max_total=?, mode=?, status=?, window_minutes=?, note=?, updated_at=? WHERE id=?",
                         (max_bid, total, mode, status, window_minutes or s["bid_window_minutes"], note, iso(utcnow()), existing["id"]))
            bid_id = existing["id"]
        else:
            cur = conn.execute("INSERT INTO bids(listing_id,mode,max_bid,max_total,status,window_minutes,note,created_at,updated_at)"
                               " VALUES(?,?,?,?,?,?,?,?,?)", (listing_id, mode, max_bid, total, status,
                                                               window_minutes or s["bid_window_minutes"], note,
                                                               iso(utcnow()), iso(utcnow())))
            bid_id = cur.lastrowid
    audit("bid_plan", listing_id, f"mode={mode} max_bid={max_bid:.2f} total={total:.2f} status={status}")
    return {"id": bid_id, "status": status, "max_total": total, "item_url": sgw.item_url(listing_id),
            "advice": advice(listing, max_bid)}


def advice(listing: dict[str, Any], max_bid: float) -> str:
    end = parse_iso(listing["end_time"])
    when = to_pacific(end).strftime("%a %-I:%M %p") if end else "?"
    return (f"ShopGoodwill uses proxy bidding, so enter your full max (${max_bid:.2f}) once. The site only raises your bid "
            f"as needed. Best time: the last few minutes before it closes ({when} Pacific). Bidding earlier just "
            f"shows other bidders you're interested.")


def cancel(bid_id: int) -> None:
    b = db.q1("SELECT * FROM bids WHERE id=?", (bid_id,))
    if not b:
        raise BidRejected("not found")
    db.ex("UPDATE bids SET status='cancelled', updated_at=? WHERE id=?", (iso(utcnow()), bid_id))
    audit("bid_cancel", b["listing_id"], f"bid {bid_id} cancelled")


def mark_placed(bid_id: int) -> None:
    b = db.q1("SELECT * FROM bids WHERE id=?", (bid_id,))
    if not b:
        raise BidRejected("not found")
    db.ex("UPDATE bids SET status='placed_manually', updated_at=? WHERE id=?", (iso(utcnow()), bid_id))
    audit("bid_placed_manually", b["listing_id"], f"you placed max ${b['max_bid']:.2f} on ShopGoodwill")


def set_emergency_stop(on: bool) -> None:
    settings.put("emergency_stop", on)
    if on:
        for b in db.q("SELECT id, listing_id FROM bids WHERE status IN ('approved','simulated','planned')"):
            db.ex("UPDATE bids SET status='cancelled', updated_at=? WHERE id=?", (iso(utcnow()), b["id"]))
    audit("emergency_stop", None, "ON: all pending bid plans cancelled" if on else "OFF")


def tick() -> dict[str, int]:
    """Runs every minute: bid-window reminders for assisted plans; simulated 'would bid now' events for auto."""
    out = {"reminders": 0, "simulated": 0, "closed": 0}
    if settings.get("emergency_stop"):
        return out
    now = utcnow()
    rows = db.q("""SELECT b.*, l.title, l.end_time, l.current_price, l.image_url, l.status AS lstatus
                   FROM bids b JOIN listings l ON l.id=b.listing_id WHERE b.status IN ('approved','simulated','placed_manually')""")
    for b in rows:
        end = parse_iso(b["end_time"])
        if not end:
            continue
        mins = (end - now).total_seconds() / 60
        if mins <= 0:
            # We can't see who won from public search, so: placed -> 'ended' (you confirm win/loss);
            # approved but never placed -> 'missed'; simulated -> 'sim_ended'.
            new_status = {"placed_manually": "ended", "approved": "missed", "simulated": "sim_ended"}[b["status"]]
            if (b["current_price"] or 0) > b["max_bid"]:
                new_status = "lost" if b["status"] == "placed_manually" else new_status
            db.ex("UPDATE bids SET status=?, updated_at=? WHERE id=?", (new_status, iso(now), b["id"]))
            out["closed"] += 1
            continue
        if b["status"] == "approved":
            for mark in settings.get("notify_saved_closing_minutes") or [180, 60, 15]:
                if mins <= mark and (b["window_minutes"] or 180) >= mark:
                    if notify.send("bid_window", f"Bid window: {int(mins)} min left",
                                   f"{b['title']}\nNow ${b['current_price']:.2f} · your max ${b['max_bid']:.2f}\n"
                                   f"Tap to open, then enter your max on ShopGoodwill.",
                                   listing_id=b["listing_id"], url=f"/#/item/{b['listing_id']}", image=b["image_url"],
                                   fingerprint=f"bidwin:{b['id']}:{mark}", urgent=mark <= 15):
                        out["reminders"] += 1
                    break
        elif b["status"] == "simulated" and mins <= 2:
            fp = f"sim:{b['id']}"
            if not db.q1("SELECT 1 FROM audit_log WHERE action='auto_bid_simulated' AND detail LIKE ?", (f"%{fp}%",)):
                would = (b["current_price"] or 0) < b["max_bid"]
                audit("auto_bid_simulated", b["listing_id"],
                      f"{fp}: would {'submit max $%.2f' % b['max_bid'] if would else 'NOT bid (price already past max)'}"
                      f" at {iso(now)} with {mins:.1f} min left. Real submission disabled.", actor="simulator")
                out["simulated"] += 1
    # saved-item closing reminders (no bid plan)
    for r in db.q("""SELECT l.id, l.title, l.end_time, l.current_price, l.image_url FROM user_state u JOIN listings l ON l.id=u.listing_id
                     WHERE u.saved=1 AND u.dismissed=0 AND l.status='open' AND l.end_time BETWEEN ? AND ?""",
                  (iso(now), iso(now + timedelta(hours=3)))):
        mins = (parse_iso(r["end_time"]) - now).total_seconds() / 60
        for mark in (60, 15):
            if mins <= mark:
                notify.send("saved_closing", f"Saved item closes in {int(mins)} min",
                            f"{r['title']}\nNow ${r['current_price']:.2f}", listing_id=r["id"], url=f"/#/item/{r['id']}",
                            image=r["image_url"], fingerprint=f"savedclose:{r['id']}:{mark}", urgent=mark <= 15)
                break
    return out
