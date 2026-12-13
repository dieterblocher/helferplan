"""Gemeinsame Fixtures. Jeder Testlauf bekommt eine frische SQLite-DB in einem Temp-Ordner."""
import os
import re
import tempfile

_tmp = tempfile.mkdtemp(prefix="helferplan-test-")
os.environ.update(DATA_DIR=_tmp, ADMIN_PASSWORD="notfall-pw", SECRET_KEY="test-secret", COOKIE_SECURE="false",
                  BASE_URL="http://testserver", SMTP_HOST="", WEBHOOK_URL="")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, models, util  # noqa: E402
from app.main import app  # noqa: E402

PW = "geheimes-passwort-1"


def session_data(c: TestClient) -> dict:
    """Inhalt der (signierten) Admin-Session aus dem Cookie lesen."""
    import base64
    import json
    raw = c.cookies.get("hp_admin")
    if not raw:
        return {}
    payload = raw.split(".")[0]
    return json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4)))


class CsrfClient(TestClient):
    """Verhält sich wie ein Browser mit geöffnetem Admin-Formular: schickt bei POST /admin/…
    das CSRF-Token der eigenen Sitzung mit (holt vorher eins, falls noch keins da ist).
    Mit csrf=False wird es weggelassen – für Tests des Schutzes selbst."""

    def request(self, method, url, *args, csrf: bool = True, **kw):
        if csrf and method.upper() == "POST" and str(url).startswith("/admin"):
            tok = session_data(self).get("csrf")
            if not tok:
                super().request("GET", "/admin/login")
                tok = session_data(self).get("csrf")
            kw["headers"] = {"X-CSRF-Token": tok, **(kw.get("headers") or {})}
        return super().request(method, url, *args, **kw)

    def post(self, url, *args, csrf: bool = True, **kw):
        return self.request("POST", url, *args, csrf=csrf, **kw)


@pytest.fixture(scope="session", autouse=True)
def _app():
    with TestClient(app):  # Lifespan → init_db (Alembic)
        yield


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    util.rate_limiter.hits.clear()


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(util, "send_mail", lambda to, subject, body: sent.append((to, subject, body)) or True)
    return sent


def link_from(body: str) -> str:
    return re.search(r"http://testserver(/admin/reset/\S+)", body).group(1)


@pytest.fixture
def client():
    return CsrfClient(app)


@pytest.fixture
def db():
    with models.SessionLocal() as s:
        yield s


_n = 0


def _uniq(prefix: str) -> str:
    global _n
    _n += 1
    return f"{prefix}{_n}"


@pytest.fixture
def make_event(db):
    def make(status=models.OPEN, slots=2, **kw):
        title = _uniq("Fest ")
        ev = models.Event(title=title, slug=_uniq("fest-"), status=status, **kw)
        area = models.Area(name="Küche")
        area.shifts.append(models.Shift(slots=slots, label="Schicht A"))
        ev.areas.append(area)
        db.add(ev)
        db.commit()
        return ev
    return make


@pytest.fixture
def make_user(db):
    def make(role=models.ROLE_ORGA, events=(), password=PW, **kw):
        u = models.User(email=_uniq("user") + "@example.org", name=_uniq("Orga "), role=role,
                        password_hash=auth.hash_password(password) if password else "", **kw)
        u.events = list(events)
        db.add(u)
        db.commit()
        return u
    return make


def login(c: TestClient, email: str = "", password: str = PW):
    return c.post("/admin/login", data={"email": email, "password": password}, follow_redirects=False)


def notfall(c: TestClient):
    r = login(c, "", "notfall-pw")
    assert r.status_code == 303
    return c
