import os
from datetime import date, timedelta

import pytest


from app import bidding, db, economics, notify, profiles, sample, settings, sgw, valuation  # noqa: E402
from app.timeutil import sgw_local_to_utc  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset_connection()
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(db.DB_PATH + suffix):
            os.remove(db.DB_PATH + suffix)
    db.migrate()
    yield


# ---------------------------------------------------------------- time
def test_pacific_time_conversion_handles_dst():
    winter = sgw_local_to_utc("2026-12-09T11:40:26")
    summer = sgw_local_to_utc("2026-07-09T11:40:26")
    assert winter.hour == 19  # PST = UTC-8 (verified against a live listing)
    assert summer.hour == 18  # PDT = UTC-7


# ---------------------------------------------------------------- parsing
def test_parse_items_and_image_url():
    data = {"searchResults": {"itemCount": 1, "items": [{
        "itemId": 1, "title": " Technics SL-1200 ", "currentPrice": 50, "minimumBid": 51, "numBids": 2,
        "endTime": "2026-12-09T11:40:26", "imageURL": "https://x/production/115\\Items\\a.jpg", "sellerId": 115}]}}
    items, total = sgw.parse_items(data)
    assert total == 1 and items[0]["title"] == "Technics SL-1200"
    assert items[0]["image_url"] == "https://x/production/115/Items/a.jpg"
    assert items[0]["end_time"] == "2026-12-09T19:40:26Z"


def test_seller_ids_from_url():
    u = "https://shopgoodwill.com/categories/listing?st=&sg=&c=&s=378&lp=0&hp=999999&sbn=&spo=true&snpo=false"
    assert sgw.parse_seller_ids_from_url(u) == [378]
    u2 = "https://shopgoodwill.com/search?sellerIds=12%2C378&pickupOnly=true"
    assert sgw.parse_seller_ids_from_url(u2) == [12, 378]
    assert sgw.parse_seller_ids_from_url("378") == [378]


def test_collection_blocked_when_off():
    ok, why = sgw.can_request()
    assert not ok and "off" in why
    with pytest.raises(sgw.CollectionBlocked):
        sgw.search({"searchText": "x"})


# ---------------------------------------------------------------- profiles
def test_wu_tang_and_purple_tape_classify():
    m = profiles.classify("Raekwon Only Built 4 Cuban Linx Cassette Tape Purple", False)
    ids = {x["profile_id"] for x in m}
    assert "wu-tang" in ids and "purple-tape" in ids


def test_redman_tobacco_excluded():
    assert not [x for x in profiles.classify("Redman Chewing Tobacco Tin Vintage", False) if x["profile_id"] == "wu-tang"]


def test_mac_miller_ambiguous_album_needs_artist():
    assert not [x for x in profiles.classify("Swimming Pool Float Vinyl Inflatable", False) if x["profile_id"] == "mac-miller"]
    assert [x for x in profiles.classify("Mac Miller Swimming Vinyl LP", False) if x["profile_id"] == "mac-miller"]


def test_belt_drive_excluded_from_personal_only():
    m = profiles.classify("Audio Technica LP120 belt drive turntable", False)
    feeds = {x["feed"] for x in m if x["profile_id"] == "turntable-dd"}
    assert feeds == {"resale"}


def test_local_only_profiles_need_local():
    assert not [x for x in profiles.classify("Schwinn beach cruiser bicycle", False) if x["profile_id"] == "beach-cruiser"]
    assert [x for x in profiles.classify("Schwinn beach cruiser bicycle", True) if x["profile_id"] == "beach-cruiser"]


def test_kitchen_mixer_not_dj_mixer():
    assert not [x for x in profiles.classify("KitchenAid Stand Mixer Red", False) if x["profile_id"] == "dj-mixer"]


def test_gpu_vram_verification():
    assert profiles.gpu_vram("NVIDIA RTX 3090 FE")[0] == 24
    assert profiles.gpu_vram("RTX 4060 Ti 8GB")[0] == 8
    assert profiles.gpu_vram("RTX 4060 Ti 16GB")[0] == 16


def test_sneakers_need_size_10():
    assert not [x for x in profiles.classify("Air Jordan 1 Retro Size 9", False) if x["profile_id"] == "sneakers"]
    assert [x for x in profiles.classify("Air Jordan 4 Retro Mens Size 10", False) if x["profile_id"] == "sneakers"]


# ---------------------------------------------------------------- valuation
def _c(price, days, ev="sold", boa=False):
    return {"title": "Pioneer DJM-750MK2 mixer", "price": price, "date": (date.today() - timedelta(days=days)).isoformat(),
            "evidence": ev, "best_offer": boa, "best_offer_unknown": boa}


