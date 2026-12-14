"""SQLite storage with versioned migrations. One file, WAL mode, shared by web + worker."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.environ.get("DB_PATH", os.path.join(DATA_DIR, "radar.db"))

_local = threading.local()

MIGRATIONS: list[str] = [
    # 1: core schema
    """
    CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY,               -- ShopGoodwill itemId
        title TEXT NOT NULL,
        category_id INTEGER,
        category_name TEXT,
        cat_full TEXT,
        seller_id INTEGER,
        current_price REAL,
        minimum_bid REAL,
        num_bids INTEGER DEFAULT 0,
        buy_now_price REAL DEFAULT 0,
        shipping_price REAL,                 -- as reported by search (often 0 = unknown)
        start_time TEXT,                     -- UTC ISO
        end_time TEXT,                       -- UTC ISO
        image_url TEXT,
        pickup_only INTEGER DEFAULT 0,
        is_local INTEGER DEFAULT 0,          -- San Diego pickup seller
        status TEXT DEFAULT 'open',          -- open | ended
        final_price REAL,
        first_seen TEXT,
        last_seen TEXT,
        last_price_change TEXT,
        price_at_first_seen REAL,
        is_sample INTEGER DEFAULT 0,
        raw_json TEXT
    );
    CREATE INDEX IF NOT EXISTS ix_listings_end ON listings(end_time);
    CREATE INDEX IF NOT EXISTS ix_listings_local ON listings(is_local, status);

    CREATE TABLE IF NOT EXISTS matches (
        listing_id INTEGER NOT NULL,
        profile_id TEXT NOT NULL,
        feed TEXT NOT NULL,                  -- resale | personal
        priority INTEGER NOT NULL,
        tags TEXT,                           -- json list
        matched TEXT,                        -- matched term
        created_at TEXT,
        PRIMARY KEY (listing_id, profile_id, feed)
    );
    CREATE INDEX IF NOT EXISTS ix_matches_feed ON matches(feed);

    CREATE TABLE IF NOT EXISTS analyses (
        listing_id INTEGER PRIMARY KEY,
        stage1_score REAL,
        stage1_reasons TEXT,
        identified_product TEXT,
        brand TEXT,
        model TEXT,
        observations TEXT,
        items_found TEXT,                    -- json list for bulk lots
        confidence REAL,
        alternatives TEXT,
        condition TEXT,
        risks TEXT,
        needs_more_photos INTEGER DEFAULT 0,
        untested INTEGER DEFAULT 0,
        visual_verified INTEGER DEFAULT 0,
        visual_status TEXT,                  -- done | not_visually_verified | pending | skipped
        model_used TEXT,
        image_hash TEXT,
        updated_at TEXT
    );

    CREATE TABLE IF NOT EXISTS valuations (
        listing_id INTEGER PRIMARY KEY,
        query TEXT,
        source TEXT,                         -- soldcomps | ebay_mi | discogs | manual | none
        evidence_type TEXT,                  -- sold | asking | mixed | none
        comps TEXT,                          -- json list
        most_recent_price REAL,
        most_recent_date TEXT,
        median REAL,
        mean REAL,
        low REAL,
        high REAL,
        n INTEGER DEFAULT 0,
        window_days INTEGER,
        conservative_value REAL,
        as_is_value REAL,
        liquidity TEXT,
        confidence TEXT,                     -- high | medium | low | manual_research
        method_note TEXT,
        updated_at TEXT
    );

    CREATE TABLE IF NOT EXISTS comp_cache (
        key TEXT PRIMARY KEY,
        source TEXT,
        payload TEXT,
        fetched_at TEXT
    );

    CREATE TABLE IF NOT EXISTS manual_comps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_id INTEGER,
        price REAL NOT NULL,
        sold_date TEXT,
        source TEXT,
        url TEXT,
        note TEXT,
        evidence_type TEXT DEFAULT 'sold',
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS economics (
        listing_id INTEGER PRIMARY KEY,
        bid_basis REAL,
        acquisition_cost REAL,
        selling_costs REAL,
        net_profit REAL,
        roi REAL,
        max_bid REAL,
        resale_score REAL,
        personal_score REAL,
        breakdown TEXT,
        computed_at TEXT
    );

    CREATE TABLE IF NOT EXISTS user_state (
        listing_id INTEGER PRIMARY KEY,
        saved INTEGER DEFAULT 0,
        favorite INTEGER DEFAULT 0,
        dismissed INTEGER DEFAULT 0,
        dismissed_price REAL,
        archived INTEGER DEFAULT 0,
        notes TEXT,
        bid_limit REAL,
        purchased INTEGER DEFAULT 0,
        purchase_price REAL,
        purchase_costs REAL,
        purchased_at TEXT,
        resold INTEGER DEFAULT 0,
        resale_revenue REAL,
        resale_costs REAL,
        resold_at TEXT,
        viewed INTEGER DEFAULT 0,
        updated_at TEXT
    );

    CREATE TABLE IF NOT EXISTS bids (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_id INTEGER NOT NULL,
        mode TEXT NOT NULL,                  -- manual | assisted | auto
        max_bid REAL NOT NULL,
        max_total REAL,
        status TEXT NOT NULL,                -- planned | approved | simulated | placed_manually | cancelled | won | lost
        window_minutes INTEGER DEFAULT 180,
        note TEXT,
        created_at TEXT,
        updated_at TEXT
    );
    CREATE UNIQUE INDEX IF NOT EXISTS ux_bids_active ON bids(listing_id)
        WHERE status IN ('planned','approved','simulated','placed_manually');

    CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT, actor TEXT, action TEXT, listing_id INTEGER, detail TEXT
    );

    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_id INTEGER,
        kind TEXT,
        fingerprint TEXT UNIQUE,
        title TEXT,
        body TEXT,
        url TEXT,
        channels TEXT,
        sent_at TEXT
    );

    CREATE TABLE IF NOT EXISTS push_subscriptions (
        endpoint TEXT PRIMARY KEY,
        keys TEXT,
        user_agent TEXT,
        created_at TEXT,
        last_ok TEXT,
        failures INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS digests (
        day TEXT PRIMARY KEY,
        payload TEXT,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT, started_at TEXT, finished_at TEXT,
        requests INTEGER DEFAULT 0, new_items INTEGER DEFAULT 0, updated_items INTEGER DEFAULT 0,
        errors INTEGER DEFAULT 0, status TEXT, note TEXT
    );

    CREATE TABLE IF NOT EXISTS request_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT, host TEXT, path TEXT, status INTEGER, ms INTEGER, note TEXT
    );
    CREATE INDEX IF NOT EXISTS ix_reqlog_ts ON request_log(ts);

    CREATE TABLE IF NOT EXISTS task_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,                  -- search | refresh
        profile_id TEXT,
        payload TEXT,
        priority INTEGER DEFAULT 5,
        status TEXT DEFAULT 'queued',        -- queued | done | failed | skipped
        enqueued_at TEXT,
        done_at TEXT,
        dedupe_key TEXT
    );
    CREATE INDEX IF NOT EXISTS ix_queue_status ON task_queue(status, priority, id);

    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_id INTEGER, action TEXT, ts TEXT, detail TEXT
    );

    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """,
    # 2: ended-price tracking + image cache index
    """
    CREATE TABLE IF NOT EXISTS image_cache (
        url TEXT PRIMARY KEY,
        path TEXT,
        sha1 TEXT,
        bytes INTEGER,
        fetched_at TEXT,
        status INTEGER
    );
    CREATE INDEX IF NOT EXISTS ix_events_action ON events(action);
    """,
    # 3: AI resale estimate + eBay asking prices; re-value everything that had no evidence
    """
    ALTER TABLE valuations ADD COLUMN ai_low REAL;
    ALTER TABLE valuations ADD COLUMN ai_likely REAL;
    ALTER TABLE valuations ADD COLUMN ai_high REAL;
    ALTER TABLE valuations ADD COLUMN ai_note TEXT;
    ALTER TABLE valuations ADD COLUMN ai_model TEXT;
    ALTER TABLE valuations ADD COLUMN sold_search_url TEXT;
    DELETE FROM valuations WHERE source='none' OR evidence_type='none';
    UPDATE economics SET computed_at=NULL;
    """,
    # 4: retry valuations that came back empty before the AI-estimate fix
    """
    DELETE FROM valuations WHERE evidence_type='none' OR evidence_type IS NULL;
    UPDATE economics SET computed_at=NULL;
    """,
    # 5: eBay asking prices are now connected: re-value everything that only had an AI estimate
    """
    DELETE FROM valuations WHERE evidence_type IN ('ai_estimate','none') OR evidence_type IS NULL;
    DELETE FROM comp_cache WHERE source='ebay_browse';
    UPDATE economics SET computed_at=NULL;
    """,
    # 6: profit now runs on the most recent eBay sale (or the AI estimate when there is none): re-score everything
    """
    UPDATE economics SET computed_at=NULL;
    """,
]


def connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def get() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = connect()
        _local.conn = conn
    return conn


def reset_connection() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None


def migrate() -> int:
    conn = get()
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (v INTEGER)")
    row = conn.execute("SELECT v FROM schema_version").fetchone()
    current = row["v"] if row else 0
    for i, sql in enumerate(MIGRATIONS, start=1):
        if i > current:
            conn.executescript(sql)
            if current == 0 and i == 1:
                conn.execute("INSERT INTO schema_version (v) VALUES (?)", (i,))
            else:
                conn.execute("UPDATE schema_version SET v=?", (i,))
            current = i
    return current


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = get()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def q(sql: str, args: tuple | list = ()) -> list[dict]:
    return [dict(r) for r in get().execute(sql, args).fetchall()]


def q1(sql: str, args: tuple | list = ()) -> dict | None:
    r = get().execute(sql, args).fetchone()
    return dict(r) if r else None


def ex(sql: str, args: tuple | list = ()) -> sqlite3.Cursor:
    return get().execute(sql, args)


def jdump(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"), default=str)


def jload(s: str | None, default: Any = None) -> Any:
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return default
