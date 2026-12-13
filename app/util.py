import datetime as dt
import hashlib
import hmac
import logging
import re
import smtplib
import ssl
import time
from collections import defaultdict, deque
from email.message import EmailMessage

import phonenumbers

import httpx
from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup
from sqlalchemy.orm import Session

from . import config, models
from .version import GIT_COMMIT, VERSION

log = logging.getLogger("helferplan")

WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
WEEKDAYS_SHORT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def fmt_day(d: dt.date | None, short: bool = False) -> str:
    if d is None:
        return "Allgemein" if short else "Allgemein / vorab"
    if short:
        return f"{WEEKDAYS_SHORT[d.weekday()]} {d:%d.%m.}"
    return f"{WEEKDAYS[d.weekday()]}, {d:%d.%m.%Y}"


def day_key(d: dt.date | None) -> str:
    return d.isoformat() if d else "allgemein"


def split_name(name: str) -> tuple[str, str]:
    """Gemerkter Name → (Vorname, Nachname) fürs Formular. Neu gemerkt mit Tab dazwischen,
    alte Cookies („Max Mustermann“) am ersten Leerzeichen getrennt."""
    name = (name or "").strip()
    if "\t" in name:
        first, _, last = name.partition("\t")
    else:
        first, _, last = name.partition(" ")
    return first.strip(), last.strip()


def display_name(name: str, mode: str) -> str:
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return ""
    if mode == models.NAME_FULL:
        return " ".join(parts)
    if mode == models.NAME_MASKED:
        return " ".join((p[:2] + "***") if len(p) > 2 else p for p in parts)
    # kurz: Vorname + Initiale(n) des Nachnamens
    if len(parts) == 1:
        return parts[0]
    return parts[0] + " " + "".join(p[0] + "." for p in parts[1:])


def overview_days(ev: models.Event) -> list[dict]:
    """Für die kompakte Übersicht: pro Tag die Bereiche mit ihren Schichten und Summen."""
    days = []
    for d in ev.dates:
        rows = [(a, [s for s in a.shifts if s.date == d]) for a in ev.areas]
        rows = [(a, ss) for a, ss in rows if ss]
        shifts = [s for _, ss in rows for s in ss]
        days.append({"date": d, "rows": rows, "slots": sum(s.slots for s in shifts),
                     "taken": sum(min(len(s.signups), s.slots) for s in shifts)})
    return days


def shift_state(s: models.Shift) -> str:
    n = len(s.signups)
    return "full" if n >= s.slots else ("part" if n else "empty")


def norm_name(name: str) -> str:
    return " ".join(name.split()).casefold()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


class RateLimiter:
    def __init__(self, count: int, window: int):
        self.count, self.window = count, window
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.count:
            return False
        q.append(now)
        return True


rate_limiter = RateLimiter(config.RATE_LIMIT_COUNT, config.RATE_LIMIT_WINDOW)


def pin_cookie_value(event: models.Event) -> str:
    msg = f"{event.id}:{event.pin}".encode()
    return hmac.new(config.SECRET_KEY.encode(), msg, hashlib.sha256).hexdigest()[:32]


def sign(text: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), ("msg:" + text).encode(), hashlib.sha256).hexdigest()[:16]


def add_log(db: Session, event: models.Event, action: str, detail: str, ip: str = "", actor: str = "") -> None:
    db.add(models.LogEntry(event_id=event.id, action=action, detail=detail, ip=ip, actor=actor))


SMTP_KEYS = ("host", "port", "security", "user", "password", "from")


def smtp_config() -> dict:
    """Wirksame SMTP-Einstellungen: aus der Admin-Oberfläche, wenn dort ein Server eingetragen ist,
    sonst aus den Umgebungsvariablen SMTP_*."""
    with models.SessionLocal() as db:
        st = models.get_settings(db, "smtp_")
    if st.get("smtp_host"):
        cfg = {k: st.get("smtp_" + k, "") for k in SMTP_KEYS}
        cfg["source"] = "admin"
    else:
        cfg = {"host": config.SMTP_HOST, "port": str(config.SMTP_PORT), "security": config.SMTP_SECURITY,
               "user": config.SMTP_USER, "password": config.SMTP_PASSWORD, "from": config.SMTP_FROM,
               "source": "env" if config.SMTP_HOST else ""}
    cfg["port"] = int(cfg["port"] or (465 if cfg["security"] == "ssl" else 587))
    cfg["security"] = cfg["security"] or "starttls"
    cfg["from"] = cfg["from"] or cfg["user"]
    return cfg


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_ERROR = "Die Handynummer sieht nicht richtig aus – bitte z. B. 0171 1234567 oder +49 171 1234567."


def norm_phone(raw: str) -> str | None:
    """Handynummer prüfen und einheitlich als +<Land><Nummer> (E.164) speichern, z. B. „0171 / 123 45-67“
    → „+491711234567“. Leer bleibt leer, None = kann nicht stimmen. Geprüft wird mit phonenumbers
    (Nummernpläne aller Länder, Python-Version von Googles libphonenumber); Nummern ohne „+“ gelten als
    aus PHONE_COUNTRY. Festnetz wird angenommen (die Orga kann anrufen, nur WhatsApp klappt dann nicht)."""
    s = (raw or "").strip()
    if not s:
        return ""
    if re.search(r"[^\d\s+()/.\-]", s) or "+" in s[1:]:   # keine Buchstaben (sonst „x6“ = Durchwahl)
        return None
    try:
        n = phonenumbers.parse(s, phonenumbers.region_code_for_country_code(int(config.PHONE_COUNTRY)))
    except (phonenumbers.NumberParseException, ValueError):
        return None
    if not phonenumbers.is_valid_number(n):
        return None
    return phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164)


