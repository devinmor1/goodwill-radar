"""Resale valuation: what could this exact ShopGoodwill item realistically sell for today?

Evidence sources, in order of trust:
  1. manual sold comps you paste in (always wins)
  2. SoldComps API: completed eBay sales (sold only; Best Offer prices hydrated or excluded)
  3. eBay Marketplace Insights API: only if eBay ever approves the app (limited release)
  4. Discogs: marketplace asking prices for records. Labeled ASKING, never treated as sold.
Nothing here invents prices, dates or links. With no evidence the item is marked "manual research".
"""
from __future__ import annotations

import hashlib
import json
import re
import statistics
from datetime import date, timedelta
from typing import Any

import httpx

from . import db, settings
from .timeutil import iso, parse_iso, utcnow

STOPWORDS = {
    "lot", "of", "the", "and", "with", "w/", "untested", "tested", "works", "working", "vintage", "nice", "great",
    "rare", "used", "new", "for", "parts", "a", "in", "as", "is", "read", "see", "pics", "photos", "description",
    "&", "-", "/", "box", "please", "condition", "good", "only", "item", "items", "set", "bundle",
}


def build_query(listing: dict[str, Any], analysis: dict[str, Any] | None) -> str:
    """Prefer the vision model's exact identification; fall back to a cleaned title."""
    if analysis and analysis.get("identified_product") and (analysis.get("confidence") or 0) >= 0.55 \
            and str(analysis["identified_product"]).lower() not in ("unknown", "n/a", ""):
        q = str(analysis["identified_product"])
    else:
        q = listing.get("title", "")
    q = re.sub(r"[\(\)\[\]\{\}\"!*#~|]", " ", q)
    q = re.sub(r"\b\d+(\.\d+)?\s?(lbs?|oz|in|inch|inches)\b", " ", q, flags=re.I)
    words = [w for w in q.split() if w.lower() not in STOPWORDS]
    return " ".join(words[:9]).strip()


def _key(source: str, query: str) -> str:
    return source + ":" + hashlib.sha1(query.lower().encode()).hexdigest()


def _cache_get(source: str, query: str) -> list[dict[str, Any]] | None:
    row = db.q1("SELECT payload, fetched_at FROM comp_cache WHERE key=?", (_key(source, query),))
    if not row:
        return None
    age = (utcnow() - parse_iso(row["fetched_at"])).days
    if age > int(settings.get("comp_cache_days")):
        return None
    return db.jload(row["payload"], [])


def _cache_put(source: str, query: str, comps: list[dict[str, Any]]) -> None:
    db.ex("INSERT OR REPLACE INTO comp_cache(key,source,payload,fetched_at) VALUES(?,?,?,?)",
          (_key(source, query), source, db.jdump(comps), iso(utcnow())))


# ---------------------------------------------------------------- providers
def soldcomps_usage() -> dict[str, Any]:
    month = utcnow().strftime("%Y-%m")
    used = int(settings.get(f"x_soldcomps_{month}", 0) or 0)
    return {"month": month, "used": used, "cap": int(settings.get("soldcomps_monthly_request_cap"))}


