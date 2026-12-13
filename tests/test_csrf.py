"""CSRF-Schutz der Admin-Formulare."""
import re

from app import models

from .conftest import PW, login, notfall, session_data


def _field(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def test_post_ohne_oder_mit_falschem_token_abgelehnt(client, make_event, db):
    notfall(client)
    r = client.post("/admin/events", data={"title": "Fremd"}, csrf=False)
    assert r.status_code == 403 and "Seite neu laden" in r.text
    r = client.post("/admin/events", data={"title": "Fremd", "csrf": "falsch"}, csrf=False)
    assert r.status_code == 403
    r = client.post("/admin/events", data={"title": "Fremd"}, headers={"X-CSRF-Token": "falsch"}, csrf=False)
    assert r.status_code == 403
    assert not db.query(models.Event).filter_by(title="Fremd").first()


def test_formularfeld_wie_im_browser(client, make_event, db):
    """Ohne Header: Token aus dem versteckten Feld der Seite, wie ein normaler Formular-Absenden."""
    ev = make_event()
    notfall(client)
    page = client.get(f"/admin/e/{ev.id}").text
    assert page.count('name="csrf"') >= 5                       # jedes POST-Formular hat das Feld
    tok = _field(page)
    r = client.post(f"/admin/e/{ev.id}/areas", data={"name": "Kasse", "csrf": tok}, csrf=False, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert "Kasse" in [a.name for a in db.get(models.Event, ev.id).areas]


def test_upload_formular_mit_token(client, db):
    notfall(client)
    tok = _field(client.get("/admin/settings").text)
    r = client.post("/admin/settings/branding", data={"name": "Testverein", "title": "", "color": "", "csrf": tok},
                    files={"logo": ("", b"", "application/octet-stream")}, csrf=False, follow_redirects=False)
    assert r.status_code == 303
    client.post("/admin/settings/branding", data={"name": "", "title": "", "color": ""},
                files={"logo": ("", b"", "application/octet-stream")})          # zurücksetzen
    r = client.post("/admin/settings/branding", data={"name": "Böse"}, files={"logo": ("x.png", b"", "image/png")},
                    csrf=False)
    assert r.status_code == 403


def test_neues_token_nach_login(client, make_user):
    u = make_user()
    client.get("/admin/login")
    vorher = session_data(client)["csrf"]
    assert login(client, u.email, PW).status_code == 303
    assert session_data(client).get("csrf") in (None, "") or session_data(client)["csrf"] != vorher
    client.get("/admin")
    assert session_data(client)["csrf"] != vorher


def test_login_formular_braucht_token(client):
    r = client.post("/admin/login", data={"email": "", "password": "notfall-pw"}, csrf=False)
    assert r.status_code == 403
    tok = _field(client.get("/admin/login").text)
    r = client.post("/admin/login", data={"email": "", "password": "notfall-pw", "csrf": tok}, csrf=False,
                    follow_redirects=False)
    assert r.status_code == 303


def test_helfer_brauchen_kein_token(client, make_event, db):
    ev = make_event()
    s = ev.areas[0].shifts[0]
    r = client.post(f"/e/{ev.slug}/s/{s.id}", data={"name": "Max Mustermann"}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert [su.name for su in db.get(models.Shift, s.id).signups] == ["Max Mustermann"]
