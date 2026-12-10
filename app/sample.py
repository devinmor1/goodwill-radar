"""Clearly labeled sample data so the app can be tested before live collection is switched on.

Every sample row has is_sample=1 and shows a SAMPLE badge. Sample comps are illustrative numbers, carry no links,
and say so. None of this is ever presented as a real discovery, and sample rows never trigger alerts.
"""
from __future__ import annotations

from datetime import timedelta

from . import db, economics, pipeline, valuation
from .timeutil import iso, utcnow

SAMPLES = [
    # id, title, cat, price, bids, hours_left, local, pickup, comps(list of (price, days_ago)), analysis
    (900000001, "Pioneer DJM-750MK2 4 Channel DJ Mixer - Untested", "Electronics > Pro Audio > DJ Equipment", 85, 4, 2.2, 1, 1,
     [(675, 3), (650, 8), (625, 12), (700, 18), (640, 25)],
     {"identified_product": "Pioneer DJM-750MK2", "brand": "Pioneer DJ", "model": "DJM-750MK2", "confidence": 0.86,
      "observations": "Front panel shows 4 channel faders, BEAT FX section, 'DJM-750MK2' silkscreen top left.",
      "condition": "used-good", "untested": 1, "risks": ["Power cable not visible", "Untested: faders and phono inputs unverified"]}),
    (900000002, "Huge Lot of Vinyl Records LPs Approx 150 Albums Rock Soul Jazz", "Music > Records", 40, 6, 1.4, 1, 1,
     [(420, 12), (380, 30), (510, 44), (360, 60)],
     {"identified_product": "Mixed vinyl collection (~150 LPs)", "confidence": 0.62,
      "items_found": ["Marvin Gaye - What's Going On (Tamla)", "Miles Davis - Kind of Blue (Columbia 6-eye?)",
                      "Earth Wind & Fire - That's the Way of the World", "Led Zeppelin II"],
      "observations": "Three crates visible; spines readable on the front row only.", "condition": "used-worn",
      "risks": ["Most spines unreadable", "Original-pressing claims can't be confirmed from covers", "Sleeve wear"],
      "needs_more_photos": 1}),
    (900000003, "Herman Miller Aeron Chair Size B Fully Loaded Graphite", "Home > Furniture > Office", 60, 3, 5.0, 1, 1,
     [(410, 4), (385, 9), (450, 15), (395, 21), (430, 27), (370, 33)],
     {"identified_product": "Herman Miller Aeron (classic), size B", "brand": "Herman Miller", "model": "Aeron",
      "confidence": 0.8, "condition": "used-good", "risks": ["Mesh tear not visible but seat underside not shown"]}),
    (900000004, "Raekwon Only Built 4 Cuban Linx Cassette Tape 1995 Loud", "Music > Cassettes", 12, 2, 46, 0, 0,
     [(185, 20), (160, 41), (210, 70)],
     {"identified_product": "Raekwon - Only Built 4 Cuban Linx... (cassette)", "confidence": 0.7,
      "observations": "Purple cassette shell visible, Loud/RCA logos on J-card.",
      "risks": ["Can't confirm original 1995 pressing vs later reissue from one photo"], "needs_more_photos": 1}),
    (900000005, "Wu Wear Vintage 90s Denim Jacket Mens XL Embroidered W", "Clothing > Men > Coats", 22, 1, 70, 0, 0,
     [(140, 14), (95, 38), (165, 52)],
     {"identified_product": "Wu Wear embroidered denim jacket (90s)", "confidence": 0.66,
      "risks": ["Tag not shown: authenticity unconfirmed"]}),
    (900000006, "Mac Miller The Divine Feminine Vinyl LP Sealed", "Music > Records", 18, 0, 90, 0, 0,
     [(32, 6), (29, 15), (35, 22), (30, 31)],
     {"identified_product": "Mac Miller - The Divine Feminine (standard LP)", "confidence": 0.74,
      "risks": ["Standard cover, NOT the Urban Outfitters alternate grandmother-photo edition"]}),
    (900000007, "Technics SL-1200MK2 Turntable Direct Drive w/ Dust Cover", "Electronics > Turntables", 210, 11, 2.8, 0, 0,
     [(520, 5), (560, 11), (495, 16), (540, 24), (575, 29)],
     {"identified_product": "Technics SL-1200MK2", "brand": "Technics", "model": "SL-1200MK2", "confidence": 0.9,
      "condition": "used-good", "risks": ["Headshell and cartridge not visible", "Pitch fader condition unknown"]}),
    (900000008, "NVIDIA GeForce RTX 3090 Founders Edition 24GB Graphics Card", "Computers > Components", 340, 9, 1.1, 0, 0,
     [(720, 2), (690, 6), (745, 9), (700, 13), (680, 19), (710, 25)],
     {"identified_product": "NVIDIA RTX 3090 Founders Edition (24GB)", "confidence": 0.88, "untested": 1,
      "risks": ["Untested", "Check for mining wear / thermal pad condition"]}),
    (900000009, "Sony Alpha a7 III Mirrorless Camera Body w/ 28-70mm Lens Charger", "Cameras > Digital", 300, 14, 20, 0, 0,
     [(1050, 4), (980, 10), (1100, 17), (1020, 26)],
     {"identified_product": "Sony a7 III (ILCE-7M3) with FE 28-70mm kit lens", "confidence": 0.84,
      "risks": ["Shutter count unknown", "Sensor not visible"]}),
    (900000010, "Snap-On Tool Lot Wrenches Ratchets Sockets Approx 40 pcs", "Tools > Hand Tools", 95, 8, 2.5, 0, 0,
     [(380, 9), (420, 22), (350, 35)],
     {"identified_product": "Snap-on hand tool assortment", "confidence": 0.7,
      "items_found": ["Snap-on 3/8 drive ratchet F80", "Combination wrenches (SAE)", "Shallow sockets"],
      "risks": ["Some pieces may be other brands"]}),
    (900000011, "Left Handed Golf Club Set Irons Driver Putter Bag", "Sporting Goods > Golf", 25, 1, 30, 1, 1,
     [(120, 12), (90, 30)],
     {"identified_product": "Left-handed starter golf set (mixed brands)", "confidence": 0.6}),
    (900000012, "Schwinn Beach Cruiser Bicycle 26in Teal", "Sporting Goods > Bicycles", 35, 2, 26, 1, 1,
     [(160, 10), (140, 23), (175, 40)],
     {"identified_product": "Schwinn 26\" single-speed cruiser", "confidence": 0.75,
      "risks": ["Tires look flat", "Chain rust visible"]}),
    (900000013, "Box of Misc Electronics Cables Old Equipment", "Electronics > Other", 9, 0, 3.0, 1, 1,
     [],
     {"identified_product": "Mixed cables and accessories", "confidence": 0.35,
      "items_found": ["RCA cables", "Power strips", "Old router"], "risks": ["Nothing identifiable of value"]}),
    (900000014, "Ortofon Concorde MkII Scratch Cartridge DJ Needle", "Electronics > Turntable Parts", 28, 3, 9, 0, 0,
     [(95, 7), (88, 16), (102, 24)],
     {"identified_product": "Ortofon Concorde MkII Scratch", "confidence": 0.82,
      "risks": ["Stylus wear unknown; budget for replacement stylus"]}),
]