def test_summary_prefers_recent_window_and_excludes_unknown_best_offer():
    comps = [_c(675, 3), _c(650, 8), _c(625, 12), _c(700, 18), _c(999, 5, boa=True)]
    s = valuation.summarize(comps)
    assert s["n"] == 4 and s["window_days"] == 30 and s["boa_excluded"] == 1
    assert s["most_recent_price"] == 675
    assert s["evidence_type"] == "sold"
    assert s["conservative_value"] <= s["median"]


def test_asking_prices_never_become_sold():
    s = valuation.summarize([_c(100, 1, ev="asking"), _c(120, 1, ev="asking")])
    assert s["evidence_type"] == "asking" and s["confidence"] == "low"
    assert "ASKING" in s["method_note"]


def test_no_evidence_means_manual_research():
    s = valuation.summarize([])
    assert s["confidence"] == "manual_research" and s["conservative_value"] is None


def test_outlier_fence():
    comps = [_c(100, d) for d in (2, 4, 6, 8, 10)] + [_c(900, 1)]
    s = valuation.summarize(comps)
    assert s["high"] == 100 and s.get("outliers_removed") == 1


def test_relevance_requires_model_numbers():
    comps = [{"title": "Pioneer DJM-750MK2 mixer"}, {"title": "Pioneer DJM-250MK2 mixer"}]
    rel = valuation.relevant(comps, "Pioneer DJM-750MK2")
    assert len(rel) == 1 and "750" in rel[0]["title"]


# ---------------------------------------------------------------- economics
def test_profit_math_and_max_bid_consistency():
    listing = {"title": "Pioneer DJM-750MK2 DJ Mixer", "current_price": 85, "minimum_bid": 85, "pickup_only": 1,
               "shipping_price": 0, "cat_full": "Electronics"}
    e = economics.compute(listing, {"conservative_value": 625.0}, {"untested": 0})
    assert e["net_profit"] > 300
    # bidding exactly the max bid should leave >= min profit and >= min ROI
    e2 = economics.compute(listing, {"conservative_value": 625.0}, {"untested": 0}, bid=e["max_bid"])
    assert e2["net_profit"] >= settings.get("min_profit") - 1
    assert e2["roi"] >= settings.get("min_roi") - 0.01
    total = [ln for ln in e["lines"] if ln.get("total")][0]["amount"]
    assert abs(total - e["net_profit"]) < 0.01
    parts = sum(ln["amount"] for ln in e["lines"] if not ln.get("total"))
    assert abs(parts - e["net_profit"]) < 0.05


def test_untested_and_bulk_are_more_conservative():
    base = {"title": "Snap-on wrench set", "current_price": 50, "minimum_bid": 50, "pickup_only": 0, "shipping_price": 0}
    clean = economics.compute(base, {"conservative_value": 400.0}, None)
    bulk = economics.compute({**base, "title": "Snap-on tool lot untested"}, {"conservative_value": 400.0, "as_is_value": 220.0}, None)
    assert bulk["net_profit"] < clean["net_profit"]
    assert bulk["as_is_net_profit"] is not None and bulk["as_is_net_profit"] < bulk["net_profit"]


def test_no_valuation_no_profit_claim():
    e = economics.compute({"title": "Mystery box", "current_price": 5, "minimum_bid": 5}, None, None)
    assert e["net_profit"] is None and e["max_bid"] is None


# ---------------------------------------------------------------- bidding controls
def _roomy_limits():
    settings.put("daily_spending_limit", 5000.0)
    settings.put("max_concurrent_committed", 5000.0)
    settings.put("per_item_max_total_default", 5000.0)


def test_bid_controls_and_duplicates():
    sample.load()
    _roomy_limits()
    lid = 900000007  # Technics sample, ends in ~2.8h
    with pytest.raises(bidding.BidRejected):
        bidding.plan(lid, 1.0)  # below minimum bid
    settings.put("per_item_max_total_default", 100.0)
    with pytest.raises(bidding.BidRejected, match="per-item cap"):
        bidding.plan(lid, 300.0, note="override")
    settings.put("per_item_max_total_default", 1000.0)
    a = bidding.plan(lid, 300.0, note="override")
    b = bidding.plan(lid, 310.0, note="override")
    assert a["id"] == b["id"]  # second plan updates, never duplicates
    assert db.q1("SELECT COUNT(*) c FROM bids WHERE listing_id=?", (lid,))["c"] == 1
    bidding.set_emergency_stop(True)
    with pytest.raises(bidding.BidRejected, match="Emergency"):
        bidding.plan(lid, 320.0)
    assert db.q1("SELECT status FROM bids WHERE listing_id=?", (lid,))["status"] == "cancelled"


def test_auto_mode_is_simulation_only():
    sample.load()
    _roomy_limits()
    r = bidding.plan(900000007, 300.0, mode="auto", note="override")
    assert r["status"] == "simulated"
    assert settings.get("auto_bid_submission_allowed") is False


def test_daily_limit_blocks():
    sample.load()
    settings.put("per_item_max_total_default", 5000.0)
    with pytest.raises(bidding.BidRejected, match="spending limit"):
        bidding.plan(900000007, 300.0, note="override")


