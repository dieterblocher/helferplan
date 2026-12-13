"""Orga-/Admin-Zugänge: Passwörter, Sitzung, Rechte, Links zum Passwort setzen.

Helfer haben bewusst kein Konto, das hier betrifft nur /admin.

- Passwörter: scrypt (Standardbibliothek), Format  scrypt$n$r$p$salt$hash
- Sitzung: request.session["uid"] + ["pv"] (Fingerabdruck des Passwort-Hashes).
  Ändert sich das Passwort, sind alle anderen Sitzungen dieses Benutzers ungültig.
- Notfall-Zugang: ADMIN_PASSWORD aus der Umgebung (ohne E-Mail) → session["admin"] = True
- Links zum Passwort setzen: signiert (itsdangerous), enthalten den Fingerabdruck des
  aktuellen Passwort-Hashes → nach Benutzung automatisch ungültig. Keine eigene Tabelle nötig.
"""
import base64
import datetime as dt
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from . import config, models

MIN_PASSWORD = 10
RESET_MAX_AGE = 3600            # Passwort vergessen: 1 Stunde
INVITE_MAX_AGE = 7 * 24 * 3600  # Einladung (noch kein Passwort): 7 Tage

_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(h)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              dklen=len(base64.b64decode(h)))
        return hmac.compare_digest(calc, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(8))


def burn_time(password: str) -> None:
    """Bei unbekannter E-Mail trotzdem rechnen, damit die Antwortzeit nichts verrät."""
    verify_password(password, _DUMMY_HASH)


def fingerprint(password_hash: str) -> str:
    return hashlib.sha256(("pv:" + password_hash).encode()).hexdigest()[:16]


def password_problem(pw: str, pw2: str) -> str:
    if len(pw) < MIN_PASSWORD:
        return f"Das Passwort muss mindestens {MIN_PASSWORD} Zeichen haben."
    if pw != pw2:
        return "Die beiden Passwörter stimmen nicht überein."
    return ""


def norm_email(email: str) -> str:
    return email.strip().lower()


# ---------------------------------------------------------------- Links zum Passwort setzen
_serializer = URLSafeTimedSerializer(config.SECRET_KEY, salt="helferplan-passwort")


def make_reset_token(user: models.User) -> str:
    return _serializer.dumps({"u": user.id, "p": fingerprint(user.password_hash)})


def reset_url(user: models.User) -> str:
    return f"{config.BASE_URL}/admin/reset/{make_reset_token(user)}"


def user_from_token(db: Session, token: str) -> models.User | None:
    try:
        data, ts = _serializer.loads(token, max_age=INVITE_MAX_AGE, return_timestamp=True)
    except (BadSignature, SignatureExpired):
        return None
    user = db.get(models.User, data.get("u"))
    if not user or not user.active or data.get("p") != fingerprint(user.password_hash):
        return None
    # Wer schon ein Passwort hat (= „vergessen“), bekommt nur 1 Stunde
    age = (dt.datetime.now(dt.timezone.utc) - ts).total_seconds()
    if user.password_hash and age > RESET_MAX_AGE:
        return None
    return user


# ---------------------------------------------------------------- Sitzung & Rechte
@dataclass
class Actor:
    """Wer gerade im Admin eingeloggt ist: ein Benutzer oder der Notfall-Zugang."""
    user: models.User | None = None
    event_ids: set[int] = field(default_factory=set)

    @property
    def is_admin(self) -> bool:
        return self.user is None or self.user.is_admin

    @property
    def label(self) -> str:
        return self.user.label if self.user else "Notfall-Admin"

    @property
    def id(self) -> int | None:
        return self.user.id if self.user else None

    def can(self, ev: models.Event) -> bool:
        return self.is_admin or ev.id in self.event_ids


def login_session(request: Request, user: models.User) -> None:
    request.session.clear()
    request.session["uid"] = user.id
    request.session["pv"] = fingerprint(user.password_hash)


def current_actor(request: Request, db: Session) -> Actor | None:
    if request.session.get("admin") and config.ADMIN_PASSWORD:
        return Actor()
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(models.User, uid)
    if not user or not user.active or request.session.get("pv") != fingerprint(user.password_hash):
        request.session.clear()
        return None
    return Actor(user=user, event_ids={e.id for e in user.events})


# ---------------------------------------------------------------- CSRF (Admin-Formulare)
CSRF_KEY = "csrf"
CSRF_FIELD = "csrf"
CSRF_HEADER = "X-CSRF-Token"


def csrf_token(request: Request) -> str:
    """Zufälliges Token pro Sitzung, wird beim ersten Formular angelegt.
    Nach dem Login (session.clear) gibt es ein neues."""
    tok = request.session.get(CSRF_KEY)
    if not tok:
        tok = request.session[CSRF_KEY] = secrets.token_urlsafe(32)
    return tok


async def csrf_protect(request: Request) -> None:
    """Router-Abhängigkeit für /admin: jeder POST braucht das Token aus der eigenen Sitzung –
    im Formularfeld „csrf“ oder im Header X-CSRF-Token. Fremde Seiten kennen es nicht."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    sent = request.headers.get(CSRF_HEADER, "")
    if not sent:
        form = await request.form()  # wird zwischengespeichert, die Route liest dasselbe Formular
        sent = str(form.get(CSRF_FIELD, ""))
    expected = request.session.get(CSRF_KEY, "")
    if not (expected and sent and secrets.compare_digest(sent, expected)):
        raise HTTPException(403, "Das Formular ist abgelaufen oder kam nicht von dieser Seite. "
                                 "Bitte die Seite neu laden und nochmal versuchen.")