def load() -> int:
    """(Re)load sample rows. Real rows are never touched."""
    clear()
    now = utcnow()
    for (lid, title, cat, price, bids, hrs, local, pickup, comps, an) in SAMPLES:
        item = {"id": lid, "title": title, "category_id": 0, "category_name": cat.split(" > ")[-1], "cat_full": cat,
                "seller_id": 0, "current_price": float(price), "minimum_bid": float(price) + 1, "num_bids": bids,
                "buy_now_price": 0.0, "shipping_price": 0.0, "start_time": iso(now - timedelta(days=5)),
                "end_time": iso(now + timedelta(hours=hrs)), "image_url": f"/api/sample-image/{lid}", "raw": {}}
        pipeline.ingest([item], is_local=bool(local), pickup_only=bool(pickup), profile_id=None, sample=True)
        db.ex("""INSERT OR REPLACE INTO analyses(listing_id, identified_product, brand, model, observations, items_found,
                 confidence, alternatives, condition, risks, needs_more_photos, untested, visual_verified, visual_status,
                 model_used, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,'done','sample data (no model run)',?)""",
              (lid, an.get("identified_product"), an.get("brand"), an.get("model"), an.get("observations"),
               db.jdump(an.get("items_found", [])), an.get("confidence"), db.jdump([]), an.get("condition"),
               db.jdump(an.get("risks", [])), an.get("needs_more_photos", 0), an.get("untested", 0), iso(now)))
        comp_rows = [{"title": an.get("identified_product"), "price": float(p),
                      "date": (now - timedelta(days=d)).date().isoformat(), "url": None, "evidence": "sold",
                      "source": "SAMPLE (illustrative, not a real sale)"} for p, d in comps]
        v = valuation.summarize(comp_rows, bool(an.get("untested")))
        v.update({"query": an.get("identified_product"), "source": "sample", "comps": comp_rows})
        if comp_rows:
            v["method_note"] = "SAMPLE DATA. " + (v.get("method_note") or "")
        valuation.save_valuation(lid, v)
    pipeline.process_pending(limit=200)
    return len(SAMPLES)


def clear() -> None:
    ids = [r["id"] for r in db.q("SELECT id FROM listings WHERE is_sample=1")]
    for t in ("matches", "analyses", "valuations", "economics", "user_state", "bids", "manual_comps", "events"):
        db.ex(f"DELETE FROM {t} WHERE listing_id IN (SELECT id FROM listings WHERE is_sample=1)")
    db.ex("DELETE FROM listings WHERE is_sample=1")
    _ = ids


SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#{c1}"/><stop offset="1" stop-color="#{c2}"/></linearGradient></defs>
<rect width="480" height="360" fill="url(#g)"/>
<text x="240" y="170" text-anchor="middle" font-family="Helvetica,Arial,sans-serif" font-size="30" font-weight="700" fill="#fff" opacity=".95">{label}</text>
<text x="240" y="212" text-anchor="middle" font-family="Helvetica,Arial,sans-serif" font-size="16" fill="#fff" opacity=".8">SAMPLE · no real photo</text>
</svg>"""

PALETTE = [("1f3a5f", "3d6e9e"), ("4a2c5e", "8a4f9e"), ("214d3b", "3f8a68"), ("5e3a1f", "a0693a"), ("3b3b45", "6b6b7a")]


def svg_for(lid: int) -> str:
    row = next((s for s in SAMPLES if s[0] == lid), None)
    label = (row[9].get("brand") or row[1].split()[0]) if row else "Sample"
    c1, c2 = PALETTE[lid % len(PALETTE)]
    return SVG.format(c1=c1, c2=c2, label=label[:18])
