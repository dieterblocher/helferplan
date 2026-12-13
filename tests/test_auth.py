from app import auth, models

from .conftest import PW, link_from, login, notfall


def test_notfall_login(client):
    assert login(client, "", "notfall-pw").headers["location"] == "/admin"
    assert client.get("/admin").status_code == 200


def test_falsches_passwort(client, make_user):
    u = make_user()
    assert login(client, u.email, "falsch-falsch").status_code == 403
    assert login(client, "", "falsch").status_code == 403
    assert login(client, "gibtsnicht@example.org", PW).status_code == 403
    assert client.get("/admin", follow_redirects=False).headers["location"] == "/admin/login"


def test_login_mit_email(client, make_user, db):
    u = make_user()
    assert login(client, u.email.upper(), PW).status_code == 303
    assert client.get("/admin/account").status_code == 200
    db.refresh(u)
    assert u.last_login is not None


def test_einladung_und_passwort_setzen(client, mails, db):
    notfall(client)
    r = client.post("/admin/users", data={"email": "Neu@Example.org", "name": "Neue Orga", "role": "orga"})
    assert r.status_code == 200 and "/admin/reset/" in r.text  # Link wird angezeigt (kein SMTP)
    (to, subject, body), = mails
    assert to == "neu@example.org" and "Einladung" in subject
    path = link_from(body)

    neu = client.__class__(client.app)
    assert neu.get(path).status_code == 200
    r = neu.post(path, data={"password": "kurz", "password2": "kurz"})
    assert r.status_code == 400 and "mindestens 10" in r.text
    r = neu.post(path, data={"password": PW, "password2": PW}, follow_redirects=False)
    assert r.status_code == 303
    assert neu.get("/admin/account").status_code == 200  # direkt angemeldet

    # Link ist danach verbraucht
    assert neu.get(path).status_code == 400
    assert login(client.__class__(client.app), "neu@example.org", PW).status_code == 303


def test_doppelte_email(client, make_user):
    u = make_user()
    notfall(client)
    r = client.post("/admin/users", data={"email": u.email, "role": "orga"})
    assert r.status_code == 400 and "gibt es schon" in r.text


def test_passwort_vergessen(client, mails, make_user):
    u = make_user()
    r1 = client.post("/admin/forgot", data={"email": "unbekannt@example.org"})
    r2 = client.post("/admin/forgot", data={"email": u.email})
    assert r1.status_code == r2.status_code == 200
    assert "Wenn die Adresse" in r1.text and "Wenn die Adresse" in r2.text  # verrät nichts
    assert [m[0] for m in mails] == [u.email]
    path = link_from(mails[0][2])
    neu = "ganz-neues-passwort"
    assert client.post(path, data={"password": neu, "password2": neu}, follow_redirects=False).status_code == 303
    assert login(client.__class__(client.app), u.email, PW).status_code == 403
    assert login(client.__class__(client.app), u.email, neu).status_code == 303


def test_reset_link_laeuft_ab(client, make_user, db, monkeypatch):
    u = make_user()
    token = auth.make_reset_token(u)
    monkeypatch.setattr(auth, "RESET_MAX_AGE", -1)
    assert client.get(f"/admin/reset/{token}").status_code == 400


def test_gesperrter_benutzer(client, make_user, db):
    u = make_user()
    assert login(client, u.email, PW).status_code == 303
    u.active = False
    db.commit()
    assert client.get("/admin", follow_redirects=False).status_code == 303  # rausgeworfen
    assert login(client, u.email, PW).status_code == 403


