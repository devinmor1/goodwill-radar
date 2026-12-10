"""Collection queue. Scans enqueue search tasks; one worker drains them at the configured pace."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Any

from . import db, pipeline, profiles, settings, sgw
from .timeutil import iso, parse_iso, to_pacific, utcnow


def enqueue(kind: str, payload: dict[str, Any], priority: int, profile_id: str | None = None) -> bool:
    key = f"{kind}:{profile_id}:{db.jdump(payload)}"
    if db.q1("SELECT 1 FROM task_queue WHERE status='queued' AND dedupe_key=?", (key,)):
        return False
    db.ex("INSERT INTO task_queue(kind,profile_id,payload,priority,status,enqueued_at,dedupe_key) VALUES(?,?,?,?,?,?,?)",
          (kind, profile_id, db.jdump(payload), priority, "queued", iso(utcnow()), key))
    return True


def enqueue_scan(slot: str = "every_scan") -> dict[str, int]:
    """slot: every_scan | twice_daily | daily (larger slots include the smaller cadences)."""
    n_local = n_search = 0
    sellers = settings.get("san_diego_seller_ids") or []
    if sellers:
        if enqueue("local", {"page": 1}, priority=0, profile_id="sd-local-all"):
            n_local += 1
    if settings.get("broad_sweep_enabled"):
        for page in range(1, int(settings.get("broad_sweep_pages")) + 1):
            if enqueue("sweep", {"page": page}, priority=2, profile_id="broad-ending"):
                n_search += 1
    for p in profiles.search_plan(slot):
        if enqueue("search", {"searchText": p["search"]}, priority=p["priority"], profile_id=p["profile_id"]):
            n_search += 1
    return {"local": n_local, "search": n_search}


def enqueue_saved_refresh() -> int:
    """Refresh saved / bid-planned auctions that close within 3 hours (one search by title each)."""
    rows = db.q("""SELECT l.id, l.title FROM listings l
                   LEFT JOIN user_state u ON u.listing_id=l.id
                   LEFT JOIN bids b ON b.listing_id=l.id AND b.status IN ('planned','approved','simulated')
                   WHERE l.status='open' AND l.is_sample=0 AND (u.saved=1 OR u.favorite=1 OR b.id IS NOT NULL)
                   AND l.end_time BETWEEN ? AND ?""",
                (iso(utcnow()), iso(utcnow().replace(microsecond=0) + timedelta(hours=3))))
    n = 0
    for r in rows:
        words = " ".join(r["title"].replace('"', " ").split()[:7])
        if enqueue("refresh", {"searchText": words, "item_id": r["id"]}, priority=0):
            n += 1
    return n


def next_task() -> dict[str, Any] | None:
    return db.q1("SELECT * FROM task_queue WHERE status='queued' ORDER BY priority ASC, id ASC LIMIT 1")


def run_one() -> dict[str, Any] | None:
    """Execute one queued task. Raises sgw.CollectionBlocked when we must stop."""
    task = next_task()
    if not task:
        return None
    payload = db.jload(task["payload"], {})
    run = {"task": task["id"], "kind": task["kind"], "new": 0, "updated": 0}
    try:
        if task["kind"] == "local":
            sellers = ",".join(str(s) for s in settings.get("san_diego_seller_ids") or [])
            page = int(payload.get("page", 1))
            data = sgw.search({"selectedSellerIds": sellers, "searchPickupOnly": "true", "page": page,
                               "pageSize": settings.get("page_size"), "sortColumn": "1"})
            items, total = sgw.parse_items(data)
            new, upd = pipeline.ingest(items, is_local=True, pickup_only=True, profile_id="sd-local-all")
            run.update(new=new, updated=upd, total=total)
            if page * int(settings.get("page_size")) < total and page < int(settings.get("local_max_pages")):
                enqueue("local", {"page": page + 1}, priority=0, profile_id="sd-local-all")
        elif task["kind"] == "sweep":
            data = sgw.search({"searchText": "", "page": int(payload.get("page", 1)),
                               "pageSize": settings.get("page_size"), "sortColumn": "1"})
            items, total = sgw.parse_items(data)
            new, upd = pipeline.ingest(items, is_local=False, pickup_only=False, profile_id="broad-ending")
            run.update(new=new, updated=upd, total=total)
        elif task["kind"] in ("search", "refresh"):
            data = sgw.search({"searchText": payload["searchText"], "page": 1,
                               "pageSize": settings.get("page_size"), "sortColumn": "1"})
            items, total = sgw.parse_items(data)
            if task["kind"] == "refresh":
                items = [i for i in items if i["id"] == payload.get("item_id")]
            new, upd = pipeline.ingest(items, is_local=False, pickup_only=False, profile_id=task["profile_id"])
            run.update(new=new, updated=upd, total=total)
        db.ex("UPDATE task_queue SET status='done', done_at=? WHERE id=?", (iso(utcnow()), task["id"]))
    except sgw.CollectionBlocked:
        raise
    except Exception as e:  # noqa: BLE001
        db.ex("UPDATE task_queue SET status='failed', done_at=? WHERE id=?", (iso(utcnow()), task["id"]))
        run["error"] = f"{e.__class__.__name__}: {e}"[:200]
    return run


def queue_status() -> dict[str, Any]:
    q = db.q("SELECT kind, COUNT(*) c FROM task_queue WHERE status='queued' GROUP BY kind")
    return {r["kind"]: r["c"] for r in q}


def prune() -> None:
    db.ex("DELETE FROM task_queue WHERE status!='queued' AND done_at < ?",
          (iso(utcnow() - timedelta(days=3)),))
    db.ex("DELETE FROM request_log WHERE ts < ?", (iso(utcnow() - timedelta(days=30)),))
    # drop stale queue items older than 12h (a later scan will re-add them)
    db.ex("UPDATE task_queue SET status='skipped' WHERE status='queued' AND enqueued_at < ?",
          (iso(utcnow() - timedelta(hours=12)),))


# ---------------------------------------------------------------- closing-time analysis (Phase 10)
def closing_time_report(days: int = 14) -> dict[str, Any]:
    since = iso(utcnow() - timedelta(days=days))
    rows = db.q("""SELECT l.end_time, l.seller_id, l.category_name, l.is_local,
                          EXISTS(SELECT 1 FROM matches m WHERE m.listing_id=l.id) AS relevant
                   FROM listings l WHERE l.is_sample=0 AND l.first_seen >= ?""", (since,))
    by_hour, by_dow, by_seller, by_cat = Counter(), Counter(), Counter(), Counter()
    local_hour, rel_hour = Counter(), Counter()
    for r in rows:
        dt = parse_iso(r["end_time"])
        if not dt:
            continue
        p = to_pacific(dt)
        by_hour[p.hour] += 1
        by_dow[p.strftime("%a")] += 1
        by_seller[r["seller_id"]] += 1
        by_cat[r["category_name"]] += 1
        if r["is_local"]:
            local_hour[p.hour] += 1
        if r["relevant"]:
            rel_hour[p.hour] += 1
    total_rel = sum(rel_hour.values())
    recommendation = None
    if total_rel >= 150:
        # pick scan times ~1-3h before the densest closing windows; never more than 4
        dense = [h for h, _ in sorted(rel_hour.items(), key=lambda kv: -kv[1])]
        picks = []
        for h in dense:
            start = (h - 2) % 24
            if all(abs(start - x) >= 3 for x in picks):
                picks.append(start)
            covered = sum(rel_hour[(x + k) % 24] for x in picks for k in range(0, 3))
            if covered / total_rel >= 0.8 or len(picks) == 4:
                break
        recommendation = {"scan_times_pacific": [f"{h:02d}:00" for h in sorted(picks)],
                          "coverage": round(min(1.0, sum(rel_hour[(x + k) % 24] for x in picks for k in range(3)) / total_rel), 2)}
    return {
        "days": days, "listings": len(rows), "relevant": total_rel,
        "by_hour_pacific": {h: by_hour.get(h, 0) for h in range(24)},
        "relevant_by_hour": {h: rel_hour.get(h, 0) for h in range(24)},
        "local_by_hour": {h: local_hour.get(h, 0) for h in range(24)},
        "by_day": dict(by_dow), "top_sellers": by_seller.most_common(10), "top_categories": by_cat.most_common(10),
        "recommendation": recommendation,
        "note": "Need ~7 days of live collection (150+ relevant listings) before recommending a schedule." if not recommendation else None,
    }