def fetch_soldcomps(query: str) -> list[dict[str, Any]] | None:
    key = settings.secret("SOLDCOMPS_API_KEY")
    if not key or not settings.get("soldcomps_enabled"):
        return None
    cached = _cache_get("soldcomps", query)
    if cached is not None:
        return cached
    u = soldcomps_usage()
    if u["used"] >= u["cap"]:
        return None
    sold_after = (date.today() - timedelta(days=max(settings.get("comp_windows_days")))).isoformat()
    params = {"keyword": query, "count": 60, "sold": "true", "soldAfter": sold_after, "ebaySite": "ebay.com",
              "hydrateBoa": "true" if settings.get("soldcomps_hydrate_best_offer") else "false"}
    settings.put(f"x_soldcomps_{u['month']}", u["used"] + 1)
    with httpx.Client(timeout=45) as c:
        r = c.get("https://api.sold-comps.com/v1/scrape", params=params, headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        return None
    data = r.json()
    items = data.get("items") or data.get("results") or []
    comps = []
    for it in items:
        try:
            price = float(it.get("soldPrice"))
        except (TypeError, ValueError):
            continue
        boa = bool(it.get("bestOfferAccepted"))
        hydrated = bool(it.get("bestOfferHydrated") or it.get("acceptedOfferPrice"))
        if it.get("acceptedOfferPrice"):
            try:
                price = float(it["acceptedOfferPrice"])
            except (TypeError, ValueError):
                pass
        comps.append({
            "title": it.get("title"), "price": price, "date": it.get("endedAt"), "url": it.get("url"),
            "condition": it.get("condition"), "shipping": _f(it.get("shippingPrice")),
            "best_offer": boa, "best_offer_unknown": boa and not hydrated,
            "evidence": "sold", "source": "eBay sold (SoldComps)",
        })
    _cache_put("soldcomps", query, comps)
    return comps


def fetch_ebay_marketplace_insights(query: str) -> list[dict[str, Any]] | None:
    """Only works if eBay approves the app for the limited-release Marketplace Insights API."""
    token = settings.secret("EBAY_MI_OAUTH_TOKEN")
    if not token:
        return None
    cached = _cache_get("ebay_mi", query)
    if cached is not None:
        return cached
    with httpx.Client(timeout=30) as c:
        r = c.get("https://api.ebay.com/buy/marketplace_insights/v1_beta/item_sales/search",
                  params={"q": query, "limit": 50}, headers={"Authorization": f"Bearer {token}",
                                                             "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
    if r.status_code != 200:
        return None
    comps = []
    for it in r.json().get("itemSales", []):
        try:
            price = float(it["lastSoldPrice"]["value"])
        except (KeyError, TypeError, ValueError):
            continue
        comps.append({"title": it.get("title"), "price": price, "date": (it.get("lastSoldDate") or "")[:10],
                      "url": it.get("itemWebUrl"), "condition": it.get("condition"), "evidence": "sold",
                      "best_offer": False, "best_offer_unknown": False, "source": "eBay sold (Marketplace Insights)"})
    _cache_put("ebay_mi", query, comps)
    return comps


def fetch_discogs(query: str) -> list[dict[str, Any]] | None:
    """Discogs has no sold-history API; marketplace stats are ASKING prices and are labeled that way."""
    token = settings.secret("DISCOGS_TOKEN")
    if not token or not settings.get("discogs_enabled"):
        return None
    cached = _cache_get("discogs", query)
    if cached is not None:
        return cached
    headers = {"Authorization": f"Discogs token={token}", "User-Agent": "GoodwillRadar/1.0"}
    comps = []
    with httpx.Client(timeout=30, headers=headers) as c:
        r = c.get("https://api.discogs.com/database/search", params={"q": query, "type": "release", "per_page": 3})
        if r.status_code != 200:
            return None
        for res in r.json().get("results", [])[:3]:
            rid = res.get("id")
            s = c.get(f"https://api.discogs.com/marketplace/stats/{rid}", params={"curr_abbr": "USD"})
            if s.status_code != 200:
                continue
            st = s.json()
            low = (st.get("lowest_price") or {}).get("value")
            if low is None:
                continue
            comps.append({"title": res.get("title"), "price": float(low), "date": None,
                          "url": "https://www.discogs.com" + (res.get("uri") or ""), "evidence": "asking",
                          "note": f"lowest Discogs asking price; {st.get('num_for_sale', 0)} for sale",
                          "catno": res.get("catno"), "source": "Discogs asking (lowest)"})
    _cache_put("discogs", query, comps)
    return comps


_ebay_token: dict[str, Any] = {}


def _ebay_app_token() -> str | None:
    cid, sec = settings.secret("EBAY_CLIENT_ID"), settings.secret("EBAY_CLIENT_SECRET")
    if not (cid and sec):
        return None
    if _ebay_token.get("exp", 0) > utcnow().timestamp() + 60:
        return _ebay_token["tok"]
    import base64
    basic = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    with httpx.Client(timeout=20) as c:
        r = c.post("https://api.ebay.com/identity/v1/oauth2/token",
                   headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
                   data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"})
    if r.status_code != 200:
        return None
    j = r.json()
    _ebay_token.update(tok=j["access_token"], exp=utcnow().timestamp() + int(j.get("expires_in", 7200)))
    return _ebay_token["tok"]


def fetch_ebay_browse(query: str) -> list[dict[str, Any]] | None:
    """eBay's free official Browse API. ACTIVE listings only, so these are ASKING prices, never sales."""
    if not settings.get("ebay_browse_enabled"):
        return None
    cached = _cache_get("ebay_browse", query)
    if cached is not None:
        return cached
    tok = _ebay_app_token()
    if not tok:
        return None
    with httpx.Client(timeout=25) as c:
        r = c.get("https://api.ebay.com/buy/browse/v1/item_summary/search",
                  params={"q": query, "limit": 50, "filter": "buyingOptions:{FIXED_PRICE},deliveryCountry:US"},
                  headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
    if r.status_code != 200:
        return None
    comps = []
    for it in r.json().get("itemSummaries", []) or []:
        try:
            price = float(it["price"]["value"])
        except (KeyError, TypeError, ValueError):
            continue
        ship = None
        for so in it.get("shippingOptions", []) or []:
            try:
                ship = float(so["shippingCost"]["value"])
                break
            except (KeyError, TypeError, ValueError):
                pass
        comps.append({"title": it.get("title"), "price": price, "date": None, "url": it.get("itemWebUrl"),
                      "condition": it.get("condition"), "shipping": ship, "evidence": "asking",
                      "source": "eBay active listing (asking)"})
    _cache_put("ebay_browse", query, comps)
    return comps


def ebay_sold_url(query: str) -> str:
    from urllib.parse import quote_plus
    return f"https://www.ebay.com/sch/i.html?_nkw={quote_plus(query)}&LH_Sold=1&LH_Complete=1&_sop=13"


AI_PROMPT = """You are an experienced eBay reseller. Estimate what this exact item realistically SELLS for on eBay
today (completed sale price, not asking price), in the condition described. Be conservative and specific.

Item: {item}
Listing title: {title}
Condition notes: {cond}
Untested / as-is: {untested}
{asking}
Rules: asking prices usually run 15-35% above actual sold prices. If the item is a lot/collection, value the lot as a
whole assuming some pieces won't sell. If you genuinely can't tell what it is, say so with low confidence.
Return ONLY JSON: {{"low": number, "likely": number, "high": number, "confidence": "low|medium|high",
"reasoning": "one or two short sentences on what drives the price"}}"""


def ai_estimate(listing: dict[str, Any], analysis: dict[str, Any] | None, asking: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Ballpark from a local model. Labeled AI estimate everywhere; never presented as a sale."""
    if not settings.get("ai_estimate_enabled"):
        return None
    item = (analysis or {}).get("identified_product") or listing.get("title")
    ask_txt = ""
    if asking:
        ps = sorted(c["price"] for c in asking)[:15]
        ask_txt = "Current eBay asking prices for similar listings: " + ", ".join(f"${p:.0f}" for p in ps)
    prompt = AI_PROMPT.format(item=item, title=listing.get("title"), cond=(analysis or {}).get("condition") or "unknown",
                              untested="yes" if (analysis or {}).get("untested") or re.search(
                                  r"untested|as[\s\-]is|for parts", listing.get("title", ""), re.I) else "no", asking=ask_txt)
    url = settings.get("ollama_url").rstrip("/") + "/api/chat"
    j = None
    model = None
    errors = []
    for model, use_format in ((settings.get("ai_estimate_model"), False), (settings.get("ollama_model"), True)):
        if not model:
            continue
        body = {"model": model, "stream": False, "options": {"temperature": 0.2},
                "messages": [{"role": "user", "content": prompt}]}
        if use_format:
            body["format"] = "json"
        else:
            body["think"] = "low"
        try:
            with httpx.Client(timeout=240, proxy=settings.get("ollama_proxy") or None) as c:
                r = c.post(url, json=body)
                if r.status_code == 400 and "think" in body:
                    body.pop("think")
                    r = c.post(url, json=body)
                r.raise_for_status()
                txt = r.json().get("message", {}).get("content", "") or ""
        except Exception as e:  # noqa: BLE001
            errors.append(f"{model}: {e.__class__.__name__}")
            continue
        m = re.search(r"\{[^{}]*\}", txt, re.S)
        if not m:
            errors.append(f"{model}: no JSON")
            continue
        try:
            j = json.loads(m.group(0))
            low, likely, high = float(j["low"]), float(j["likely"]), float(j["high"])
            break
        except (ValueError, KeyError, TypeError):
            errors.append(f"{model}: bad JSON")
            j = None
    if j is None:
        db.ex("INSERT INTO audit_log(ts,actor,action,listing_id,detail) VALUES(?,?,?,?,?)",
              (iso(utcnow()), "valuation", "ai_estimate_failed", listing.get("id"), "; ".join(errors)[:300]))
        return None
    if not (0 < low <= likely <= high) or high > 100000:
        return None
    return {"low": round(low, 2), "likely": round(likely, 2), "high": round(high, 2),
            "confidence": str(j.get("confidence", "low")), "reasoning": str(j.get("reasoning", ""))[:400],
            "model": model}


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- relevance + stats
def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in STOPWORDS and len(w) > 1}


def relevant(comps: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Drop comps that are not the same product: require most query tokens, and every model-number-like token."""
    q = _tokens(query)
    model_tokens = {t for t in q if re.search(r"\d", t) and re.search(r"[a-z]", t)}
    out = []
    for c in comps:
        t = _tokens(c.get("title") or "")
        if model_tokens and not model_tokens <= t:
            continue
        overlap = len(q & t) / max(1, len(q))
        if overlap >= 0.5 or c.get("manual"):
            c = dict(c)
            c["match_score"] = round(overlap, 2)
            out.append(c)
    return out


def summarize(comps: list[dict[str, Any]], is_untested: bool = False) -> dict[str, Any]:
    sold = [c for c in comps if c.get("evidence") == "sold" and not c.get("best_offer_unknown")]
    asking = [c for c in comps if c.get("evidence") == "asking"]
    boa_unknown = [c for c in comps if c.get("best_offer_unknown")]
    windows = settings.get("comp_windows_days")
    today = date.today()
    chosen, window = [], None
    for w in windows:
        cutoff = today - timedelta(days=w)
        inwin = [c for c in sold if c.get("date") and _d(c["date"]) and _d(c["date"]) >= cutoff]
        if len(inwin) >= 3 or (w == windows[-1] and inwin):
            chosen, window = inwin, w
            break
    if not chosen and sold:
        chosen, window = sold, None
    out: dict[str, Any] = {"n": len(chosen), "window_days": window, "boa_excluded": len(boa_unknown),
                           "asking_n": len(asking)}
    if chosen:
        prices = sorted(c["price"] for c in chosen)
        # outlier fence (IQR) when we have enough data
        if len(prices) >= 5:
            q1, q3 = _pct(prices, 25), _pct(prices, 75)
            iqr = q3 - q1
            lo_f, hi_f = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            kept = [c for c in chosen if lo_f <= c["price"] <= hi_f]
            out["outliers_removed"] = len(chosen) - len(kept)
            chosen = kept or chosen
            prices = sorted(c["price"] for c in chosen)
        recent = max(chosen, key=lambda c: _d(c.get("date")) or date.min)
        med = statistics.median(prices)
        out.update({
            "most_recent_price": recent["price"], "most_recent_date": recent.get("date"),
            "most_recent_url": recent.get("url"),
            "median": round(med, 2), "mean": round(statistics.fmean(prices), 2),
            "low": prices[0], "high": prices[-1],
        })
        # conservative: lower quartile for 4+ comps, else 85% of the lower of median and most-recent
        cons = _pct(prices, 25) if len(prices) >= 4 else 0.85 * min(med, recent["price"])
        # if the most recent sale is an outlier (far from median) don't let it lift the estimate
        out["most_recent_outlier"] = abs(recent["price"] - med) > 0.4 * med
        out["conservative_value"] = round(cons, 2)
        out["evidence_type"] = "sold"
        n = len(prices)
        out["confidence"] = "high" if n >= 6 and (window or 999) <= 90 else "medium" if n >= 3 else "low"
        per_month = n / max(1, (window or 365) / 30)
        out["liquidity"] = "fast" if per_month >= 8 else "steady" if per_month >= 2 else "slow"
        out["method_note"] = (f"{n} verified eBay sales" + (f" in the last {window} days" if window else "") +
                              ("; Best Offer sales with unknown accepted price excluded" if boa_unknown else "") +
                              "; conservative = " + ("lower quartile" if n >= 4 else "85% of min(median, most recent)"))
    elif asking:
        prices = sorted(c["price"] for c in asking)
        med = statistics.median(prices)
        f = float(settings.get("asking_to_sold_factor"))
        cons = min(med * f, prices[0])
        out.update({"median": round(med, 2), "low": prices[0], "high": prices[-1], "mean": round(statistics.fmean(prices), 2),
                    "conservative_value": round(cons, 2), "evidence_type": "asking",
                    "confidence": "medium" if len(prices) >= 8 else "low",
                    "liquidity": "steady" if len(prices) >= 15 else "unknown",
                    "method_note": f"No sold data. {len(prices)} similar eBay listings are ASKING a median ${med:.0f}; "
                                   f"value uses {int(f*100)}% of that (capped at the lowest ask). Tap 'eBay sold' to confirm."})
    else:
        out.update({"evidence_type": "none", "confidence": "manual_research", "conservative_value": None,
                    "method_note": "No reliable sold comparisons found. Needs manual research."})
    if is_untested and out.get("conservative_value"):
        out["as_is_value"] = round(out["conservative_value"] * 0.55, 2)
    return out


def _pct(xs: list[float], p: float) -> float:
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def _d(s: Any) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def choose_value_basis(summary: dict[str, Any], ai: dict[str, Any] | None, untested: bool) -> None:
    """The resale value the profit math runs on: the most recent eBay sold price, or the AI estimate.

    1. Real eBay sales exist: use the most recent sale. If that one sale is an outlier (more than 40% off the
       median of the other sales) and there is an AI estimate, use whichever of the two sits closer to the median.
    2. No sales but an AI estimate: use the AI's likely price.
    3. Neither: keep the asking-price fallback (or nothing).
    The stored value lands in conservative_value, which economics.compute already reads."""
    recent = _f(summary.get("most_recent_price"))
    likely = _f(ai.get("likely")) if ai else None
    med = _f(summary.get("median"))
    basis, value = None, None
    if summary.get("evidence_type") == "sold" and recent:
        basis, value = "recent_sold", recent
        if summary.get("most_recent_outlier") and likely and med and abs(likely - med) < abs(recent - med):
            basis, value = "ai_estimate", likely
    elif likely:
        basis, value = "ai_estimate", likely
        if summary.get("evidence_type") in ("none", "asking", None):
            summary.update({"evidence_type": "ai_estimate", "median": likely, "low": ai.get("low"), "high": ai.get("high"),
                            "confidence": summary.get("confidence") if summary.get("evidence_type") == "asking" else "low",
                            "liquidity": summary.get("liquidity") or "unknown"})
    if value is None:
        if summary.get("conservative_value"):
            summary["value_basis"] = "asking"
        return
    summary["value_basis"] = basis
    summary["conservative_value"] = round(value, 2)
    if basis == "recent_sold":
        when = f" on {summary['most_recent_date']}" if summary.get("most_recent_date") else ""
        summary["method_note"] = (f"Value = most recent eBay sale, ${value:.2f}{when}. "
                                  f"{summary.get('n', 0)} verified sales, median ${med or 0:.0f}.")
    else:
        why = (" The most recent sale looked like an outlier, so the AI estimate is used." if summary.get("evidence_type") == "sold"
               else " No eBay sales found.")
        summary["method_note"] = (f"Value = AI estimate, ${value:.2f} (range ${ai.get('low', 0):.0f} to ${ai.get('high', 0):.0f})."
                                  + why + " Tap 'eBay sold' to confirm.")
    if untested:
        summary["as_is_value"] = round(value * 0.55, 2)


# ---------------------------------------------------------------- entry point
def value_listing(listing: dict[str, Any], analysis: dict[str, Any] | None, *, allow_paid: bool = True,
                  is_vinyl: bool = False) -> dict[str, Any]:
    query = build_query(listing, analysis)
    comps: list[dict[str, Any]] = []
    sources = []
    manual = db.q("SELECT price, sold_date, source, url, note, evidence_type FROM manual_comps WHERE listing_id=?",
                  (listing["id"],))
    for m in manual:
        comps.append({"title": query, "price": m["price"], "date": m["sold_date"], "url": m["url"],
                      "evidence": m["evidence_type"] or "sold", "manual": True,
                      "source": m["source"] or "manual entry", "note": m["note"]})
    if manual:
        sources.append("manual")
    sold_found = any(c["evidence"] == "sold" for c in comps)
    if not sold_found and allow_paid:
        for name, fn in (("ebay_mi", fetch_ebay_marketplace_insights), ("soldcomps", fetch_soldcomps)):
            try:
                got = fn(query)
            except Exception:  # noqa: BLE001
                got = None
            if got:
                rel = relevant(got, query)
                if rel:
                    comps += rel
                    sources.append(name)
                    break
    if not any(c["evidence"] == "sold" for c in comps):
        try:
            got = fetch_ebay_browse(query)
        except Exception:  # noqa: BLE001
            got = None
        if got:
            rel = relevant(got, query)
            if rel:
                comps += rel
                sources.append("ebay_asking")
    if is_vinyl and not any(c["evidence"] == "sold" for c in comps):
        try:
            got = fetch_discogs(query)
        except Exception:  # noqa: BLE001
            got = None
        if got:
            comps += got
            sources.append("discogs")
    untested = bool(analysis and analysis.get("untested")) or bool(
        re.search(r"untested|as[\s\-]is|for parts|not working|repair", listing.get("title", ""), re.I))
    summary = summarize(comps, untested)
    ai = None
    if allow_paid and not listing.get("is_sample"):
        ai = ai_estimate(listing, analysis, [c for c in comps if c.get("evidence") == "asking"])
    if ai:
        summary.update({"ai_low": ai["low"], "ai_likely": ai["likely"], "ai_high": ai["high"],
                        "ai_note": f"{ai['reasoning']} ({ai['confidence']} confidence)", "ai_model": ai["model"]})
        if summary.get("evidence_type") == "none":
            v = round(ai["likely"] * float(settings.get("ai_estimate_haircut")), 2)
            summary.update({"evidence_type": "ai_estimate", "conservative_value": v, "median": ai["likely"],
                            "low": ai["low"], "high": ai["high"], "confidence": "low", "liquidity": "unknown",
                            "method_note": f"No sold or asking data. AI estimate ${ai['low']:.0f} to ${ai['high']:.0f} "
                                           f"(likely ${ai['likely']:.0f}); value uses {int(float(settings.get('ai_estimate_haircut'))*100)}% "
                                           f"of likely. Tap 'eBay sold' to confirm."})
            if untested:
                summary["as_is_value"] = round(v * 0.55, 2)
    choose_value_basis(summary, ai, untested)
    summary.update({"query": query, "source": "+".join(sources + (["ai"] if ai else [])) or "none", "comps": comps[:40],
                    "sold_search_url": ebay_sold_url(query)})
    return summary


def save_valuation(listing_id: int, v: dict[str, Any]) -> None:
    db.ex("""INSERT OR REPLACE INTO valuations(listing_id, query, source, evidence_type, comps, most_recent_price,
             most_recent_date, median, mean, low, high, n, window_days, conservative_value, as_is_value, liquidity,
             confidence, method_note, updated_at, ai_low, ai_likely, ai_high, ai_note, ai_model, sold_search_url)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (listing_id, v.get("query"), v.get("source"), v.get("evidence_type"), db.jdump(v.get("comps", [])),
           v.get("most_recent_price"), v.get("most_recent_date"), v.get("median"), v.get("mean"), v.get("low"),
           v.get("high"), v.get("n", 0), v.get("window_days"), v.get("conservative_value"), v.get("as_is_value"),
           v.get("liquidity"), v.get("confidence"), v.get("method_note"), iso(utcnow()), v.get("ai_low"),
           v.get("ai_likely"), v.get("ai_high"), v.get("ai_note"), v.get("ai_model"), v.get("sold_search_url")))