def test_minimum_profit_guard():
    sample.load()
    _roomy_limits()
    # Snap-on lot sample is resale-only: bidding near its resale value must be refused
    with pytest.raises(bidding.BidRejected, match="minimum"):
        bidding.plan(900000010, 300.0)
    # ...unless explicitly overridden
    assert bidding.plan(900000010, 300.0, note="override")["status"] == "approved"


# ---------------------------------------------------------------- notifications
def test_notification_dedupe():
    settings.put("push_enabled", False)
    settings.put("quiet_hours_pacific", [])
    assert notify.send("x", "t", "b", fingerprint="fp1") is True
    assert notify.send("x", "t", "b", fingerprint="fp1") is False


def test_sample_rows_are_labeled_and_never_alert():
    n = sample.load()
    assert n == db.q1("SELECT COUNT(*) c FROM listings WHERE is_sample=1")["c"]
    assert db.q1("SELECT COUNT(*) c FROM notifications")["c"] == 0
    for v in db.q("SELECT method_note, comps FROM valuations"):
        if db.jload(v["comps"]):
            assert "SAMPLE" in v["method_note"]


def test_ai_estimate_used_only_when_no_comps(monkeypatch):
    monkeypatch.setattr(valuation, "ai_estimate", lambda l, a, asking: {
        "low": 80.0, "likely": 120.0, "high": 160.0, "confidence": "medium", "reasoning": "test", "model": "m"})
    monkeypatch.setattr(valuation, "fetch_ebay_browse", lambda q: None)
    db.ex("INSERT INTO listings(id,title,current_price,minimum_bid,status,end_time,first_seen,last_seen) "
          "VALUES(5,'Fluke 87V multimeter',20,21,'open','2099-01-01T00:00:00Z','x','x')")
    v = valuation.value_listing(db.q1("SELECT * FROM listings WHERE id=5"), None)
    # profit runs on the AI's likely price when there are no eBay sales
    assert v["evidence_type"] == "ai_estimate" and v["conservative_value"] == 120.0 and v["value_basis"] == "ai_estimate"
    assert "ebay.com/sch" in v["sold_search_url"] and "LH_Sold=1" in v["sold_search_url"]


def test_ai_estimate_beats_asking_comps(monkeypatch):
    monkeypatch.setattr(valuation, "ai_estimate", lambda l, a, asking: {
        "low": 1.0, "likely": 2.0, "high": 3.0, "confidence": "low", "reasoning": "x", "model": "m"})
    monkeypatch.setattr(valuation, "fetch_ebay_browse", lambda q: [
        {"title": "Fluke 87V multimeter", "price": p, "evidence": "asking"} for p in (150, 160, 170, 180)])
    db.ex("INSERT INTO listings(id,title,current_price,minimum_bid,status,end_time,first_seen,last_seen) "
          "VALUES(6,'Fluke 87V multimeter',20,21,'open','2099-01-01T00:00:00Z','x','x')")
    v = valuation.value_listing(db.q1("SELECT * FROM listings WHERE id=6"), None)
    # the rule is: most recent eBay sale, else the AI estimate (asking prices are only a last resort)
    assert v["value_basis"] == "ai_estimate" and v["conservative_value"] == 2.0
    assert v["asking_n"] == 4


def test_most_recent_sale_is_the_value(monkeypatch):
    from datetime import date, timedelta
    monkeypatch.setattr(valuation, "ai_estimate", lambda l, a, asking: {
        "low": 50.0, "likely": 90.0, "high": 130.0, "confidence": "medium", "reasoning": "x", "model": "m"})
    d = lambda n: (date.today() - timedelta(days=n)).isoformat()
    sold = [{"title": "Fluke 87V multimeter", "price": p, "date": d(n), "evidence": "sold"}
            for p, n in ((100, 20), (110, 15), (105, 9), (125, 2))]
    monkeypatch.setattr(valuation, "fetch_ebay_marketplace_insights", lambda q: sold)
    db.ex("INSERT INTO listings(id,title,current_price,minimum_bid,status,end_time,first_seen,last_seen) "
          "VALUES(7,'Fluke 87V multimeter',20,21,'open','2099-01-01T00:00:00Z','x','x')")
    v = valuation.value_listing(db.q1("SELECT * FROM listings WHERE id=7"), None)
    assert v["value_basis"] == "recent_sold" and v["conservative_value"] == 125.0
    e = economics.compute(db.q1("SELECT * FROM listings WHERE id=7"), v, None)
    assert e["resale_value"] == 125.0 and e["value_basis"] == "recent_sold"
    # an outlier last sale gives way to the AI estimate when that sits closer to the median
    v2 = dict(v, most_recent_price=400.0, ai_likely=110.0)
    assert economics.resale_basis(v2) == (110.0, "ai_estimate")
