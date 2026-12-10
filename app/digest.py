"""Evening digest (built from stored data; no extra marketplace requests) and performance stats."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

from . import db, notify
from .timeutil import iso, pacific_today, to_pacific, utcnow


def _cards(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    rows = db.q(sql, args)
    return [{"id": r["id"], "title": r["title"], "price": r["current_price"], "end_time": r["end_time"],
             "image_url": r["image_url"], "net_profit": r.get("net_profit"), "max_bid": r.get("max_bid"),
             "is_local": r.get("is_local"), "is_sample": r.get("is_sample")} for r in rows]


def build(day: str | None = None) -> dict[str, Any]:
    day = day or pacific_today()
    since = iso(utcnow() - timedelta(hours=24))
    now = iso(utcnow())
    tomorrow = iso(utcnow() + timedelta(hours=36))
    base = """SELECT l.*, e.net_profit, e.max_bid, e.resale_score, e.personal_score FROM listings l
              LEFT JOIN economics e ON e.listing_id=l.id LEFT JOIN user_state u ON u.listing_id=l.id
              WHERE COALESCE(u.dismissed,0)=0 """
    d = {
        "day": day,
        "best_resale": _cards(base + "AND l.first_seen>=? AND e.net_profit IS NOT NULL ORDER BY e.resale_score DESC LIMIT 8", (since,)),
        "best_local": _cards(base + "AND l.is_local=1 AND l.status='open' ORDER BY COALESCE(e.resale_score,0) DESC LIMIT 8"),
        "new_personal": _cards(base + "AND l.first_seen>=? AND EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.feed='personal') "
                                      "ORDER BY e.personal_score DESC LIMIT 10", (since,)),
        "new_wu_tang": _cards(base + "AND l.first_seen>=? AND EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.tags LIKE '%wu-tang%')", (since,)),
        "new_mac_miller": _cards(base + "AND l.first_seen>=? AND EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id AND m.tags LIKE '%mac-miller%')", (since,)),
        "saved": _cards(base + "AND u.saved=1 AND l.status='open' ORDER BY l.end_time ASC LIMIT 12"),
        "closing_soon": _cards(base + "AND l.status='open' AND l.end_time BETWEEN ? AND ? AND (e.resale_score>0 OR e.personal_score>0) "
                                      "ORDER BY l.end_time ASC LIMIT 10", (now, tomorrow)),
        "completed": _cards(base + "AND l.status='ended' AND l.end_time>=? AND (u.saved=1 OR EXISTS(SELECT 1 FROM bids b WHERE b.listing_id=l.id)) LIMIT 10", (since,)),
        "missed": _cards(base + "AND l.status='ended' AND l.end_time>=? AND e.net_profit>=100 AND NOT EXISTS(SELECT 1 FROM bids b WHERE b.listing_id=l.id) "
                                "ORDER BY e.net_profit DESC LIMIT 6", (since,)),
        "tomorrow": _cards(base + "AND l.status='open' AND l.end_time > ? AND (e.resale_score>=50 OR e.personal_score>=40) "
                                  "ORDER BY COALESCE(e.resale_score,0)+COALESCE(e.personal_score,0) DESC LIMIT 8", (tomorrow,)),
        "created_at": iso(utcnow()),
    }
    db.ex("INSERT OR REPLACE INTO digests(day,payload,created_at) VALUES(?,?,?)", (day, db.jdump(d), iso(utcnow())))
    return d


def send_digest() -> dict[str, Any]:
    d = build()
    real = [c for c in d["best_resale"] if not c.get("is_sample")]
    parts = []
    if real:
        top = real[0]
        parts.append(f"Top flip: {top['title'][:60]} (net ~${(top['net_profit'] or 0):.0f})")
    parts.append(f"{len(d['new_personal'])} wishlist matches, {len(d['best_local'])} San Diego pickup, "
                 f"{len(d['closing_soon'])} closing in the next 36h")
    notify.send("digest", "Evening digest", "\n".join(parts), url="/#/digest", fingerprint=f"digest:{d['day']}")
    return d


def performance() -> dict[str, Any]:
    rows = db.q("""SELECT u.*, l.title, l.category_name, l.is_local, e.net_profit AS est_profit
                   FROM user_state u JOIN listings l ON l.id=u.listing_id LEFT JOIN economics e ON e.listing_id=l.id
                   WHERE u.purchased=1""")
    by_cat: dict[str, dict[str, float]] = defaultdict(lambda: {"n": 0, "realized": 0.0, "estimated": 0.0, "days": 0.0, "sold": 0})
    tot = {"purchased": 0, "resold": 0, "spent": 0.0, "revenue": 0.0, "realized_profit": 0.0, "estimated_profit": 0.0}
    local_vs = {"local": [], "shipped": []}
    accuracy = []
    for r in rows:
        cost = float(r["purchase_price"] or 0) + float(r["purchase_costs"] or 0)
        tot["purchased"] += 1
        tot["spent"] += cost
        c = by_cat[r["category_name"] or "Other"]
        c["n"] += 1
        if r["est_profit"] is not None:
            tot["estimated_profit"] += r["est_profit"]
            c["estimated"] += r["est_profit"]
        if r["resold"]:
            rev = float(r["resale_revenue"] or 0) - float(r["resale_costs"] or 0)
            prof = rev - cost
            tot["resold"] += 1
            tot["revenue"] += float(r["resale_revenue"] or 0)
            tot["realized_profit"] += prof
            c["realized"] += prof
            c["sold"] += 1
            if r["purchased_at"] and r["resold_at"]:
                from .timeutil import parse_iso
                c["days"] += (parse_iso(r["resold_at"]) - parse_iso(r["purchased_at"])).days
            local_vs["local" if r["is_local"] else "shipped"].append(prof / cost if cost else 0)
            if r["est_profit"] is not None:
                accuracy.append(prof - r["est_profit"])
    cats = [{"category": k, **v, "avg_days_to_sell": round(v["days"] / v["sold"], 1) if v["sold"] else None}
            for k, v in by_cat.items()]
    cats.sort(key=lambda x: -x["realized"])
    return {
        "totals": {k: round(v, 2) if isinstance(v, float) else v for k, v in tot.items()},
        "realized_roi": round(tot["realized_profit"] / tot["spent"], 3) if tot["spent"] else None,
        "by_category": cats,
        "valuation_error_avg": round(sum(accuracy) / len(accuracy), 2) if accuracy else None,
        "local_vs_shipped_roi": {k: (round(sum(v) / len(v), 3) if v else None, len(v)) for k, v in local_vs.items()},
        "local_note": "Small sample: treat the local vs shipped comparison as a hint, not a conclusion." if
                      0 < len(local_vs["local"]) + len(local_vs["shipped"]) and
                      min(len(local_vs["local"]), len(local_vs["shipped"])) < 10 else None,
        "engagement": engagement(),
    }


def engagement() -> dict[str, Any]:
    """What you save vs dismiss by profile: used to suggest new searches and tune relevance."""
    rows = db.q("""SELECT m.profile_id, SUM(COALESCE(u.saved,0)) saved, SUM(COALESCE(u.dismissed,0)) dismissed,
                          SUM(COALESCE(u.purchased,0)) purchased, COUNT(*) shown
                   FROM matches m LEFT JOIN user_state u ON u.listing_id=m.listing_id
                   JOIN listings l ON l.id=m.listing_id AND l.is_sample=0
                   GROUP BY m.profile_id ORDER BY shown DESC""")
    suggestions = []
    for r in rows:
        if r["shown"] >= 20 and r["dismissed"] / r["shown"] > 0.6:
            suggestions.append(f"You dismiss most '{r['profile_id']}' results. Consider tightening its keywords.")
        if r["saved"] + r["purchased"] >= 5 and r["dismissed"] < r["saved"]:
            suggestions.append(f"'{r['profile_id']}' keeps producing keepers. Consider adding related searches.")
    # words common in saved titles that no profile searches for yet
    saved_titles = [r["title"].lower() for r in db.q(
        "SELECT l.title FROM user_state u JOIN listings l ON l.id=u.listing_id WHERE (u.saved=1 OR u.purchased=1) AND l.is_sample=0")]
    from collections import Counter
    from . import profiles as P
    known = " ".join(s for p in P.profiles() for s in p.get("searches", [])).lower()
    words = Counter(w for t in saved_titles for w in set(t.split()) if len(w) > 3 and w.isalpha() and w not in known)
    for w, n in words.most_common(5):
        if n >= 3:
            suggestions.append(f"'{w}' shows up in {n} items you saved. Want a search for it?")
    return {"by_profile": rows, "suggestions": suggestions}


def to_pacific_str(s: str | None) -> str:
    from .timeutil import parse_iso
    dt = parse_iso(s)
    return to_pacific(dt).strftime("%a %b %-d, %-I:%M %p") if dt else ""
