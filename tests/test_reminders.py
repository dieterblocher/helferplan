"""Erinnerung am Vortag: wer wann erinnert wird, Mail, Webhook mit Handynummer, E-Mail-Feld."""
import datetime as dt
import json

import pytest

from app import models, reminders, util, webhooks
from .conftest import notfall

NOW = dt.datetime(2030, 5, 4, 18, 5)          # Samstagabend, Schichten am Sonntag
TOMORROW = NOW.date() + dt.timedelta(days=1)
BEFORE = NOW - dt.timedelta(days=3)


@pytest.fixture
def calls(monkeypatch):
    out = []

    class R:
        status_code, text = 200, "ok"

    def fake_post(url, content, headers, timeout):
        out.append((url, json.loads(content), headers))
        return R()
    monkeypatch.setattr(webhooks.httpx, "post", fake_post)
    return out


@pytest.fixture
def hook(db):
    h = models.Webhook(name="n8n", url="https://n8n.example.org/hook", secret="geheim", reminders=True)
    db.add(h)
    db.commit()
    yield h
    db.delete(h)
    db.commit()


def _event(make_event, db, **kw):
    ev = make_event(reminder=True, **kw)
    ev.areas[0].shifts[0].date = TOMORROW
    ev.areas[0].shifts[0].slots = 10
    db.commit()
    return ev


def _add(db, shift, name, created=BEFORE, **kw):
    su = models.Signup(shift=shift, name=name, created_at=created, **kw)
    db.add(su)
    db.commit()
    return su


def test_wer_erinnert_wird(make_event, db, calls, mails, hook):
    ev = _event(make_event, db)
    s = ev.areas[0].shifts[0]
    frueh = _add(db, s, "Max Mustermann", phone="0171 111")
    _add(db, s, "Erika Spät", created=NOW - dt.timedelta(minutes=2))   # nach 18:00 eingetragen
    andere = models.Shift(area=ev.areas[0], date=TOMORROW + dt.timedelta(days=1), slots=2)
    ohne_datum = models.Shift(area=ev.areas[0], date=None, slots=2)
    db.add_all([andere, ohne_datum])
    db.commit()
    _add(db, andere, "Übermorgen Person")
    _add(db, ohne_datum, "Vorab Person")

    assert reminders.run(NOW - dt.timedelta(minutes=10)) == 0           # 17:55: noch nicht
    assert reminders.run(NOW) == 1
    db.expire_all()
    assert db.get(models.Signup, frueh.id).reminded_at == NOW
    assert reminders.run(NOW + dt.timedelta(minutes=10)) == 0           # nur einmal

    mine = [c for c in calls if c[0] == hook.url]
    assert len(mine) == 1
    p = mine[0][1]
    assert p["action"] == "erinnerung" and p["name"] == "Max Mustermann" and p["phone"] == "0171 111"
    assert mine[0][2]["X-Helferplan-Signature"].startswith("sha256=")
    assert any("Erinnerung für morgen" in lg.detail for lg in db.get(models.Event, ev.id).logs)


def test_nur_wenn_eingeschaltet_und_oeffentlich(make_event, db, calls, mails, hook):
    aus = _event(make_event, db)
    aus.reminder = False
    entwurf = _event(make_event, db, status=models.DRAFT)
    db.commit()
    _add(db, aus.areas[0].shifts[0], "Max Mustermann")
    _add(db, entwurf.areas[0].shifts[0], "Max Mustermann")
    assert reminders.run(NOW) == 0


def test_uhrzeit_pro_event_und_nachholen(make_event, db, calls, mails, hook):
    ev = _event(make_event, db)
    ev.reminder_time = dt.time(20, 0)
    db.commit()
    _add(db, ev.areas[0].shifts[0], "Max Mustermann")
    assert reminders.run(NOW) == 0                                        # 18:05 < 20:00
    assert reminders.run(NOW.replace(hour=23, minute=50)) == 1            # Container war aus → nachgeholt


def test_mail_an_helfer(make_event, db, calls, mails, monkeypatch):
    monkeypatch.setattr(util, "mail_configured", lambda: True)
    ev = _event(make_event, db, contact="Orga, 0171 000", location="Sportplatz")
    _add(db, ev.areas[0].shifts[0], "Max Mustermann", email="max@example.org")
    _add(db, ev.areas[0].shifts[0], "Erika Mustermann")                 # ohne Mail: nichts, aber erledigt
    assert reminders.run(NOW) == 2
    assert len(mails) == 1
    to, subject, body = mails[0]
    assert to == "max@example.org" and "morgen" in subject
    assert "Hallo Max" in body and "Sportplatz" in body and "Orga, 0171 000" in body and ev.slug in body


