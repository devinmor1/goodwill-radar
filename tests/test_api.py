import os

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402


def client():
    db.reset_connection()
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(db.DB_PATH + suffix):
            os.remove(db.DB_PATH + suffix)
    c = TestClient(app)
    c.__enter__()
    return c


def test_auth_required_and_login():
    c = client()
    assert c.get("/api/feed").status_code == 401
    assert c.post("/api/login", json={"password": "nope"}).status_code == 401
    assert c.post("/api/login", json={"password": "pw-test"}).status_code == 200
    r = c.get("/api/feed?view=resale")
    assert r.status_code == 200 and r.json()["items"]


def test_health_is_public_and_has_no_secrets():
    c = client()
    r = c.get("/api/health").json()
    assert r["ok"] is True and "APP_PASSWORD" not in str(r)


def test_settings_never_expose_secret_values():
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    r = c.get("/api/settings").json()
    assert "pw-test" not in str(r)
    assert r["secrets_present"]["APP_PASSWORD"] is True


def test_auto_bid_submission_cannot_be_enabled():
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    r = c.put("/api/settings", json={"auto_bid_submission_allowed": True}).json()
    assert "auto_bid_submission_allowed" in r["errors"]


def test_item_actions_and_dismiss_hides():
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    items = c.get("/api/feed?view=resale").json()["items"]
    lid = items[0]["id"]
    assert c.post(f"/api/item/{lid}/action", json={"action": "save"}).status_code == 200
    assert lid in [i["id"] for i in c.get("/api/feed?view=saved").json()["items"]]
    c.post(f"/api/item/{lid}/action", json={"action": "dismiss"})
    assert lid not in [i["id"] for i in c.get("/api/feed?view=resale").json()["items"]]
    assert lid in [i["id"] for i in c.get("/api/feed?view=dismissed").json()["items"]]


def test_manual_comp_updates_valuation():
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    lid = 900000013  # sample with no comps
    c.post(f"/api/item/{lid}/comp", json={"price": 80, "sold_date": "2026-12-01"})
    c.post(f"/api/item/{lid}/comp", json={"price": 90, "sold_date": "2026-12-03"})
    item = c.get(f"/api/item/{lid}").json()
    assert item["valuation"]["n"] == 2 and item["valuation"]["most_recent_price"] == 90


def test_profiles_validation():
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    bad = c.put("/api/profiles", json={"profiles": [{"id": "x", "feed": "resale", "match": ["("]}]})
    assert bad.status_code == 400


def test_store_search_saves_and_repeats():
    from app import profiles
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    r = c.post("/api/searches", json={"text": "technics sl-1200"}).json()
    sid = r["search"]["id"]
    assert r["queued"] is True and r["search"]["cadence"] == "none"
    # searched once: not part of the scheduled scans yet
    assert not any(p["profile_id"] == sid for p in profiles.search_plan("daily"))
    assert c.put(f"/api/searches/{sid}", json={"cadence": "daily"}).json()["ok"]
    assert any(p["profile_id"] == sid for p in profiles.search_plan("daily"))
    assert not any(p["profile_id"] == sid for p in profiles.search_plan("every_scan"))
    # saved searches never leak into the editable profile list
    assert all(p.get("kind") != "saved" for p in c.get("/api/profiles").json()["profiles"])
    assert c.get("/api/feed?view=search&profile=" + sid).status_code == 200
    assert c.delete(f"/api/searches/{sid}").json()["ok"]
    assert c.get("/api/searches").json()["searches"] == []


def test_local_pickup_comes_first():
    c = client()
    c.post("/api/login", json={"password": "pw-test"})
    for view in ("resale", "personal", "today"):
        items = c.get(f"/api/feed?view={view}&sort=profit").json()["items"]
        flags = [i["pickup_only"] for i in items]
        assert flags == sorted(flags, reverse=True)
