"""Bisher nur manuell geprüft: Überschneidung, Mitbringsel, Export, Kopieren, Statistik."""
import csv
import datetime as dt
import io
import re

from openpyxl import load_workbook

from app import models

from .conftest import notfall

D = dt.date(2031, 7, 12)   # Samstag


def _shift(area, date=D, start="10:00", end="13:00", slots=3, label=""):
    t = lambda v: dt.time.fromisoformat(v) if v else None  # noqa: E731
    s = models.Shift(date=date, start=t(start), end=t(end), slots=slots, label=label)
    area.shifts.append(s)
    return s


def _event(db, title, **kw):
    ev = models.Event(title=title, slug=title.lower().replace(" ", "-") + "-x" + str(dt.datetime.now().microsecond),
                      status=models.OPEN, **kw)
    db.add(ev)
    return ev


def _htmx(c, ev, s, **data):
    return c.post(f"/e/{ev.slug}/s/{s.id}", data=data, headers={"HX-Request": "true"})


# ---------------------------------------------------------------- Überschneidung
def test_ueberschneidung_wird_gemeldet(client, db):
    ev = _event(db, "Ueberschneidung")
    kueche, theke = models.Area(name="Küche"), models.Area(name="Theke")
    ev.areas += [kueche, theke]
    a = _shift(kueche, start="10:00", end="13:00")
    b = _shift(theke, start="12:00", end="15:00")          # überlappt a
    c = _shift(theke, start="15:00", end="17:00")          # schließt direkt an b an
    d = _shift(theke, date=D + dt.timedelta(days=1), start="10:00", end="13:00")   # anderer Tag
    db.commit()

    assert "Danke" in _htmx(client, ev, a, name="Max Mustermann").text
    r = _htmx(client, ev, b, name="Max Mustermann")
    assert "überschneidet sich" in r.text and "Küche" in r.text
    assert "überschneidet" not in _htmx(client, ev, c, name="Max Mustermann").text
    assert "überschneidet" not in _htmx(client, ev, d, name="Max Mustermann").text
    db.expire_all()
    assert len(db.get(models.Shift, b.id).signups) == 1    # nur ein Hinweis, eingetragen wird trotzdem


def test_ueberschneidung_nur_eigene_eintraege(client, db):
    ev = _event(db, "Fremde Schicht")
    area = models.Area(name="Küche")
    ev.areas.append(area)
    a, b = _shift(area, start="10:00", end="13:00"), _shift(area, start="11:00", end="12:00")
    db.commit()
    andere = client.__class__(client.app)
    _htmx(andere, ev, a, name="Erika Mustermann")
    assert "überschneidet" not in _htmx(client, ev, b, name="Max Mustermann").text


# ---------------------------------------------------------------- Mitbringsel (Kuchen)
def test_kuchen_ohne_angabe_abgelehnt(client, db):
    ev = _event(db, "Kuchen")
    area = models.Area(name="Kuchenbuffet", ask_item=True, item_label="Welcher Kuchen?")
    ev.areas.append(area)
    s = _shift(area, start=None, end=None, slots=10)
    db.commit()

    r = _htmx(client, ev, s, name="Max Mustermann", item="  ")
    assert "Bitte ausfüllen: Welcher Kuchen?" in r.text
    r = client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "Max Mustermann"}, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]          # ohne JS: Hinweis per Weiterleitung
    db.expire_all()
    assert db.get(models.Shift, s.id).signups == []

    r = _htmx(client, ev, s, name="Max Mustermann", item="Käsekuchen")
    assert "Käsekuchen" in r.text
    page = client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert "Ich bringe was mit" in page and "Käsekuchen" in page


def test_ohne_mitbringsel_wird_item_ignoriert(client, db):
    ev = _event(db, "Ohne Kuchen")
    area = models.Area(name="Theke")
    ev.areas.append(area)
    s = _shift(area)
    db.commit()
    _htmx(client, ev, s, name="Max Mustermann", item="")
    db.expire_all()
    assert db.get(models.Shift, s.id).signups[0].item == ""


