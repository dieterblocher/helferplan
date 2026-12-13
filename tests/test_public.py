import datetime as dt

import pytest

from app import models, util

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
    r = client.get(f"/e/{ev.slug}")                                   # Übersicht ist Standard
    assert r.status_code == 200
    assert 'class="chip part"' in r.text and "1/2" in r.text
    assert f'href="/e/{ev.slug}?ansicht=liste#s{s.id}"' in r.text      # Tipp auf Schicht → Liste an der Stelle
    assert 'class="signup"' not in r.text  # keine Eintrage-Formulare in der Übersicht
    assert r.text.index("▦ Übersicht") < r.text.index("☰ Liste")
    liste = client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert 'class="signup"' in liste
    assert f'class="btn back-ov" href="/e/{ev.slug}#tag-allgemein"' in liste            # zurück zur Übersicht
    assert 'class="chip part"' in client.get(f"/e/{ev.slug}?ansicht=uebersicht").text   # alte Links gehen weiter
    assert 'class="signup"' in client.get(f"/e/{ev.slug}?mine=1").text or "noch nirgends" in client.get(f"/e/{ev.slug}?mine=1").text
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
    # Erinnerungen: Vorabend 18:00 (= 14 h vor 08:00) und 2 h vorher
    assert ics.count("BEGIN:VALARM") == 2 and "TRIGGER:-PT14H0M" in ics and "TRIGGER:-PT2H0M" in ics
    s.start, s.end = None, None                                # ganzer Tag: nur der Vorabend (6 h vor 0 Uhr)
    db.commit()
    ics = client.get(f"/e/{ev.slug}/meine.ics").text
    assert ics.count("BEGIN:VALARM") == 1 and "TRIGGER:-PT6H0M" in ics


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


def test_kalender_link_nach_eintragen(client, make_event, db):
    ev = make_event()
    s = ev.areas[0].shifts[0]
    r = _signup(client, ev, s, "Erika Mustermann")
    assert "eingetragen" in r.text and "meine.ics" not in r.text          # ohne Datum: nichts für den Kalender
    s.date = dt.date(2030, 5, 5)
    db.commit()
    r = _signup(client, ev, s, "Max Mustermann")
    assert "eingetragen" in r.text and f'href="/e/{ev.slug}/meine.ics"' in r.text
    ics = client.get(f"/e/{ev.slug}/meine.ics")
    assert ics.status_code == 200 and "BEGIN:VEVENT" in ics.text
    db.expire_all()
    su = db.get(models.Shift, s.id).signups[-1]
    r = client.post(f"/e/{ev.slug}/u/{su.id}/delete", headers={"HX-Request": "true"})
    assert "ausgetragen" in r.text and "meine.ics" not in r.text


@pytest.mark.parametrize("raw, out", [
    ("0171 1234567", "+491711234567"),
    ("0171/123 45-67", "+491711234567"),
    ("+49 171 1234567", "+491711234567"),
    ("+49 (0)171 1234567", "+491711234567"),
    ("+49 0171 1234567", "+491711234567"),
    ("0049 171 1234567", "+491711234567"),
    ("+43 664 1234567", "+436641234567"),
    ("+1 212 555 0100", "+12125550100"),
    ("030 12345678", "+493012345678"),           # Festnetz wird angenommen
    ("1711234567", "+491711234567"),             # ohne 0: libphonenumber nimmt Deutschland an
    ("", ""),
    ("+1711234567", None),          # 49 vergessen
    ("0171 12345", None),           # zu kurz für eine Handynummer
    ("0999 1234567", None),         # Vorwahl gibt es nicht
    ("0171", None),
    ("0171 12345x7", None),
    ("+49 171 +1234567", None),
])
def test_handynummer_pruefen(raw, out):
    assert util.norm_phone(raw) == out


def test_handynummer_beim_eintragen(client, make_event, db):
    ev = make_event(phone_mode=models.PHONE_REQUIRED)
    s = ev.areas[0].shifts[0]
    s.slots = 5
    db.commit()
    assert "Handynummer angeben" in _signup(client, ev, s, "Max Mustermann").text
    assert "sieht nicht richtig aus" in _signup(client, ev, s, "Max Mustermann", phone="+1711234567").text
    assert "eingetragen" in _signup(client, ev, s, "Max Mustermann", phone="0171 123 45 67").text
    db.expire_all()
    assert [su.phone for su in db.get(models.Shift, s.id).signups] == ["+491711234567"]


def test_meine_schichten_und_kalender_im_kopf(client, make_event, db):
    ev = make_event()
    s = ev.areas[0].shifts[0]
    s.date = dt.date(2030, 5, 5)
    db.commit()
    page = client.get(f"/e/{ev.slug}").text
    assert "Meine Schichten" not in page and "meine.ics" not in page
    _signup(client, ev, s, "Max Mustermann")
    page = client.get(f"/e/{ev.slug}").text                       # nach dem Neuladen, in der Übersicht
    assert "Meine Schichten (1)" in page and f'href="/e/{ev.slug}/meine.ics"' in page
    mine = client.get(f"/e/{ev.slug}?mine=1").text
    assert "← Alle Schichten" in mine and "meine.ics" in mine


def _post(c, ev, shift, **data):
    return c.post(f"/e/{ev.slug}/s/{shift.id}", data=data, headers={"HX-Request": "true"})


def test_vorname_nachname(client, make_event, db):
    ev = make_event(slots=5)                                     # Standard: Namen kurz
    s = ev.areas[0].shifts[0]
    page = client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert 'name="vorname"' in page and 'name="nachname"' in page and "Max M." in page
    assert "Vor- und Nachnamen" in _post(client, ev, s, vorname="Max", nachname="").text
    r = _post(client, ev, s, vorname="Sandra", nachname="K.")
    assert "ganzen Nachnamen" in r.text and 'value="Sandra"' in r.text   # Eingabe bleibt stehen
    r = _post(client, ev, s, vorname="  Max ", nachname="von  Mustermann")
    assert "eingetragen" in r.text and "Max v." in r.text
    db.expire_all()
    assert [su.name for su in db.get(models.Shift, s.id).signups] == ["Max von Mustermann"]
    # nächstes Formular: beide Felder vorausgefüllt (auch mit mehrteiligem Nachnamen)
    page = client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert 'value="Max"' in page and 'value="von Mustermann"' in page


def test_kuerzel_erlaubt_bei_vollen_namen(client, make_event, db):
    ev = make_event(name_display=models.NAME_FULL)
    s = ev.areas[0].shifts[0]
    assert "Max M." not in client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert "eingetragen" in _post(client, ev, s, vorname="Max", nachname="M.").text


def test_altes_namensfeld_geht_noch(client, make_event, db):
    """Seiten aus dem Browser-Cache schicken noch „name“."""
    ev = make_event()
    s = ev.areas[0].shifts[0]
    assert "eingetragen" in _post(client, ev, s, name="Erika Mustermann").text
    page = client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert 'value="Erika"' in page and 'value="Mustermann"' in page
