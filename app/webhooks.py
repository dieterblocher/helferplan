"""Webhooks: bei jedem Ein-/Austragen ein JSON per POST an alle passenden Webhooks.

- Welche: aktive Webhooks mit „alle Events“ oder dem Event in ihrer Auswahl.
  Zusätzlich WEBHOOK_URL aus der Umgebung (falls gesetzt, ohne Protokoll).
- Mit Geheimnis: Header  X-Helferplan-Signature: sha256=<HMAC-SHA256 des Bodys>
- Jeder Aufruf landet im Zustell-Protokoll (die letzten KEEP pro Webhook).
- Nie Handynummern im Payload.
"""
import hashlib
import hmac
import json
import time

import httpx

from . import branding, config, models
from .util import log

KEEP = 100
TIMEOUT = 5


def _post(url: str, payload: dict, secret: str = "") -> tuple[int | None, str, int]:
    body = json.dumps(payload, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "helferplan-webhook"}
    if secret:
        headers["X-Helferplan-Signature"] = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    t0 = time.monotonic()
    try:
        r = httpx.post(url, content=body, headers=headers, timeout=TIMEOUT)
        ms = int((time.monotonic() - t0) * 1000)
        if r.status_code >= 400:
            return r.status_code, f"HTTP {r.status_code}: {r.text[:200]}", ms
        return r.status_code, "", ms
    except Exception as e:  # noqa: BLE001
        return None, str(e)[:500] or e.__class__.__name__, int((time.monotonic() - t0) * 1000)


def deliver(db, hook: models.Webhook, payload: dict) -> models.WebhookDelivery:
    code, err, ms = _post(hook.url, payload, hook.secret)
    if err:
        log.warning("Webhook %s fehlgeschlagen: %s", hook.name or hook.url, err)
    summary = " · ".join(str(payload.get(k)) for k in ("event", "area", "time", "name") if payload.get(k))
    d = models.WebhookDelivery(webhook_id=hook.id, action=payload.get("action", ""), summary=summary[:300],
                               status_code=code, ok=not err, error=err, duration_ms=ms)
    db.add(d)
    db.flush()
    old = (db.query(models.WebhookDelivery.id).filter_by(webhook_id=hook.id)
           .order_by(models.WebhookDelivery.id.desc()).offset(KEEP).all())
    if old:
        db.query(models.WebhookDelivery).filter(models.WebhookDelivery.id.in_([o.id for o in old])).delete(
            synchronize_session=False)
    db.commit()
    return d


def dispatch(event_id: int, payload: dict) -> None:
    """Als Hintergrund-Task aufrufen: eigene DB-Sitzung."""
    with models.SessionLocal() as db:
        for hook in db.query(models.Webhook).filter_by(active=True).all():
            if hook.applies_to(event_id):
                deliver(db, hook, payload)
    if config.WEBHOOK_URL:
        _, err, _ = _post(config.WEBHOOK_URL, payload)
        if err:
            log.warning("Webhook WEBHOOK_URL fehlgeschlagen: %s", err)


def test_payload(actor_label: str) -> dict:
    return {"action": "test", "event": branding.get()['title'], "event_url": config.BASE_URL, "area": "Test",
            "date": None, "day": "", "time": "", "label": "", "name": actor_label, "item": "",
            "taken": 0, "slots": 0}