def test_webhook_ohne_erinnerung_bekommt_keine(make_event, db, calls, mails):
    normal = models.Webhook(name="Gruppe", url="https://gruppe.example.org/", secret="x")
    db.add(normal)
    db.commit()
    try:
        ev = _event(make_event, db)
        _add(db, ev.areas[0].shifts[0], "Max Mustermann", phone="0171 111")
        reminders.run(NOW)
        assert not [c for c in calls if "gruppe" in c[0]]
    finally:
        db.delete(normal)
        db.commit()


def test_erinnerung_nur_mit_geheimnis_und_https(client, db, calls):
    notfall(client)
    r = client.post("/admin/webhooks", data={"name": "Test", "url": "http://n8n.local/x"}, follow_redirects=False)
    hid = int(r.headers["location"].split("?")[0].rsplit("/", 1)[1])
    try:
        r = client.post(f"/admin/webhooks/{hid}", data={"url": "http://n8n.local/x", "active": "1", "reminders": "1",
                                                        "secret": "abc"})
        assert "NICHT eingeschaltet" in r.text
        db.expire_all()
        assert db.get(models.Webhook, hid).reminders is False
        client.post(f"/admin/webhooks/{hid}", data={"url": "https://n8n.example.org/x", "active": "1", "reminders": "1"})
        db.expire_all()
        assert db.get(models.Webhook, hid).reminders is True               # Geheimnis bleibt gesetzt
        r = client.post(f"/admin/webhooks/{hid}/test-reminder")
        assert "Test-Erinnerung zugestellt" in r.text
        assert calls[-1][1]["action"] == "erinnerung" and calls[-1][1]["name"] == "Max Mustermann"
    finally:
        client.post(f"/admin/webhooks/{hid}/delete")


def test_email_feld_nur_mit_mailversand(client, make_event, db, monkeypatch):
    ev = _event(make_event, db, email_mode=models.EMAIL_OPTIONAL)
    s = ev.areas[0].shifts[0]
    assert 'name="email"' not in client.get(f"/e/{ev.slug}?ansicht=liste").text  # kein SMTP → kein Feld
    client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "Ohne Smtp", "email": "a@example.org"})

    monkeypatch.setattr(util, "mail_configured", lambda: True)
    assert 'name="email"' in client.get(f"/e/{ev.slug}?ansicht=liste").text
    r = client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "Max Mustermann", "email": "kaputt"},
                    headers={"HX-Request": "true"})
    assert "sieht nicht richtig aus" in r.text
    client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "Max Mustermann", "email": "max@example.org"})
    db.expire_all()
    emails = {su.name: su.email for su in db.get(models.Shift, s.id).signups}
    assert emails == {"Ohne Smtp": None, "Max Mustermann": "max@example.org"}


def test_email_wird_geloescht(make_event, db):
    ev = _event(make_event, db, phone_retention_days=1)
    ev.areas[0].shifts[0].date = dt.date.today() - dt.timedelta(days=5)
    db.commit()
    su = _add(db, ev.areas[0].shifts[0], "Max Mustermann", email="max@example.org")
    util.cleanup_phones(db)
    db.expire_all()
    assert db.get(models.Signup, su.id).email is None


def test_einstellungen_speichern(client, make_event, db):
    ev = make_event()
    notfall(client)
    client.post(f"/admin/e/{ev.id}/settings", data={"title": ev.title, "status": ev.status, "reminder": "1",
                                                     "reminder_time": "19:30", "email_mode": "optional",
                                                     "webhook_channel": " 1203@g.us "})
    db.expire_all()
    ev = db.get(models.Event, ev.id)
    assert ev.reminder and ev.reminder_time == dt.time(19, 30) and ev.email_mode == models.EMAIL_OPTIONAL
    assert ev.webhook_channel == "1203@g.us"
    page = client.get(f"/admin/e/{ev.id}").text
    assert "Erinnerung am Vortag" in page and "Mailversand ist noch nicht eingerichtet" in page


def test_webhook_kanal_pro_event(client, make_event, db, calls, hook):
    ev = _event(make_event, db, webhook_channel="12036300000@g.us")
    s = ev.areas[0].shifts[0]
    client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "Max Mustermann", "phone": "0171 1111111"})
    eintrag = [c[1] for c in calls if c[1]["action"] == "eingetragen" and c[1]["event_id"] == ev.id]
    assert eintrag and eintrag[0]["channel"] == "12036300000@g.us"
    db.query(models.Signup).filter_by(shift_id=s.id).update({"created_at": BEFORE})
    db.commit()
    reminders.run(NOW)
    erinnerung = [c[1] for c in calls if c[1]["action"] == "erinnerung" and c[1]["event_id"] == ev.id]
    assert erinnerung and erinnerung[0]["channel"] == "12036300000@g.us"

    ohne = make_event()
    client.post(f"/e/{ohne.slug}/s/{ohne.areas[0].shifts[0].id}", data={"name": "Erika Mustermann"})
    assert [c[1]["channel"] for c in calls if c[1].get("event_id") == ohne.id] == [""]
