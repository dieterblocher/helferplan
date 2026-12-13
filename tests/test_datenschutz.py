"""Impressum & Datenschutz: Einstellungen, Seite /datenschutz passend zum Event, Links auf den Helfer-Seiten."""
import pytest

from app import branding, models

from .conftest import notfall


@pytest.fixture
def legal(client):
    notfall(client)
    yield lambda **kw: client.post("/admin/settings/legal", data={"imprint_url": "", "privacy_url": "", "controller": "",
                                                                    "extra": "", **kw})
    client.post("/admin/settings/legal", data={})


def test_einstellungen_und_links(client, make_event, legal):
    ev = make_event()
    page = client.get(f"/e/{ev.slug}").text
    assert f'href="/datenschutz?e={ev.slug}"' in page and "Impressum" not in page
    r = legal(imprint_url="kein-link")
    assert r.status_code == 400 and "https://" in r.text
    legal(imprint_url="https://verein.example.org/impressum/", privacy_url="https://verein.example.org/datenschutz/",
          controller="Mein Verein e. V.\nMusterstraße 1", extra="Datenschutzbeauftragter: Max Mustermann")
    page = client.get(f"/e/{ev.slug}?ansicht=liste").text
    assert 'href="https://verein.example.org/impressum/"' in page
    assert "Deine Angaben bleiben beim Verein" in page                  # Hinweis im Formular
    ds = client.get("/datenschutz").text
    assert "Mein Verein e. V." in ds and "Datenschutzbeauftragter: Max Mustermann" in ds
    assert "https://verein.example.org/datenschutz/" in ds
    assert 'href="https://verein.example.org/impressum/"' in client.get("/").text


def test_seite_passt_zum_event(client, make_event, db):
    ev = make_event(phone_mode=models.PHONE_OFF, name_display=models.NAME_FULL, phone_retention_days=30,
                    contact="Max, 0171 1234567")
    ds = client.get(f"/datenschutz?e={ev.slug}").text
    assert "Handynummer (freiwillig)" not in ds and "öffentlich auf der Seite des Events" in ds
    assert "30 Tage nach dem Event" in ds and "Max, 0171 1234567" in ds and f"zurück zu {ev.title}" in ds
    assert "Weitergabe" not in ds                                         # kein Webhook, keine Erinnerung
    ev.phone_mode, ev.name_display = models.PHONE_OPTIONAL, models.NAME_SHORT
    db.commit()
    ds = client.get(f"/datenschutz?e={ev.slug}").text
    assert "Handynummer (freiwillig)" in ds and "„Max M.“" in ds


def test_weitergabe_nur_wenn_eingerichtet(client, make_event, db):
    ev = make_event(reminder=True, phone_mode=models.PHONE_OPTIONAL)
    hook = models.Webhook(name="n8n", url="https://n8n.example.org/hook", secret="geheim", reminders=True)
    db.add(hook)
    db.commit()
    try:
        ds = client.get(f"/datenschutz?e={ev.slug}").text
        assert "Name und Schicht" in ds and "Erinnerung am Vortag" in ds and "WhatsApp" in ds
        ev.reminder = False
        db.commit()
        ds = client.get(f"/datenschutz?e={ev.slug}").text
        assert "Name und Schicht" in ds and "Erinnerung am Vortag</b>" not in ds
    finally:
        db.delete(hook)
        db.commit()


def test_entwurf_wird_nicht_verraten(client, make_event):
    ev = make_event(status=models.DRAFT)
    ds = client.get(f"/datenschutz?e={ev.slug}")
    assert ds.status_code == 200 and ev.title not in ds.text


def test_nur_admin_darf_aendern(client, make_user):
    from .conftest import PW, login
    u = make_user(role=models.ROLE_ORGA)
    login(client, u.email, PW)
    r = client.post("/admin/settings/legal", data={"imprint_url": "https://x.example.org/"}, follow_redirects=False)
    assert r.status_code in (403, 404)
    assert branding.get()["legal"]["imprint_url"] == ""