def test_passwortwechsel_meldet_andere_geraete_ab(client, make_user):
    u = make_user()
    handy = client.__class__(client.app)
    login(client, u.email, PW)
    login(handy, u.email, PW)
    neu = "noch-ein-passwort"
    r = client.post("/admin/account/password", data={"current": PW, "password": neu, "password2": neu},
                    follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/admin/account").status_code == 200
    assert handy.get("/admin/account", follow_redirects=False).status_code == 303


def test_orga_sieht_nur_eigene_events(client, make_event, make_user, db):
    mein, fremd = make_event(), make_event()
    fremd.areas[0].shifts[0].signups.append(models.Signup(name="Geheim Fremd", token="x"))
    db.commit()
    u = make_user(events=[mein])
    login(client, u.email, PW)

    dash = client.get("/admin").text
    assert mein.title in dash and fremd.title not in dash
    assert client.get(f"/admin/e/{mein.id}").status_code == 200
    for url in (f"/admin/e/{fremd.id}", f"/admin/e/{fremd.id}/export.csv", f"/admin/e/{fremd.id}/print",
                f"/admin/e/{fremd.id}/log"):
        assert client.get(url).status_code == 404, url
    a, s = fremd.areas[0], fremd.areas[0].shifts[0]
    for url, data in ((f"/admin/e/{fremd.id}/areas", {"name": "X"}), (f"/admin/a/{a.id}", {"name": "X"}),
                      (f"/admin/a/{a.id}/shifts", {}), (f"/admin/s/{s.id}", {}),
                      (f"/admin/s/{s.id}/signup", {"name": "X"}),
                      (f"/admin/u/{s.signups[0].id}/delete", {}),
                      (f"/admin/e/{fremd.id}/settings", {"title": "gehackt"})):
        assert client.post(url, data=data).status_code == 404, url
    assert "Geheim Fremd" not in client.get("/admin/stats").text
    assert client.get("/admin/users").status_code == 403
    # Umtragen in ein fremdes Event geht nicht
    mein.areas[0].shifts[0].signups.append(models.Signup(name="Meins", token="y"))
    db.commit()
    su = mein.areas[0].shifts[0].signups[0]
    assert client.post(f"/admin/u/{su.id}/move", data={"target": s.id}).status_code == 404


def test_orga_darf_nicht_loeschen(client, make_event, make_user):
    ev = make_event()
    u = make_user(events=[ev])
    login(client, u.email, PW)
    assert client.post(f"/admin/e/{ev.id}/delete", data={"confirm": ev.title}).status_code == 403


def test_orga_legt_event_an_und_darf_es_bearbeiten(client, make_user, db):
    u = make_user()
    login(client, u.email, PW)
    r = client.post("/admin/events", data={"title": "Orga-Fest"}, follow_redirects=False)
    ev_id = int(r.headers["location"].rsplit("/", 1)[1])
    assert client.get(f"/admin/e/{ev_id}").status_code == 200
    db.refresh(u)
    assert ev_id in {e.id for e in u.events}


def test_entwurf_vorschau_nur_fuer_zustaendige(client, make_event, make_user):
    mein, fremd = make_event(status=models.DRAFT), make_event(status=models.DRAFT)
    assert client.get(f"/e/{mein.slug}").status_code == 404
    u = make_user(events=[mein])
    login(client, u.email, PW)
    assert client.get(f"/e/{mein.slug}").status_code == 200
    assert client.get(f"/e/{fremd.slug}").status_code == 404


def test_admin_weist_events_zu(client, make_event, make_user, db):
    ev = make_event()
    u = make_user()
    notfall(client)
    assert client.post(f"/admin/users/{u.id}", data={"name": "X", "role": "orga", "active": "1",
                                                     "event_ids": [ev.id]}).status_code == 200
    db.refresh(u)
    assert [e.id for e in u.events] == [ev.id]


def test_admin_kann_sich_nicht_aussperren(client, make_user, db):
    me = make_user(role=models.ROLE_ADMIN)
    login(client, me.email, PW)
    client.post(f"/admin/users/{me.id}", data={"name": "Ich", "role": "orga"})  # active fehlt = abgehakt
    db.refresh(me)
    assert me.is_admin and me.active
    client.post(f"/admin/users/{me.id}/delete")
    assert db.get(models.User, me.id) is not None


def test_protokoll_zeigt_wer(client, make_event, make_user, db):
    ev = make_event()
    u = make_user(events=[ev])
    login(client, u.email, PW)
    client.post(f"/admin/s/{ev.areas[0].shifts[0].id}/signup", data={"name": "Per Hand"})
    db.expire_all()
    assert db.get(models.Event, ev.id).logs[0].actor == u.name


def test_ungueltiges_datum_gibt_400(client, make_event):
    ev = make_event()
    notfall(client)
    r = client.post(f"/admin/a/{ev.areas[0].id}/shifts", data={"date": "2027-13-45"})
    assert r.status_code == 400


def test_einstellungen_nur_admin(client, make_user):
    u = make_user()
    login(client, u.email, PW)
    assert client.get("/admin/settings").status_code == 403
    assert client.post("/admin/settings/mail", data={"host": "x"}).status_code == 403


def test_mail_einstellungen_und_testmail(client, db, monkeypatch):
    from app import util
    notfall(client)
    r = client.post("/admin/settings/mail", data={"host": "smtp.example.org", "port": "465", "security": "ssl",
                                                  "user": "hp", "password": "smtp-geheim", "sender": "hp@example.org"})
    assert r.status_code == 200
    page = client.get("/admin/settings").text
    assert "smtp.example.org" in page and "smtp-geheim" not in page  # Passwort wird nie angezeigt
    cfg = util.smtp_config()
    assert cfg["source"] == "admin" and cfg["port"] == 465 and cfg["password"] == "smtp-geheim"
    # leeres Passwort-Feld lässt das gespeicherte unverändert
    client.post("/admin/settings/mail", data={"host": "smtp.example.org", "port": "465", "security": "ssl",
                                              "user": "hp", "password": "", "sender": "hp@example.org"})
    assert util.smtp_config()["password"] == "smtp-geheim"

    sent = []
    monkeypatch.setattr(util, "smtp_send", lambda cfg, to, subject, body: sent.append((cfg["host"], to)))
    r = client.post("/admin/settings/mail/test", data={"to": "ich@example.org"})
    assert "Testmail an ich@example.org verschickt" in r.text and sent == [("smtp.example.org", "ich@example.org")]

    def kaputt(*a):
        raise OSError("Verbindung abgelehnt")
    monkeypatch.setattr(util, "smtp_send", kaputt)
    r = client.post("/admin/settings/mail/test", data={"to": "ich@example.org"})
    assert r.status_code == 400 and "Verbindung abgelehnt" in r.text

    # Server leeren → zurück auf Umgebungsvariablen (hier: keine)
    client.post("/admin/settings/mail", data={"host": "", "clear_password": "1"})
    assert util.smtp_config()["source"] == "" and not util.mail_configured()


def test_webhooks_verwalten_und_zustellen(client, make_event, db, monkeypatch):
    import hashlib
    import hmac
    import json
    from app import webhooks
    calls = []

    class R:
        status_code, text = 200, "ok"

    def fake_post(url, content, headers, timeout):
        calls.append((url, json.loads(content), headers))
        r = R()
        if "kaputt" in url:
            r.status_code, r.text = 500, "boom"
        return r
    monkeypatch.setattr(webhooks.httpx, "post", fake_post)

    ev1, ev2 = make_event(), make_event()
    notfall(client)
    assert client.post("/admin/webhooks", data={"url": "ftp://x"}).status_code == 400
    r = client.post("/admin/webhooks", data={"name": "Bot", "url": "https://hook.example.org/a"}, follow_redirects=False)
    hid = int(r.headers["location"].split("?")[0].rsplit("/", 1)[1])
    # nur für ev1, mit Geheimnis
    client.post(f"/admin/webhooks/{hid}", data={"name": "Bot", "url": "https://hook.example.org/a", "secret": "s3cret",
                                                "active": "1", "scope": "some", "event_ids": [ev1.id]})
    client.post("/admin/webhooks", data={"name": "Kaputt", "url": "https://kaputt.example.org/"})
    page = client.get(f"/admin/webhooks/{hid}").text
    assert "s3cret" not in page

    s1, s2 = ev1.areas[0].shifts[0], ev2.areas[0].shifts[0]
    helfer = client.__class__(client.app)
    helfer.post(f"/e/{ev1.slug}/s/{s1.id}", data={"name": "Lisa Probe", "phone": "0171 9999999"})
    helfer.post(f"/e/{ev2.slug}/s/{s2.id}", data={"name": "Lisa Probe"})

    bot = [c for c in calls if "hook.example.org" in c[0]]
    assert len(bot) == 1 and bot[0][1]["event_id"] == ev1.id          # ev2 geht nicht an den Bot
    assert "0171" not in json.dumps(bot[0][1])                           # nie Handynummern
    body = json.dumps(bot[0][1], ensure_ascii=False).encode()
    assert bot[0][2]["X-Helferplan-Signature"] == "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert len([c for c in calls if "kaputt" in c[0]]) == 2               # „alle Events“

    db.expire_all()
    hook = db.get(models.Webhook, hid)
    assert [d.ok for d in hook.deliveries] == [True]
    kaputt = db.query(models.Webhook).filter_by(name="Kaputt").one()
    assert kaputt.deliveries[0].ok is False and "HTTP 500" in kaputt.deliveries[0].error
    assert "Fehler" in client.get("/admin/webhooks").text

    r = client.post(f"/admin/webhooks/{hid}/test")
    assert "Test zugestellt" in r.text
    # Protokoll wird gekürzt
    monkeypatch.setattr(webhooks, "KEEP", 2)
    for _ in range(3):
        client.post(f"/admin/webhooks/{hid}/test")
    db.expire_all()
    assert len(db.get(models.Webhook, hid).deliveries) == 2
    client.post(f"/admin/webhooks/{hid}/delete")
    db.expire_all()
    assert db.get(models.Webhook, hid) is None
    client.post(f"/admin/webhooks/{kaputt.id}/delete")  # nicht in andere Tests hineinwirken


def test_webhooks_nur_admin(client, make_user):
    u = make_user()
    login(client, u.email, PW)
    assert client.get("/admin/webhooks").status_code == 403


def test_mehrere_schichten_auf_einmal(client, make_event, db):
    import datetime as dt
    ev = make_event()
    area = ev.areas[0]
    notfall(client)
    r = client.post(f"/admin/a/{area.id}/shifts/bulk", data={
        "date": "2027-01-09", "date_to": "2027-01-10", "start": "08:00", "end": "22:00", "length": "3,5",
        "slots": "4", "label": "Schicht {n}"}, follow_redirects=False)
    assert r.status_code == 303 and "8%20Schichten" in r.headers["location"]
    db.expire_all()
    neu = [s for s in db.get(models.Area, area.id).shifts if s.date]
    assert [(s.start.strftime("%H:%M"), s.end.strftime("%H:%M")) for s in neu if s.date == dt.date(2027, 1, 9)] == [
        ("08:00", "11:30"), ("11:30", "15:00"), ("15:00", "18:30"), ("18:30", "22:00")]
    assert {s.date for s in neu} == {dt.date(2027, 1, 9), dt.date(2027, 1, 10)}
    assert neu[0].label == "Schicht 1" and neu[3].label == "Schicht 4" and neu[0].slots == 4
    # letzter Block kürzer, „3:00“-Schreibweise
    client.post(f"/admin/a/{area.id}/shifts/bulk", data={"date": "2027-01-11", "start": "09:00", "end": "17:00",
                                                         "length": "3:00"})
    db.expire_all()
    tag = [s for s in db.get(models.Area, area.id).shifts if s.date == dt.date(2027, 1, 11)]
    assert [s.end.strftime("%H:%M") for s in tag] == ["12:00", "15:00", "17:00"]
    # Fehlerfälle
    for data in ({"start": "10:00", "end": "09:00", "length": "2"}, {"start": "08:00", "end": "22:00", "length": "x"},
                 {"date": "2027-01-01", "date_to": "2027-03-01", "start": "00:00", "end": "23:00", "length": "1"}):
        assert client.post(f"/admin/a/{area.id}/shifts/bulk", data=data).status_code == 400


def test_qr_und_aushang(client, make_event, make_user):
    ev, fremd = make_event(pin="Kuchen"), make_event()
    u = make_user(events=[ev])
    login(client, u.email, PW)
    r = client.get(f"/admin/e/{ev.id}/qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg") and "<svg" in r.text
    page = client.get(f"/admin/e/{ev.id}/aushang").text
    assert "<svg" in page and f"/e/{ev.slug}" in page and "Kuchen" in page
    assert client.get(f"/admin/e/{fremd.id}/qr.svg").status_code == 404


def test_backup(client, make_event, make_user, tmp_path):
    import sqlite3
    ev = make_event()
    u = make_user()
    login(client, u.email, PW)
    assert client.get("/admin/settings/backup").status_code == 403  # Orga nicht
    notfall(client)
    r = client.get("/admin/settings/backup")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.db"')
    f = tmp_path / "b.db"
    f.write_bytes(r.content)
    con = sqlite3.connect(f)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert con.execute("SELECT title FROM events WHERE id = ?", (ev.id,)).fetchone()[0] == ev.title
    from alembic.script import ScriptDirectory
    head = ScriptDirectory.from_config(models.alembic_config()).get_current_head()
    assert con.execute("SELECT version_num FROM alembic_version").fetchone()[0] == head
    con.close()
