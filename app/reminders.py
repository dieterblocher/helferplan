"""Erinnerung am Vortag einer Schicht.

- Pro Event einschaltbar, mit Uhrzeit (Standard 18:00). Der Hintergrund-Job prüft alle 10 Minuten.
- Fällig: Schicht ist morgen, die Uhrzeit ist erreicht, der Eintrag wurde vor diesem Zeitpunkt
  angelegt und noch nicht erinnert. Wer sich erst danach einträgt, bekommt keine Erinnerung mehr
  (hat sich ja gerade selbst eingetragen). War der Container um 18:00 aus, wird bis Mitternacht nachgeholt.
- Kanäle: Mail an die (optionale) E-Mail-Adresse und POST an alle Webhooks mit „Erinnerungen“ –
  nur dort mit Handynummer, damit z. B. n8n eine WhatsApp/SMS schicken kann.
- Nur Events mit Status offen/geschlossen, nur Schichten mit Datum.
"""
import datetime as dt

from . import config, models, util, webhooks
from .util import log


def due_signups(db, now: dt.datetime) -> list[models.Signup]:
    tomorrow = now.date() + dt.timedelta(days=1)
    q = (db.query(models.Signup).join(models.Shift).join(models.Area).join(models.Event)
         .filter(models.Event.reminder.is_(True),
                 models.Event.status.in_([models.OPEN, models.CLOSED]),
                 models.Shift.date == tomorrow,
                 models.Signup.reminded_at.is_(None)))
    out = []
    for su in q.all():
        at = dt.datetime.combine(now.date(), su.shift.area.event.reminder_time)
        if now >= at and su.created_at < at:
            out.append(su)
    return out


def payload(su: models.Signup) -> dict:
    s, ev = su.shift, su.shift.area.event
    p = util.webhook_payload("erinnerung", ev, s, su.name, su.item)
    p.update(phone=su.phone or "", contact=ev.contact, location=ev.location)
    return p


def mail_text(su: models.Signup) -> tuple[str, str]:
    s, ev = su.shift, su.shift.area.event
    when = f"{util.fmt_day(s.date)}{', ' + s.time_text if s.time_text else ''}"
    subject = f"Erinnerung: morgen {s.area.name} – {ev.title}"
    lines = [f"Hallo {su.name.split()[0]},", "",
             f"kurze Erinnerung: Du bist morgen beim {ev.title} eingetragen.", "",
             f"  Bereich: {s.area.name}{' – ' + s.label if s.label else ''}",
             f"  Wann:    {when}"]
    if ev.location:
        lines.append(f"  Wo:      {ev.location}")
    if su.item:
        lines.append(f"  Mitbringen: {su.item}")
    lines += ["", "Danke, dass du hilfst! 🙌", ""]
    if ev.contact:
        lines.append(f"Falls du nicht kannst, melde dich bitte bei: {ev.contact}")
    lines += [f"Alle Schichten: {config.BASE_URL}/e/{ev.slug}", "",
              "Diese Mail kommt einmalig, weil du beim Eintragen deine Adresse angegeben hast. "
              "Die Adresse wird nach dem Event automatisch gelöscht."]
    return subject, "\n".join(lines)


def run(now: dt.datetime | None = None) -> int:
    """Fällige Erinnerungen verschicken. Gibt die Zahl der erinnerten Einträge zurück."""
    now = now or dt.datetime.now()
    with models.SessionLocal() as db:
        sus = due_signups(db, now)
        if not sus:
            return 0
        hooks = [h for h in db.query(models.Webhook).filter_by(active=True, reminders=True).all()]
        per_event: dict[int, list[str]] = {}
        for su in sus:
            ev = su.shift.area.event
            channels = []
            if su.email and util.mail_configured():
                subject, body = mail_text(su)
                if util.send_mail(su.email, subject, body):
                    channels.append("Mail")
            p = payload(su)
            for h in hooks:
                if h.applies_to(ev.id) and webhooks.reminder_allowed(h):
                    if webhooks.deliver(db, h, p).ok:
                        channels.append("Webhook")
            su.reminded_at = now
            per_event.setdefault(ev.id, []).append(f"{su.name} ({'+'.join(dict.fromkeys(channels)) or '–'})")
        for ev_id, names in per_event.items():
            ev = db.get(models.Event, ev_id)
            util.add_log(db, ev, "erinnerung", f"Erinnerung für morgen: {', '.join(names)}")
        db.commit()
    log.info("%d Erinnerungen verarbeitet", len(sus))
    return len(sus)
