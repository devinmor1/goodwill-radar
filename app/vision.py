"""Stage 2: look at the actual listing photo with a local vision model (Ollama on the 4080), with an optional
OpenAI-compatible external fallback for hard, potentially valuable items.

The model only identifies and describes. It never sets prices: valuation and profit are deterministic code.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx

from . import db, settings
from .timeutil import iso, utcnow

PROMPT = """You are inspecting a ShopGoodwill auction photo to identify exactly what is being sold.
Listing title: "{title}"
Category: "{category}"

Look only at what the photo actually shows. Do not guess beyond the evidence. Return ONLY JSON with these keys:
{{
 "identified_product": "best exact identification (brand + model / album + artist / edition) or 'unknown'",
 "brand": "...", "model": "...",
 "items_found": ["for lots/collections: each individual item you can identify, e.g. 'Technics SL-1200MK2', 'A Tribe Called Quest - Midnight Marauders LP'"],
 "visible_text": ["model numbers, catalog numbers, labels, matrix text you can read"],
 "observations": "short factual description of what is visible",
 "condition": "new | like new | used-good | used-worn | damaged | unknown",
 "untested_or_parts": true/false (true if it looks untested, for parts, or the title says so),
 "missing_components": ["..."],
 "risks": ["authenticity concerns, reproduction/repress indicators, damage, missing parts"],
 "alternatives": ["other plausible identifications"],
 "confidence": 0.0-1.0,
 "needs_more_photos": true/false
}}
Rules: For records, an album cover alone does not prove an original pressing; say so in risks. For sneakers and
sunglasses never claim authentication from a photo. If the photo is too small or unclear, lower confidence."""


def _parse_json(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        cleaned = re.sub(r",\s*([}\]])", r"\1", m.group(0))
        try:
            return json.loads(cleaned)
        except ValueError:
            return None


def ollama_status() -> dict[str, Any]:
    url = settings.get("ollama_url").rstrip("/")
    proxy = settings.get("ollama_proxy") or None
    try:
        with httpx.Client(timeout=8, proxy=proxy) as c:
            r = c.get(url + "/api/tags")
            models = [m.get("name") for m in r.json().get("models", [])]
        want = settings.get("ollama_model")
        return {"reachable": True, "models": models, "model_installed": any(m.startswith(want) for m in models)}
    except Exception as e:  # noqa: BLE001
        return {"reachable": False, "error": f"{e.__class__.__name__}: {str(e)[:120]}"}


def _ollama(image_b64: str, prompt: str) -> tuple[dict[str, Any] | None, str]:
    url = settings.get("ollama_url").rstrip("/") + "/api/chat"
    proxy = settings.get("ollama_proxy") or None
    models = [settings.get("ollama_model")]
    fb = settings.get("ollama_fallback_model")
    if fb and fb not in models:
        models.append(fb)
    last: Exception | None = None
    with httpx.Client(timeout=180, proxy=proxy) as c:
        for model in models:
            payload = {"model": model, "stream": False, "format": "json", "options": {"temperature": 0.1},
                       "messages": [{"role": "user", "content": prompt, "images": [image_b64]}]}
            r = c.post(url, json=payload)
            if r.status_code == 404:          # that model isn't pulled on the desktop: try the next one
                last = httpx.HTTPStatusError("model not found", request=r.request, response=r)
                continue
            r.raise_for_status()
            txt = r.json().get("message", {}).get("content", "")
            return _parse_json(txt), f"ollama:{model}"
    raise last or RuntimeError("no local model")


def _external(image_b64: str, prompt: str) -> tuple[dict[str, Any] | None, str]:
    key = settings.secret("EXTERNAL_AI_API_KEY") or settings.secret("GEMINI_API_KEY")
    model = settings.get("external_ai_model")
    if not (settings.get("external_ai_enabled") and key and model):
        raise RuntimeError("external AI not configured")
    spent = float(settings.get("x_external_ai_spent_month", 0) or 0)
    if spent >= float(settings.get("external_ai_monthly_budget_usd")):
        raise RuntimeError("external AI monthly budget used")
    base = settings.get("external_ai_base_url").rstrip("/")
    payload = {"model": model, "temperature": 0.1, "messages": [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}}]}]}
    with httpx.Client(timeout=120) as c:
        r = c.post(base + "/chat/completions", json=payload, headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        data = r.json()
    # rough cost tracking (per-call estimate so the monthly cap is respected)
    settings.put("x_external_ai_spent_month", spent + 0.01)
    return _parse_json(data["choices"][0]["message"]["content"]), f"external:{model}"


def analyze_image(listing: dict[str, Any], image_path: str, escalate: bool = False) -> dict[str, Any]:
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    prompt = PROMPT.format(title=listing.get("title", ""), category=listing.get("cat_full") or "")
    result, used, err = None, None, None
    if not escalate:
        try:
            result, used = _ollama(b64, prompt)
        except Exception as e:  # noqa: BLE001
            err = f"local model unavailable: {e.__class__.__name__}"
    unsure = result is not None and (
        float(result.get("confidence") or 0) < float(settings.get("vision_second_opinion_below"))
        or str(result.get("identified_product") or "unknown").strip().lower() in ("", "unknown"))
    if (result is None or unsure or escalate) and (escalate or settings.get("external_ai_enabled")):
        try:
            second, used2 = _external(b64, prompt)
            # keep the more confident read
            if second and (result is None or float(second.get("confidence") or 0) >= float(result.get("confidence") or 0)):
                result, used = second, used2 + (" (second opinion)" if unsure and not escalate else "")
        except Exception as e:  # noqa: BLE001
            err = (err + "; " if err else "") + f"external: {str(e)[:80]}"
    if result is None:
        return {"ok": False, "error": err or "no result"}
    result["ok"] = True
    result["model_used"] = used
    return result


def save_analysis(listing_id: int, res: dict[str, Any], image_hash: str | None) -> None:
    if not res.get("ok"):
        db.ex("""INSERT INTO analyses(listing_id, visual_status, updated_at) VALUES(?,?,?)
                 ON CONFLICT(listing_id) DO UPDATE SET visual_status=excluded.visual_status, updated_at=excluded.updated_at""",
              (listing_id, "not_visually_verified", iso(utcnow())))
        return
    conf = res.get("confidence")
    try:
        conf = max(0.0, min(1.0, float(conf)))
    except (TypeError, ValueError):
        conf = None
    db.ex("""INSERT INTO analyses(listing_id, identified_product, brand, model, observations, items_found, confidence,
             alternatives, condition, risks, needs_more_photos, untested, visual_verified, visual_status, model_used,
             image_hash, updated_at)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,'done',?,?,?)
             ON CONFLICT(listing_id) DO UPDATE SET identified_product=excluded.identified_product, brand=excluded.brand,
             model=excluded.model, observations=excluded.observations, items_found=excluded.items_found,
             confidence=excluded.confidence, alternatives=excluded.alternatives, condition=excluded.condition,
             risks=excluded.risks, needs_more_photos=excluded.needs_more_photos, untested=excluded.untested,
             visual_verified=1, visual_status='done', model_used=excluded.model_used, image_hash=excluded.image_hash,
             updated_at=excluded.updated_at""",
          (listing_id, res.get("identified_product"), res.get("brand"), res.get("model"),
           (res.get("observations") or "") + (("\nVisible text: " + ", ".join(res["visible_text"])) if res.get("visible_text") else ""),
           db.jdump(res.get("items_found") or []), conf, db.jdump(res.get("alternatives") or []),
           res.get("condition"), db.jdump((res.get("risks") or []) + [f"Missing: {m}" for m in res.get("missing_components") or []]),
           1 if res.get("needs_more_photos") else 0, 1 if res.get("untested_or_parts") else 0,
           res.get("model_used"), image_hash, iso(utcnow())))


def pull_model() -> dict[str, Any]:
    """Ask Ollama on the desktop to download the configured vision model (runs in the background there)."""
    url = settings.get("ollama_url").rstrip("/") + "/api/pull"
    proxy = settings.get("ollama_proxy") or None
    try:
        with httpx.Client(timeout=httpx.Timeout(20, read=3600), proxy=proxy) as c:
            with c.stream("POST", url, json={"model": settings.get("ollama_model"), "stream": True}) as r:
                last = ""
                for line in r.iter_lines():
                    last = line
                return {"ok": r.status_code == 200, "last": last[-200:]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{e.__class__.__name__}: {str(e)[:120]}"}
