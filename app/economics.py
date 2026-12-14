"""Deterministic profit math. Every number is explainable line by line in the dashboard.

net profit = resale value - (bid + tax + ShopGoodwill shipping + handling + pickup transport)
                          - (marketplace fees + outbound shipping + packaging + testing + repair + risk + disposal)
"""
from __future__ import annotations

import math
import re
from typing import Any

from . import settings

LARGE = re.compile(r"furniture|desk|chair|cabinet|speaker|receiver|amplifier|piano|organ|tv|television|server|rack|"
                   r"bicycle|bike|drum|treadmill|printer|monitor|stereo|console table|pallet|crate|guitar amp", re.I)
SMALL = re.compile(r"cassette|cd\b|cartridge|stylus|needle|sunglass|watch|jewelry|card|game boy|ds\b|arduino|raspberry|"
                   r"esp32|jetson|ram|ddr|ssd|lens|camera|phone|shoe|sneaker|jordan", re.I)
VINYL = re.compile(r"vinyl|\blp\b|records?\b|12\"|45 rpm", re.I)


def size_class(listing: dict[str, Any]) -> str:
    text = f"{listing.get('title','')} {listing.get('cat_full','')}"
    if LARGE.search(text):
        return "large"
    if VINYL.search(text) and re.search(r"lot|collection|crate|box", text, re.I):
        return "large"
    if SMALL.search(text):
        return "small"
    return "medium"


def is_bulk(listing: dict[str, Any]) -> bool:
    return bool(re.search(r"\blot\b|\bbulk\b|collection|assorted|\bbox of\b|crate|pallet|\bmixed\b|bundle",
                          listing.get("title", ""), re.I))


BASIS_LABEL = {"recent_sold": "Resale value (most recent eBay sale)", "ai_estimate": "Resale value (AI estimate)",
               "asking": "Resale value (from eBay asking prices)"}


def resale_basis(valuation: dict[str, Any] | None) -> tuple[float | None, str | None]:
    """Most recent eBay sold price, else the AI estimate (see valuation.choose_value_basis).

    Worked out from the stored valuation row too, so listings valued before this rule get fixed
    the next time their profit is recalculated, with no new lookups."""
    v = valuation or {}
    recent, likely, med = v.get("most_recent_price"), v.get("ai_likely"), v.get("median")
    if v.get("evidence_type") == "sold" and recent:
        outlier = bool(med) and abs(recent - med) > 0.4 * med
        if outlier and likely and abs(likely - med) < abs(recent - med):
            return float(likely), "ai_estimate"
        return float(recent), "recent_sold"
    if likely:
        return float(likely), "ai_estimate"
    if v.get("conservative_value"):
        return float(v["conservative_value"]), "asking" if v.get("evidence_type") == "asking" else v.get("evidence_type")
    return None, None


