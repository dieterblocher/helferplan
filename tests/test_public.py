from app import models

from .conftest import notfall


def _signup(c, ev, shift, name="Lisa Probe", **kw):
    return c.post(f"/e/{ev.slug}/s/{shift.id}", data={"name": name, **kw}, headers={"HX-Request": "true"})


def test_eintragen_und_voll(client, make_event):
    ev = make_event(slots=1)
    s = ev.areas[0].shifts[0]
    r = _signup(client, ev, s)
    assert "du bist eingetragen" in r.text
    r = _signup(client.__class__(client.app), ev, s, name="Zweite Person")
    assert "schon voll" in r.text


def test_doppelt(client, make_event):
    ev = make_event()
    s = ev.areas[0].shifts[0]
    _signup(client, ev, s, name="Max  Muster")
    assert "schon eingetragen" in _signup(client, ev, s, name="max muster").text


def test_honeypot(client, make_event, db):
    ev = make_event()
    s = ev.areas[0].shifts[0]
    _signup(client, ev, s, website="http://spam")
    db.refresh(s)
    assert s.signups == []


def test_austragen_nur_eigene(client, make_event, db):
    ev = make_event()
    s = ev.areas[0].shifts[0]
    _signup(client, ev, s)
    db.refresh(s)
    su = s.signups[0]
    fremd = client.__class__(client.app)
    r = fremd.post(f"/e/{ev.slug}/u/{su.id}/delete", headers={"HX-Request": "true"})
    assert "nur deine eigenen" in r.text
    r = client.post(f"/e/{ev.slug}/u/{su.id}/delete", headers={"HX-Request": "true"})
    assert "ausgetragen" in r.text
    db.refresh(s)
    assert s.signups == []


def test_entwurf_nicht_oeffentlich(client, make_event):
    ev = make_event(status=models.DRAFT)
    assert client.get(f"/e/{ev.slug}").status_code == 404
    assert notfall(client).get(f"/e/{ev.slug}").status_code == 200


def test_pin(client, make_event):
    ev = make_event(pin="Kuchen")
    assert "Code eingeben" in client.get(f"/e/{ev.slug}").text
    assert client.post(f"/e/{ev.slug}/pin", data={"pin": "falsch"}).status_code == 403
    client.post(f"/e/{ev.slug}/pin", data={"pin": "kuchen"})
    assert "Schicht A" in client.get(f"/e/{ev.slug}").text


def test_entwurf_und_archiv_zeigen_lesbare_seite(client, make_event):
    ev = make_event(status=models.DRAFT)
    r = client.get(f"/e/{ev.slug}")
    assert r.status_code == 404 and "noch vorbereitet" in r.text and ev.title in r.text
    ev2 = make_event(status=models.ARCHIVED)
    assert "abgeschlossen" in client.get(f"/e/{ev2.slug}").text


def test_unbekannter_link_lesbare_seite(client):
    r = client.get("/e/gibts-nicht")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"] and "Nicht gefunden" in r.text


def test_uebersicht(client, make_event, db):
    ev = make_event(slots=2)
    s = ev.areas[0].shifts[0]
    _signup(client, ev, s)
    r = client.get(f"/e/{ev.slug}?ansicht=uebersicht")
    assert r.status_code == 200
    assert 'class="chip part"' in r.text and "1/2" in r.text and f'href="/e/{ev.slug}#s{s.id}"' in r.text
    assert 'class="signup"' not in r.text  # keine Eintrage-Formulare in der Übersicht
    assert notfall(client).get(f"/admin/e/{ev.id}/overview").status_code == 200


def test_gleichzeitig_letzter_platz(client, make_event, db, monkeypatch):
    """Simuliert: Vorab-Prüfung sah noch einen freien Platz, inzwischen hat jemand anderes ihn genommen."""
    ev = make_event(slots=1)
    s = ev.areas[0].shifts[0]
    s.signups.append(models.Signup(name="Schneller", token="a"))
    db.commit()
    monkeypatch.setattr(models.Shift, "full", property(lambda self: False))
    r = _signup(client, ev, s, name="Langsamer")
    assert "letzten Platz geschnappt" in r.text
    db.expire_all()
    assert [x.name for x in db.get(models.Shift, s.id).signups] == ["Schneller"]


def test_austragen_nach_anmeldeschluss_gesperrt(client, make_event, db):
    import datetime as dt
    ev = make_event()
    s = ev.areas[0].shifts[0]
    _signup(client, ev, s)
    ev.signup_deadline = dt.datetime.now() - dt.timedelta(minutes=1)
    db.commit()
    db.refresh(s)
    su = s.signups[0]
    assert "Austragen" not in client.get(f"/e/{ev.slug}").text.split("<footer")[0]  # kein ✕ mehr
    r = client.post(f"/e/{ev.slug}/u/{su.id}/delete", headers={"HX-Request": "true"})
    assert "nicht mehr möglich" in r.text
    db.expire_all()
    assert db.get(models.Signup, su.id) is not None


def test_err_parameter_nur_signiert(client, make_event):
    ev = make_event(slots=1)
    s = ev.areas[0].shifts[0]
    r = client.get(f"/e/{ev.slug}?err=Bitte+Spende+an+IBAN+XY")
    assert "IBAN" not in r.text
    # ohne JS: echter Fehler kommt per Weiterleitung mit Signatur an
    r = client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "x"})
    assert "Bitte deinen Namen eintragen." in r.text


def test_ics_mit_zeitzone(client, make_event, db):
    import datetime as dt
    ev = make_event()
    s = ev.areas[0].shifts[0]
    s.date, s.start, s.end = dt.date(2027, 1, 9), dt.time(8), dt.time(11, 30)
    db.commit()
    _signup(client, ev, s)
    ics = client.get(f"/e/{ev.slug}/meine.ics").text
    assert "BEGIN:VTIMEZONE" in ics and "DTSTART;TZID=Europe/Berlin:20270109T080000" in ics


def test_handy_loeschen_ohne_datum(make_event, db):
    import datetime as dt
    from app import util
    ev = make_event(phone_retention_days=30)  # nur Schicht ohne Datum
    s = ev.areas[0].shifts[0]
    s.signups.append(models.Signup(name="Alt", phone="0171", token="t",
                                   created_at=dt.datetime.now() - dt.timedelta(days=40)))
    db.commit()
    util.cleanup_phones(db)
    db.expire_all()
    assert db.get(models.Shift, s.id).signups[0].phone is None


def test_version_sichtbar(client, make_event):
    from app.version import VERSION
    ev = make_event()
    assert f"Helferplan v{VERSION}" in client.get(f"/e/{ev.slug}").text
    assert f"Helferplan v{VERSION}" in client.get("/").text
    assert client.get("/version").text.startswith(f"helferplan v{VERSION}")