# ---------------------------------------------------------------- Export
def _export_event(db):
    ev = _event(db, "Export Fest", phone_mode=models.PHONE_OPTIONAL)
    kuchen = models.Area(name="Kuchen", ask_item=True, sort=2)
    theke = models.Area(name="Theke", sort=1)
    ev.areas += [kuchen, theke]
    s1 = _shift(theke, start="10:00", end="13:00", slots=2, label="Früh")
    s2 = _shift(kuchen, date=None, start=None, end=None, slots=5)
    _shift(theke, date=D + dt.timedelta(days=1), start="14:00", end="18:00", slots=1)   # leer
    s1.signups.append(models.Signup(name="Max Mustermann", phone="0171 111", email="max@example.org",
                                    created_at=dt.datetime(2031, 6, 1, 9, 30)))
    s2.signups.append(models.Signup(name="Erika Mustermann", item="Apfelkuchen",
                                    created_at=dt.datetime(2031, 6, 2, 20, 0)))
    db.commit()
    return ev


def test_export_csv_inhalt(client, db):
    ev = _export_event(db)
    notfall(client)
    r = client.get(f"/admin/e/{ev.id}/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert ev.slug in r.headers["content-disposition"]
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")                                  # BOM, damit Excel Umlaute erkennt
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter=";"))
    assert [(r["Tag"], r["Bereich"], r["Name"]) for r in rows] == [
        ("Allgemein", "Kuchen", "Erika Mustermann"),                  # ohne Datum zuerst
        ("Sa 12.07.", "Theke", "Max Mustermann"),
        ("So 13.07.", "Theke", ""),                                   # leere Schicht als eigene Zeile
    ]
    max_ = rows[1]
    assert max_["Zeit"] == "10:00–13:00" and max_["Bezeichnung"] == "Früh"
    assert max_["Plätze"] == "2" and max_["Belegt"] == "1"
    assert max_["Handy"] == "0171 111" and max_["E-Mail"] == "max@example.org"
    assert max_["Eingetragen am"] == "01.06.2031 09:30" and max_["Datum"] == "2031-07-12"
    assert rows[0]["Mitbringen"] == "Apfelkuchen"


def test_export_xlsx_inhalt(client, db):
    ev = _export_event(db)
    notfall(client)
    r = client.get(f"/admin/e/{ev.id}/export.xlsx")
    assert r.status_code == 200
    ws = load_workbook(io.BytesIO(r.content)).active
    rows = list(ws.iter_rows(values_only=True))
    head = rows[0]
    assert head[:3] == ("Tag", "Datum", "Bereich") and "Handy" in head and "Mitbringen" in head
    data = [dict(zip(head, row)) for row in rows[1:]]
    assert [d["Name"] for d in data] == ["Erika Mustermann", "Max Mustermann", None]
    assert data[1]["Handy"] == "0171 111" and data[1]["Plätze"] == 2
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref


def test_export_nur_fuer_zustaendige(client, db, make_user):
    from .conftest import PW, login
    ev = _export_event(db)
    login(client, make_user().email, PW)
    assert client.get(f"/admin/e/{ev.id}/export.csv").status_code == 404


# ---------------------------------------------------------------- Kopieren
def test_kopieren_mit_datumsverschiebung(client, db):
    ev = _event(db, "Sommerfest 2031", location="Sportplatz", pin="1234", name_display=models.NAME_FULL,
                reminder=True, reminder_time=dt.time(19, 0), email_mode=models.EMAIL_OPTIONAL, webhook_channel="1203@g.us",
                signup_deadline=dt.datetime(2031, 7, 10, 12, 0))
    area = models.Area(name="Theke", note="Kasse mitbringen", ask_item=True, item_label="Was?", count_hours=False)
    ev.areas.append(area)
    sa = _shift(area, start="10:00", end="13:00", slots=4, label="Früh")
    _shift(area, date=D + dt.timedelta(days=1), start="18:00", end="01:00", slots=2)
    _shift(area, date=None, start=None, end=None, slots=9, label="vorab")
    sa.signups.append(models.Signup(name="Max Mustermann"))
    db.commit()

    notfall(client)
    neu_erster = dt.date(2032, 7, 10)                          # gleicher Wochentag, 52 Wochen später
    r = client.post(f"/admin/e/{ev.id}/copy", data={"title": "Sommerfest 2032", "first_date": neu_erster.isoformat()},
                    follow_redirects=False)
    new_id = int(r.headers["location"].split("/")[-1].split("?")[0].split("#")[0])
    db.expire_all()
    neu = db.get(models.Event, new_id)

    assert neu.status == models.DRAFT and neu.slug != ev.slug and neu.title == "Sommerfest 2032"
    assert (neu.location, neu.pin, neu.name_display) == ("Sportplatz", "1234", models.NAME_FULL)
    assert neu.reminder and neu.reminder_time == dt.time(19, 0) and neu.email_mode == models.EMAIL_OPTIONAL
    assert neu.webhook_channel == "1203@g.us"
    delta = neu_erster - D
    assert neu.signup_deadline == dt.datetime(2031, 7, 10, 12, 0) + delta
    na = neu.areas[0]
    assert (na.name, na.note, na.ask_item, na.item_label, na.count_hours) == ("Theke", "Kasse mitbringen", True, "Was?", False)
    shifts = [(s.date, s.start, s.end, s.slots, s.label) for s in na.shifts]
    assert (neu_erster, dt.time(10), dt.time(13), 4, "Früh") in shifts
    assert (neu_erster + dt.timedelta(days=1), dt.time(18), dt.time(1), 2, "") in shifts
    assert (None, None, None, 9, "vorab") in shifts               # ohne Datum bleibt ohne Datum
    assert sum(len(s.signups) for s in na.shifts) == 0            # keine Namen übernommen