def compute(listing: dict[str, Any], valuation: dict[str, Any] | None, analysis: dict[str, Any] | None,
            bid: float | None = None) -> dict[str, Any]:
    s = settings.all_settings()
    pickup = bool(listing.get("pickup_only"))
    size = size_class(listing)
    bulk = is_bulk(listing)
    untested = bool(analysis and analysis.get("untested")) or bool(
        re.search(r"untested|as[\s\-]is|for parts|not working|repair", listing.get("title", ""), re.I))
    current = float(listing.get("current_price") or 0)
    minimum = float(listing.get("minimum_bid") or current)
    bid_basis = float(bid) if bid is not None else max(current, minimum)

    resale, basis = resale_basis(valuation)
    resale_untested_basis = round(resale * 0.55, 2) if (untested and resale) else None
    lines: list[dict[str, Any]] = []

    # ---- acquisition
    if pickup:
        ship_in, ship_note = 0.0, "pickup only"
        transport = s["pickup_transport_cost"]
    else:
        reported = float(listing.get("shipping_price") or 0)
        ship_in = reported if reported > 0 else s["default_inbound_shipping"] * (2.5 if size == "large" else 1.0)
        ship_note = "listed" if reported > 0 else "estimate (search results don't include shipping)"
        transport = 0.0
    handling = 0.0 if pickup else s["sgw_handling_fee"]
    tax_rate = s["sales_tax_rate"]

    def acquisition(b: float) -> float:
        return b + b * tax_rate + ship_in + handling + transport

    # ---- selling
    local_sale = pickup and size == "large"
    fee_rate = s["local_sale_fee_rate"] if local_sale else s["marketplace_fee_rate"]
    fixed_fee = 0.0 if local_sale else s["marketplace_fixed_fee"]
    outbound = 0.0 if local_sale else s[f"outbound_shipping_{size}"]
    packaging = 0.0 if local_sale else s["packaging_cost"]
    testing = s["testing_cost_untested"] if untested else 0.0

    result: dict[str, Any] = {"bid_basis": round(bid_basis, 2), "size": size, "bulk": bulk, "untested": untested,
                              "pickup": pickup, "channel": "local (FB Marketplace / OfferUp)" if local_sale else "eBay",
                              "ship_note": ship_note, "value_basis": basis}
    if not resale:
        acq = acquisition(bid_basis)
        result.update({"acquisition_cost": round(acq, 2), "net_profit": None, "roi": None, "max_bid": None,
                       "selling_costs": None, "resale_value": None, "lines": [
                           {"label": "Current bid", "amount": round(bid_basis, 2)},
                           {"label": f"Tax ({tax_rate*100:.2f}%)", "amount": round(bid_basis * tax_rate, 2)},
                           {"label": f"Shipping ({ship_note})", "amount": round(ship_in, 2)},
                           {"label": "Handling", "amount": round(handling, 2)},
                           {"label": "Pickup transport", "amount": round(transport, 2)},
                           {"label": "Total acquisition", "amount": round(acq, 2), "total": True}]})
        return result

    value = float(resale)
    unsold_haircut = 0.0
    disposal = 0.0
    if bulk:
        unsold_haircut = value * s["bulk_unsold_fraction"]
        disposal = s["bulk_disposal_cost"]
    effective = value - unsold_haircut
    risk = effective * s["risk_allowance_untested"] if untested else 0.0
    fees = effective * fee_rate + fixed_fee
    repair = 0.0
    selling = fees + outbound + packaging + testing + repair + risk + disposal
    acq = acquisition(bid_basis)
    net = effective - selling - acq
    roi = net / acq if acq > 0 else None

    # ---- max bid: the highest bid that still clears BOTH the profit floor and the ROI floor
    target_profit = s["min_profit"]
    other_acq = ship_in + handling + transport
    by_profit = (effective - selling - other_acq - target_profit) / (1 + tax_rate)
    by_roi = ((effective - selling) / (1 + s["min_roi"]) - other_acq) / (1 + tax_rate)
    max_bid = min(by_profit, by_roi)
    max_bid_hi = (effective - selling - other_acq - s["high_profit"]) / (1 + tax_rate)
    result.update({
        "resale_value": round(value, 2), "effective_resale": round(effective, 2),
        "acquisition_cost": round(acq, 2), "selling_costs": round(selling, 2),
        "net_profit": round(net, 2), "roi": round(roi, 3) if roi is not None else None,
        "max_bid": _floor_bid(max_bid), "max_bid_for_high": _floor_bid(max_bid_hi),
        "as_is_net_profit": None,
    })
    median = (valuation or {}).get("median")
    if median and (valuation or {}).get("evidence_type") == "sold":
        target = median * (1 - s["personal_discount_target"])
        result["personal_max_bid"] = _floor_bid((target - other_acq) / (1 + tax_rate))
        result["market_median"] = median
    if untested and resale_untested_basis:
        as_is_eff = float(resale_untested_basis) * (1 - (s["bulk_unsold_fraction"] if bulk else 0))
        as_is_sell = as_is_eff * fee_rate + fixed_fee + outbound + packaging + disposal
        result["as_is_net_profit"] = round(as_is_eff - as_is_sell - acq, 2)
    result["lines"] = [
        {"label": BASIS_LABEL.get(basis, "Resale value"), "amount": round(value, 2)},
        *([{"label": f"Bulk lot: {int(s['bulk_unsold_fraction']*100)}% assumed not to sell", "amount": -round(unsold_haircut, 2)}] if bulk else []),
        {"label": f"Selling fees ({result['channel']})", "amount": -round(fees, 2)},
        {"label": "Outbound shipping", "amount": -round(outbound, 2)},
        {"label": "Packaging", "amount": -round(packaging, 2)},
        *([{"label": "Testing", "amount": -round(testing, 2)},
           {"label": f"Untested risk allowance ({int(s['risk_allowance_untested']*100)}%)", "amount": -round(risk, 2)}] if untested else []),
        *([{"label": "Disposal of unwanted items", "amount": -round(disposal, 2)}] if bulk else []),
        {"label": "Bid (next minimum)", "amount": -round(bid_basis, 2)},
        {"label": f"Tax ({tax_rate*100:.2f}%)", "amount": -round(bid_basis * tax_rate, 2)},
        {"label": f"Shipping in ({ship_note})", "amount": -round(ship_in, 2)},
        {"label": "Handling", "amount": -round(handling, 2)},
        *([{"label": "Pickup transport", "amount": -round(transport, 2)}] if pickup else []),
        {"label": "Estimated net profit", "amount": round(net, 2), "total": True},
    ]
    result["lines"] = [ln for ln in result["lines"] if ln.get("total") or abs(ln["amount"]) >= 0.005
                       or ln["label"].startswith("Bid")]
    return result


