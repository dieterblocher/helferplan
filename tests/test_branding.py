import pytest

from app import branding, models

from .conftest import PW, login, notfall

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture(autouse=True)
def _standard_branding():
    yield
    branding.remove_logo()
    with models.SessionLocal() as db:
        db.query(models.Setting).filter(models.Setting.key.startswith("brand_")).delete()
        db.commit()
    branding.invalidate()


def test_standard_ist_neutral(client):
    page = client.get("/").text
    assert "Mein Verein" in page and "/static/default-logo.svg" in page and "--brand: #2563EB" in page


def test_admin_setzt_name_farbe_logo(client, make_event):
    notfall(client)
    r = client.post("/admin/settings/branding", data={"name": "TSV Musterdorf", "title": "", "color": "#1041b7"},
                    files={"logo": ("wappen.png", PNG, "image/png")})
    assert r.status_code == 200 and "Aussehen gespeichert" in r.text
    ev = make_event()
    page = client.__class__(client.app).get(f"/e/{ev.slug}").text
    assert "TSV Musterdorf" in page and "--brand: #1041B7" in page and "/branding/logo?v=" in page
    assert "<title>" in page and "Helferplan TSV Musterdorf" in client.get("/").text
    logo = client.get("/branding/logo")
    assert logo.status_code == 200 and logo.headers["content-type"] == "image/png" and logo.content == PNG
    assert client.get("/favicon.ico").content == PNG


def test_helle_farbe_dunkle_schrift(client):
    notfall(client)
    client.post("/admin/settings/branding", data={"name": "", "title": "", "color": "#FFE600"})
    assert "--brand-ink: #1C2430" in client.get("/").text


def test_ungueltige_eingaben(client):
    notfall(client)
    assert client.post("/admin/settings/branding", data={"color": "blau"}).status_code == 400
    r = client.post("/admin/settings/branding", data={"color": ""},
                    files={"logo": ("x.svg", b"<svg onload=alert(1)>", "image/svg+xml")})
    assert r.status_code == 400 and "PNG, JPEG oder WebP" in r.text
    assert not branding.logo_file()
    r = client.post("/admin/settings/branding", data={"color": ""},
                    files={"logo": ("gross.png", PNG + b"\x00" * branding.MAX_LOGO_BYTES, "image/png")})
    assert r.status_code == 400 and "zu groß" in r.text


def test_logo_entfernen_und_nur_admin(client, make_user):
    notfall(client)
    client.post("/admin/settings/branding", data={"color": ""}, files={"logo": ("a.png", PNG, "image/png")})
    assert branding.logo_file()
    client.post("/admin/settings/branding", data={"color": "", "remove_logo": "1"})
    assert not branding.logo_file()
    u = make_user()
    login(client, u.email, PW)
    assert client.post("/admin/settings/branding", data={"name": "Gehackt"}).status_code == 403