def test_kopieren_ohne_neues_datum_behaelt_termine(client, db):
    ev = _event(db, "Ohne Datum Kopie")
    area = models.Area(name="Theke")
    ev.areas.append(area)
    _shift(area)
    db.commit()
    notfall(client)
    r = client.post(f"/admin/e/{ev.id}/copy", data={"title": "Kopie", "first_date": ""}, follow_redirects=False)
    db.expire_all()
    neu = db.get(models.Event, int(r.headers["location"].split("/")[-1].split("?")[0].split("#")[0]))
    assert neu.areas[0].shifts[0].date == D


# ---------------------------------------------------------------- Statistik
def _stats_rows(html: str) -> dict[str, tuple[int, str, str]]:
    out = {}
    for name, count, hours, events in re.findall(
            r"<tr><td>\d+</td><td>([^<]+)</td><td>(\d+)</td><td>([\d.]+)</td>\s*<td class=\"small\">([^<]*)</td>", html):
        out[name] = (int(count), hours, events)
    return out


def test_statistik_zahlen(client, db):
    y = 2033
    ev1 = _event(db, "Stat Fest A")
    ev2 = _event(db, "Stat Fest B")
    alt = _event(db, "Stat Fest Alt")
    a1 = models.Area(name="Theke")
    a_kuchen = models.Area(name="Kuchen", count_hours=False)
    a2 = models.Area(name="Grill")
    a_alt = models.Area(name="Theke")
    ev1.areas += [a1, a_kuchen]
    ev2.areas.append(a2)
    alt.areas.append(a_alt)
    d = dt.date(y, 6, 4)
    s1 = _shift(a1, date=d, start="10:00", end="13:30")                    # 3,5 h
    s2 = _shift(a1, date=d, start="22:00", end="02:00")                    # über Mitternacht: 4 h
    s3 = _shift(a_kuchen, date=d, start="14:00", end="17:00")              # zählt keine Stunden
    s4 = _shift(a2, date=dt.date(y, 8, 1), start="11:00", end=None)        # ohne Ende: 0 h
    s5 = _shift(a_alt, date=dt.date(y - 1, 6, 1), start="10:00", end="12:00")
    for s, name in [(s1, "Statistik Anna"), (s2, "statistik  anna"), (s3, "Statistik Anna"), (s4, "Statistik Anna"),
                    (s1, "Statistik Bert"), (s5, "Statistik Bert")]:
        s.signups.append(models.Signup(name=name))
    db.commit()

    notfall(client)
    rows = _stats_rows(client.get(f"/admin/stats?year={y}").text)
    assert rows["Statistik Anna"] == (4, "7.5", "Stat Fest A, Stat Fest B")   # Schreibweisen zusammengefasst
    assert rows["Statistik Bert"] == (1, "3.5", "Stat Fest A")                # Vorjahr nicht mitgezählt
    alle = _stats_rows(client.get("/admin/stats").text)
    assert alle["Statistik Bert"] == (2, "5.5", "Stat Fest A, Stat Fest Alt")
    names = list(_stats_rows(client.get(f"/admin/stats?year={y}").text))
    assert names.index("Statistik Anna") < names.index("Statistik Bert")     # nach Stunden sortiert
    assert f'href="/admin/stats?year={y}"' in client.get("/admin/stats").text