def _floor_bid(x: float) -> float | None:
    if x is None or math.isnan(x):
        return None
    if x <= 0:
        return 0.0
    return float(math.floor(x))


# ---------------------------------------------------------------- ranking
def resale_score(econ: dict[str, Any], valuation: dict[str, Any] | None, listing: dict[str, Any],
                 hours_left: float | None) -> float:
    net = econ.get("net_profit") or 0
    roi = econ.get("roi") or 0
    conf = {"high": 1.0, "medium": 0.75, "low": 0.45, "manual_research": 0.2}.get((valuation or {}).get("confidence"), 0.2)
    liq = {"fast": 1.0, "steady": 0.8, "slow": 0.55}.get((valuation or {}).get("liquidity"), 0.6)
    urgency = 1.0 if hours_left is not None and 0 < hours_left <= 3 else 0.85 if hours_left is not None and hours_left <= 24 else 0.7
    local = 1.15 if listing.get("is_local") else 1.0
    bulk = 1.05 if econ.get("bulk") and listing.get("is_local") else 1.0
    risk = 0.85 if econ.get("untested") else 1.0
    base = max(net, 0) * conf * liq * urgency * local * bulk * risk
    return round(base + max(min(roi, 3), 0) * 20, 2)


def personal_score(match_priority: int, valuation: dict[str, Any] | None, listing: dict[str, Any],
                   hours_left: float | None, alert_always: bool) -> float:
    relevance = max(1, 8 - match_priority) * 10
    rarity = 15 if alert_always else 0
    price = float(listing.get("current_price") or 0)
    discount = 0.0
    mv = (valuation or {}).get("median")
    if mv and mv > 0:
        discount = max(0.0, (mv - price) / mv)
    afford = 10 if price < 50 else 6 if price < 150 else 3 if price < 400 else 0
    urgency = 8 if hours_left is not None and 0 < hours_left <= 6 else 3 if hours_left is not None and hours_left <= 48 else 0
    return round(relevance + rarity + discount * 40 + afford + urgency, 2)
