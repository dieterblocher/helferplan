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


def test_anleitung_hochladen_und_herunterladen(client, make_user, make_event):
    from app import branding
    from .conftest import PW, login, notfall
    pdf = b"%PDF-1.4\n% Testanleitung\n%%EOF\n"
    notfall(client)
    r = client.post("/admin/settings/guide", files={"guide": ("x.pdf", b"kein pdf", "application/pdf")})
    assert r.status_code == 400 and "als PDF" in r.text
    r = client.post("/admin/settings/guide", files={"guide": ("anleitung.pdf", pdf, "application/pdf")})
    assert "Anleitung hochgeladen" in r.text and "📘 Anleitung" in r.text
    try:
        orga = client.__class__(client.app)
        login(orga, make_user(events=[make_event()]).email, PW)
        assert "📘 Anleitung" in orga.get("/admin").text
        r = orga.get("/admin/anleitung")
        assert r.status_code == 200 and r.content == pdf and r.headers["content-type"] == "application/pdf"
        assert "inline" in r.headers["content-disposition"]
        assert orga.post("/admin/settings/guide", data={"remove_guide": "1"}).status_code == 403   # nur Admin
        assert client.__class__(client.app).get("/admin/anleitung", follow_redirects=False).status_code == 303  # ohne Login
    finally:
        r = client.post("/admin/settings/guide", data={"remove_guide": "1"}, files={"guide": ("", b"", "application/octet-stream")})
    assert "Anleitung entfernt" in r.text and branding.guide_file() is None
    assert client.get("/admin/anleitung").status_code == 404
