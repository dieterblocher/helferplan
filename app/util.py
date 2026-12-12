import datetime as dt
import hashlib
import hmac
import logging
import smtplib
import ssl
import time
from collections import defaultdict, deque
from email.message import EmailMessage

import httpx
from fastapi import Request
from fastapi.templating import Jinja2Templates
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
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = config.SMTP_FROM, to, subject
    msg.set_content(body)
    try:
        ctx = ssl.create_default_context()
        if config.SMTP_SECURITY == "ssl":
            smtp = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=ctx, timeout=15)
        else:
            smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
        with smtp:
            if config.SMTP_SECURITY == "starttls":
                smtp.starttls(context=ctx)
            if config.SMTP_USER:
                smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
            smtp.send_message(msg)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Mail an %s fehlgeschlagen: %s", to, e)
        return False


def webhook_payload(action: str, event: models.Event, shift: models.Shift, name: str, item: str = "") -> dict:
    return {
        "action": action,
        "event_id": event.id,
        "event": event.title,
        "event_url": f"{config.BASE_URL}/e/{event.slug}",
        "area": shift.area.name,
        "date": shift.date.isoformat() if shift.date else None,
        "day": fmt_day(shift.date),
        "time": shift.time_text,
        "label": shift.label,
        "name": name,
        "item": item,
        "taken": len(shift.signups),
        "slots": shift.slots,
    }


def phone_reference_date(ev: models.Event) -> dt.date | None:
    """Ab wann die Lösch-Frist läuft: letzter Event-Tag. Gibt es nur Schichten ohne Datum
    („Allgemein / vorab“), zählt der letzte Eintrag – sonst würden die Nummern nie gelöscht."""
    if ev.last_date:
        return ev.last_date
    stamps = [su.created_at for s in ev.shifts for su in s.signups]
    return max(stamps).date() if stamps else None


def cleanup_phones(db: Session) -> int:
    """Handynummern nach Ablauf der Frist löschen."""
    today = dt.date.today()
    n = 0
    for ev in db.query(models.Event).all():
        last = phone_reference_date(ev)
        if not last or ev.phone_retention_days <= 0:
            continue
        if today > last + dt.timedelta(days=ev.phone_retention_days):
            for s in ev.shifts:
                for su in s.signups:
                    if su.phone:
                        su.phone = None
                        n += 1
    if n:
        db.commit()
        log.info("%d Handynummern gelöscht", n)
    return n


templates = Jinja2Templates(directory=str(__import__("pathlib").Path(__file__).parent / "templates"))
templates.env.globals.update(
    fmt_day=fmt_day, day_key=day_key, display_name=display_name, overview_days=overview_days, version=VERSION, brand=lambda: __import__('app.branding', fromlist=['get']).get(), git_commit=GIT_COMMIT,
    shift_state=shift_state, config=config, models=models,
)
templates.env.filters["dt"] = lambda v, f="%d.%m.%Y %H:%M": v.strftime(f) if v else ""
