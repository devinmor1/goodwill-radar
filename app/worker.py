"""Background worker: scheduled scans, the rate-limited collection queue, analysis, alerts, digest, backups.

Runs as its own container (same image as the web app) so collection traffic and failures are isolated from the UI.
"""
from __future__ import annotations

import logging
import signal
import sys
import threading
import time

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import bidding, collector, db, digest, pipeline, settings, sgw
from .timeutil import PACIFIC, iso, utcnow

log = logging.getLogger("radar.worker")
_stop = threading.Event()
_sched_signature: str | None = None


def heartbeat() -> None:
    db.ex("INSERT INTO settings(key,value) VALUES('x_state_worker_heartbeat',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          (db.jdump(iso(utcnow())),))


def scan(slot: str) -> None:
    if not settings.get("live_collection_enabled"):
        return
    n = collector.enqueue_scan(slot)
    db.ex("INSERT INTO runs(kind,started_at,status,note) VALUES(?,?,?,?)",
          (f"scan:{slot}", iso(utcnow()), "enqueued", db.jdump(n)))
    log.info("scan %s enqueued %s", slot, n)


def drain() -> None:
    """Drain the queue one request at a time until it's empty, budgets run out, or the breaker trips."""
    if not settings.get("live_collection_enabled"):
        return
    run_id = db.ex("INSERT INTO runs(kind,started_at,status) VALUES('drain',?,'running')", (iso(utcnow()),)).lastrowid
    reqs = new = upd = errs = 0
    note = ""
    try:
        while not _stop.is_set():
            ok, why = sgw.can_request()
            if not ok:
                note = why
                break
            res = collector.run_one()
            if res is None:
                note = "queue empty"
                break
            reqs += 1
            new += res.get("new", 0)
            upd += res.get("updated", 0)
            errs += 1 if res.get("error") else 0
            heartbeat()
            if new or upd:
                pipeline.process_pending(limit=25)
    except sgw.CollectionBlocked as e:
        note = f"stopped: {e}"
    finally:
        db.ex("UPDATE runs SET finished_at=?, requests=?, new_items=?, updated_items=?, errors=?, status=?, note=? WHERE id=?",
              (iso(utcnow()), reqs, new, upd, errs, "done", note, run_id))


def housekeeping() -> None:
    pipeline.mark_ended()
    pipeline.process_pending(limit=80)


def nightly() -> None:
    from .main import backup_now
    try:
        backup_now()
    except Exception as e:  # noqa: BLE001
        log.warning("backup failed: %s", e)
    collector.prune()
    if settings.get("auto_optimize_schedule"):
        rep = collector.closing_time_report()
        if rep.get("recommendation"):
            settings.put("scan_times_pacific", rep["recommendation"]["scan_times_pacific"])
            bidding.audit("schedule_optimized", None, db.jdump(rep["recommendation"]), actor="worker")
    # monthly reset of the external-AI spend counter
    if utcnow().day == 1:
        settings.put("x_external_ai_spent_month", 0)


def weekly_report() -> None:
    from . import notify
    p = digest.performance()
    t = p["totals"]
    notify.send("weekly", "Weekly performance",
                f"Bought {t['purchased']}, resold {t['resold']}. Realized profit ${t['realized_profit']:.0f} "
                f"(estimated ${t['estimated_profit']:.0f}).", url="/#/stats",
                fingerprint=f"weekly:{utcnow().strftime('%G-%V')}")


def _hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def configure(sched: BackgroundScheduler) -> None:
    """(Re)build cron jobs from settings so schedule changes in the dashboard apply without a restart."""
    global _sched_signature
    s = settings.all_settings()
    sig = db.jdump([s["scan_times_pacific"], s["personal_scan_times_pacific"], s["digest_time_pacific"]])
    if sig == _sched_signature:
        return
    for job in sched.get_jobs():
        if job.id.startswith("scan-") or job.id == "digest":
            job.remove()
    times = sorted(s["scan_times_pacific"])
    personal = set(s["personal_scan_times_pacific"])
    for i, t in enumerate(times):
        h, m = _hm(t)
        slot = "daily" if i == 0 else "twice_daily" if t in personal else "every_scan"
        sched.add_job(scan, CronTrigger(hour=h, minute=m, timezone=PACIFIC), args=[slot], id=f"scan-{t}",
                      max_instances=1, coalesce=True, misfire_grace_time=1800)
    h, m = _hm(s["digest_time_pacific"])
    sched.add_job(digest.send_digest, CronTrigger(hour=h, minute=m, timezone=PACIFIC), id="digest",
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    _sched_signature = sig
    log.info("schedule set: scans %s, digest %s (Pacific)", times, s["digest_time_pacific"])


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    db.migrate()
    heartbeat()
    # restart recovery: anything left 'running' from a crash is closed out; queued tasks simply resume
    db.ex("UPDATE runs SET status='interrupted', finished_at=? WHERE status='running'", (iso(utcnow()),))
    sched = BackgroundScheduler(timezone=PACIFIC, job_defaults={"coalesce": True, "max_instances": 1})
    configure(sched)
    sched.add_job(heartbeat, "interval", seconds=60, id="heartbeat")
    sched.add_job(drain, "interval", seconds=45, id="drain", max_instances=1)
    sched.add_job(housekeeping, "interval", minutes=5, id="housekeeping")
    sched.add_job(bidding.tick, "interval", seconds=60, id="bids")
    sched.add_job(collector.enqueue_saved_refresh, "interval", minutes=20, id="saved-refresh")
    sched.add_job(lambda: configure(sched), "interval", minutes=5, id="reconfigure")
    sched.add_job(nightly, CronTrigger(hour=3, minute=30, timezone=PACIFIC), id="nightly")
    sched.add_job(weekly_report, CronTrigger(day_of_week="mon", hour=8, minute=40, timezone=PACIFIC), id="weekly")
    sched.start()
    log.info("worker started; live collection %s", "ON" if settings.get("live_collection_enabled") else "OFF")

    def _term(*_: object) -> None:
        _stop.set()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    while not _stop.is_set():
        time.sleep(1)
    sched.shutdown(wait=False)


if __name__ == "__main__":
    main()