# ---------------------------------------------------------------- Webhooks bei Aktionen der Orga
import json  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture
def hook_calls(db, monkeypatch):
    from app import webhooks
    calls = []

    class R:
        status_code, text = 200, "ok"

    monkeypatch.setattr(webhooks.httpx, "post", lambda url, content, headers, timeout: calls.append(json.loads(content)) or R())
    h = models.Webhook(name="Orga-Test", url="https://hook.example.org/orga")
    db.add(h)
    db.commit()
    yield calls
    db.delete(h)
    db.commit()


def _orga_event(db, status=models.OPEN):
    ev = _event(db, "Orga Aktionen", webhook_channel="9999@g.us")
    ev.status = status
    area = models.Area(name="Theke")
    ev.areas.append(area)
    a = _shift(area, start="10:00", end="13:00", slots=2)
    b = _shift(area, start="13:00", end="16:00", slots=2, label="Spät")
    db.commit()
    return ev, a, b


def test_orga_aktionen_loesen_webhooks_aus(client, db, hook_calls):
    ev, a, b = _orga_event(db)
    notfall(client)
    assert "📣 Änderungen der Orga" in client.get(f"/admin/e/{ev.id}").text

    client.post(f"/admin/s/{a.id}/signup", data={"name": "Max Mustermann", "phone": "0171 1111111"})
    ein = [c for c in hook_calls if c.get("event_id") == ev.id][-1]
    assert ein["action"] == "eingetragen" and ein["by_admin"] is True and ein["name"] == "Max Mustermann"
    assert ein["taken"] == 1 and ein["channel"] == "9999@g.us" and "0171" not in json.dumps(ein)

    su = db.query(models.Signup).filter_by(shift_id=a.id).one()
    client.post(f"/admin/u/{su.id}/move", data={"target": b.id})
    um = [c for c in hook_calls if c.get("event_id") == ev.id][-1]
    assert um["action"] == "umgetragen" and um["label"] == "Spät" and um["taken"] == 1
    assert um["from"]["time"] == "10:00–13:00" and um["from"]["taken"] == 0

    client.post(f"/admin/u/{su.id}/delete")
    aus = [c for c in hook_calls if c.get("event_id") == ev.id][-1]
    assert aus["action"] == "ausgetragen" and aus["by_admin"] is True and aus["taken"] == 0
    assert len([c for c in hook_calls if c.get("event_id") == ev.id]) == 3


def test_helfer_eintrag_hat_by_admin_false(client, db, hook_calls):
    ev, a, _ = _orga_event(db)
    _htmx(client, ev, a, name="Erika Mustermann")
    assert [c["by_admin"] for c in hook_calls if c.get("event_id") == ev.id] == [False]


def test_orga_stumm_schalten(client, db, hook_calls):
    ev, a, _ = _orga_event(db)
    notfall(client)
    r = client.post(f"/admin/e/{ev.id}/notify", data={})
    assert "nicht gemeldet" in r.text and "🔕" in r.text
    client.post(f"/admin/s/{a.id}/signup", data={"name": "Max Mustermann"})
    assert not [c for c in hook_calls if c.get("event_id") == ev.id]
    andere = client.__class__(client.app)                       # andere Orga-Sitzung meldet weiter
    notfall(andere)
    andere.post(f"/admin/s/{a.id}/signup", data={"name": "Erika Mustermann"})
    assert len([c for c in hook_calls if c.get("event_id") == ev.id]) == 1
    client.post(f"/admin/e/{ev.id}/notify", data={"on": "1"})
    client.post(f"/admin/s/{a.id}/signup", data={"name": "Moritz Mustermann"})
    assert len([c for c in hook_calls if c.get("event_id") == ev.id]) == 2


def test_entwurf_meldet_nichts(client, db, hook_calls):
    ev, a, _ = _orga_event(db, status=models.DRAFT)
    notfall(client)
    client.post(f"/admin/s/{a.id}/signup", data={"name": "Max Mustermann"})
    assert not [c for c in hook_calls if c.get("event_id") == ev.id]
    assert "erst gemeldet, wenn das Event offen" in client.get(f"/admin/e/{ev.id}").text