def mail_configured() -> bool:
    cfg = smtp_config()
    return bool(cfg["host"] and cfg["from"])


def smtp_send(cfg: dict, to: str, subject: str, body: str) -> None:
    """Verschickt eine Text-Mail, wirft bei Fehlern (für den Test-Button im Admin)."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["from"], to, subject
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if cfg["security"] == "ssl":
        smtp = smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx, timeout=15)
    else:
        smtp = smtplib.SMTP(cfg["host"], cfg["port"], timeout=15)
    with smtp:
        if cfg["security"] == "starttls":
            smtp.starttls(context=ctx)
        if cfg["user"]:
            smtp.login(cfg["user"], cfg["password"])
        smtp.send_message(msg)


def send_mail(to: str, subject: str, body: str) -> bool:
    """Schickt eine Text-Mail. Ohne SMTP-Konfiguration wird der Inhalt nur geloggt."""
    cfg = smtp_config()
    if not (cfg["host"] and cfg["from"]):
        log.warning("SMTP nicht konfiguriert – Mail an %s nicht verschickt:\n%s\n%s", to, subject, body)
        return False
    try:
        smtp_send(cfg, to, subject, body)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Mail an %s fehlgeschlagen: %s", to, e)
        return False


def shift_info(shift: models.Shift) -> dict:
    return {
        "area": shift.area.name,
        "date": shift.date.isoformat() if shift.date else None,
        "day": fmt_day(shift.date),
        "time": shift.time_text,
        "label": shift.label,
        "taken": len(shift.signups),
        "slots": shift.slots,
    }


def webhook_payload(action: str, event: models.Event, shift: models.Shift, name: str, item: str = "",
                    by_admin: bool = False) -> dict:
    return {
        "action": action,
        "event_id": event.id,
        "event": event.title,
        "event_url": f"{config.BASE_URL}/e/{event.slug}",
        "channel": event.webhook_channel,
        "area": shift.area.name,
        "date": shift.date.isoformat() if shift.date else None,
        "day": fmt_day(shift.date),
        "time": shift.time_text,
        "label": shift.label,
        "name": name,
        "item": item,
        "taken": len(shift.signups),
        "slots": shift.slots,
        "by_admin": by_admin,
    }


def phone_reference_date(ev: models.Event) -> dt.date | None:
    """Ab wann die Lösch-Frist läuft: letzter Event-Tag. Gibt es nur Schichten ohne Datum
    („Allgemein / vorab“), zählt der letzte Eintrag – sonst würden die Nummern nie gelöscht."""
    if ev.last_date:
        return ev.last_date
    stamps = [su.created_at for s in ev.shifts for su in s.signups]
    return max(stamps).date() if stamps else None


def cleanup_phones(db: Session) -> int:
    """Handynummern und E-Mail-Adressen nach Ablauf der Frist löschen."""
    today = dt.date.today()
    n = 0
    for ev in db.query(models.Event).all():
        last = phone_reference_date(ev)
        if not last or ev.phone_retention_days <= 0:
            continue
        if today > last + dt.timedelta(days=ev.phone_retention_days):
            for s in ev.shifts:
                for su in s.signups:
                    if su.phone or su.email:
                        su.phone = su.email = None
                        n += 1
    if n:
        db.commit()
        log.info("Handynummern/E-Mails von %d Einträgen gelöscht", n)
    return n


def _static_version(name: str) -> str:
    """Fingerabdruck einer statischen Datei – ändert sich mit dem Inhalt, damit Browser nach
    einem Update nicht die alte Datei aus dem Cache nehmen (auch ohne neue Versionsnummer)."""
    p = __import__("pathlib").Path(__file__).parent / "static" / name
    return hashlib.sha256(p.read_bytes()).hexdigest()[:10] if p.is_file() else VERSION


STATIC_V = {"style.css": _static_version("style.css")}


@pass_context
def csrf_input(ctx) -> Markup:
    """Verstecktes Feld mit dem CSRF-Token der Admin-Sitzung (für jedes POST-Formular im Admin)."""
    from .auth import CSRF_FIELD, csrf_token
    return Markup(f'<input type="hidden" name="{CSRF_FIELD}" value="{csrf_token(ctx["request"])}">')


templates = Jinja2Templates(directory=str(__import__("pathlib").Path(__file__).parent / "templates"))
templates.env.globals.update(
    fmt_day=fmt_day, day_key=day_key, display_name=display_name, overview_days=overview_days, version=VERSION, brand=lambda: __import__('app.branding', fromlist=['get']).get(), git_commit=GIT_COMMIT,
    shift_state=shift_state, config=config, models=models, csrf_input=csrf_input, static_v=STATIC_V,
    split_name=split_name,
)
templates.env.filters["dt"] = lambda v, f="%d.%m.%Y %H:%M": v.strftime(f) if v else ""
