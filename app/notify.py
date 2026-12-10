"""Notifications: Web Push (installed iPhone/desktop PWA) and optional email. No Telegram.

Dedupe: each alert has a fingerprint (kind + listing + material state). The same fingerprint is never sent twice.
"""
from __future__ import annotations

import json
import os
import smtplib
from email.message import EmailMessage
from typing import Any

from . import db, settings
from .timeutil import iso, to_pacific, utcnow

VAPID_FILE = os.path.join(db.DATA_DIR, "vapid.json")


def vapid_keys() -> dict[str, str]:
    """Generate once, keep forever (changing them would invalidate every phone's subscription)."""
    if os.path.exists(VAPID_FILE):
        with open(VAPID_FILE) as f:
            return json.load(f)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    import base64

    key = ec.generate_private_key(ec.SECP256R1())
    priv_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    pub_b64 = base64.urlsafe_b64encode(pub).decode().rstrip("=")
    data = {"private_pem": priv_pem, "public_key": pub_b64}
    os.makedirs(db.DATA_DIR, exist_ok=True)
    with open(VAPID_FILE, "w") as f:
        json.dump(data, f)
    os.chmod(VAPID_FILE, 0o600)
    return data


def _quiet_now() -> bool:
    qh = settings.get("quiet_hours_pacific") or []
    if len(qh) != 2:
        return False
    now = to_pacific(utcnow()).strftime("%H:%M")
    start, end = qh
    return (start <= now or now < end) if start > end else (start <= now < end)


def already_sent(fingerprint: str) -> bool:
    return db.q1("SELECT 1 FROM notifications WHERE fingerprint=?", (fingerprint,)) is not None


def send(kind: str, title: str, body: str, *, listing_id: int | None = None, url: str = "/",
         image: str | None = None, fingerprint: str, urgent: bool = False) -> bool:
    """Returns True if newly sent. Quiet hours hold non-urgent alerts (they still show in the app feed)."""
    if already_sent(fingerprint):
        return False
    channels = []
    held = _quiet_now() and not urgent
    if not held and settings.get("push_enabled"):
        if _push_all({"title": title, "body": body, "url": url, "image": image, "tag": f"{kind}:{listing_id}"}):
            channels.append("push")
    if not held and settings.get("email_enabled"):
        if _email(title, body, url, image):
            channels.append("email")
    db.ex("INSERT OR IGNORE INTO notifications(listing_id,kind,fingerprint,title,body,url,channels,sent_at) "
          "VALUES(?,?,?,?,?,?,?,?)", (listing_id, kind, fingerprint, title, body, url,
                                       ",".join(channels) or ("held-quiet-hours" if held else "in-app"), iso(utcnow())))
    return True


def system_alert(title: str, body: str, fingerprint: str) -> None:
    send("system", title, body, url="/#/system", fingerprint=fingerprint, urgent=True)


def _push_all(payload: dict[str, Any]) -> bool:
    subs = db.q("SELECT endpoint, keys FROM push_subscriptions WHERE failures < 5")
    if not subs:
        return False
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        return False
    keys = vapid_keys()
    base = settings.secret("PUBLIC_BASE_URL", "")
    if payload.get("url", "").startswith("/") and base:
        payload["url"] = base.rstrip("/") + payload["url"]
    sub_claim = settings.secret("VAPID_SUBJECT") or (base if base.startswith("https://") else "mailto:radar@localhost.localdomain")
    ok_any = False
    for s in subs:
        try:
            webpush(subscription_info={"endpoint": s["endpoint"], "keys": db.jload(s["keys"], {})},
                    data=json.dumps(payload), vapid_private_key=_pem_path(keys), vapid_claims={"sub": sub_claim},
                    ttl=3600)
            db.ex("UPDATE push_subscriptions SET last_ok=?, failures=0 WHERE endpoint=?", (iso(utcnow()), s["endpoint"]))
            ok_any = True
        except WebPushException as e:  # noqa: PERF203
            gone = getattr(getattr(e, "response", None), "status_code", 0) in (404, 410)
            db.ex("UPDATE push_subscriptions SET failures=failures+? WHERE endpoint=?", (5 if gone else 1, s["endpoint"]))
        except Exception:  # noqa: BLE001
            db.ex("UPDATE push_subscriptions SET failures=failures+1 WHERE endpoint=?", (s["endpoint"],))
    return ok_any


def _pem_path(keys: dict[str, str]) -> str:
    p = os.path.join(db.DATA_DIR, "vapid_private.pem")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(keys["private_pem"])
        os.chmod(p, 0o600)
    return p


def _email(title: str, body: str, url: str, image: str | None) -> bool:
    host = settings.secret("SMTP_HOST", "smtp.gmail.com")
    user = settings.secret("SMTP_USER")
    pw = settings.secret("SMTP_PASSWORD")
    to = settings.get("email_to") or user
    if not (user and pw and to):
        return False
    base = settings.secret("PUBLIC_BASE_URL", "")
    link = (base.rstrip("/") + url) if url.startswith("/") and base else url
    msg = EmailMessage()
    msg["Subject"] = f"Goodwill Radar: {title}"
    msg["From"] = user
    msg["To"] = to
    msg.set_content(f"{body}\n\n{link}")
    img = f'<img src="{image}" style="max-width:280px;border-radius:8px"><br>' if image else ""
    msg.add_alternative(f"""<div style="font-family:Aptos,Segoe UI,Arial,sans-serif;font-size:15px;line-height:1.45">
      <b>{title}</b><br>{img}<p>{body.replace(chr(10), '<br>')}</p>
      <p><a href="{link}">Open in Goodwill Radar</a></p></div>""", subtype="html")
    try:
        with smtplib.SMTP(host, int(settings.secret("SMTP_PORT", "587")), timeout=30) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(msg)
        return True
    except Exception:  # noqa: BLE001
        return False


def subscribe(sub: dict[str, Any], ua: str = "") -> None:
    db.ex("INSERT OR REPLACE INTO push_subscriptions(endpoint,keys,user_agent,created_at,failures) VALUES(?,?,?,?,0)",
          (sub["endpoint"], db.jdump(sub.get("keys", {})), ua[:200], iso(utcnow())))
