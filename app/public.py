import datetime as dt
import secrets
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from . import auth, config, models, util, webhooks

router = APIRouter()

TOKEN_COOKIE = "hp_t"
NAME_COOKIE = "hp_name"
COOKIE_AGE = 3 * 365 * 24 * 3600


def _is_admin(request: Request, db: Session, ev: models.Event) -> bool:
    """Eingeloggt im Admin und für dieses Event zuständig (Vorschau von Entwürfen, kein PIN nötig)."""
    if not hasattr(request.state, "can_edit"):
        actor = auth.current_actor(request, db)
        request.state.can_edit = bool(actor and actor.can(ev))
    return request.state.can_edit


class EventNotPublic(Exception):
    """Event existiert, ist aber (noch/nicht mehr) nicht öffentlich → lesbare Hinweisseite statt 404-Text."""
    def __init__(self, ev: models.Event):
        self.title, self.status = ev.title, ev.status


def _get_event(db: Session, slug: str, request: Request) -> models.Event:
    ev = db.query(models.Event).filter_by(slug=slug).first()
    if not ev:
        raise HTTPException(404)
    if ev.status in (models.DRAFT, models.ARCHIVED) and not _is_admin(request, db, ev):
        raise EventNotPublic(ev)
    return ev


def _err_qs(msg: str) -> str:
    """Fehlertext für die Weiterleitung ohne JS – signiert, damit niemand per Link eigenen Text einblenden kann."""
    return f"err={quote(msg)}&es={util.sign(msg)}"


def _err_from_query(request: Request) -> str:
    msg = request.query_params.get("err", "")
    return msg if msg and util.sign(msg) == request.query_params.get("es") else ""


def _token(request: Request) -> str:
    return request.cookies.get(TOKEN_COOKIE, "")


def _pin_ok(request: Request, db: Session, ev: models.Event) -> bool:
    if not ev.pin or _is_admin(request, db, ev):
        return True
    return request.cookies.get(f"hp_pin_{ev.id}") == util.pin_cookie_value(ev)


def _set_cookies(resp: Response, token: str, name: str | None = None) -> None:
    kw = dict(max_age=COOKIE_AGE, httponly=True, samesite="lax", secure=config.COOKIE_SECURE)
    resp.set_cookie(TOKEN_COOKIE, token, **kw)
    if name is not None:
        resp.set_cookie(NAME_COOKIE, quote(name), **kw)


def _remembered_name(request: Request) -> str:
    from urllib.parse import unquote
    return unquote(request.cookies.get(NAME_COOKIE, ""))


def _card(request: Request, ev: models.Event, shift: models.Shift, *, msg: str = "", error: str = "",
          token: str | None = None, name: str | None = None, cal: bool = False) -> HTMLResponse:
    return util.templates.TemplateResponse(request, "_shift.html", {
        "ev": ev, "shift": shift, "my_token": token if token is not None else _token(request),
        "can_signup": ev.signup_open(), "msg": msg, "error": error, "ask_email": _ask_email(ev),
        "name_default": name if name is not None else _remembered_name(request),
        "open_form": bool(error), "cal": cal,
    })


def _ask_email(ev: models.Event) -> bool:
    """E-Mail nur abfragen, wenn sie auch benutzt wird: Erinnerung an und Mailversand eingerichtet."""
    return ev.email_mode == models.EMAIL_OPTIONAL and ev.reminder and util.mail_configured()


@router.get("/e/{slug}", response_class=HTMLResponse)
def event_page(slug: str, request: Request, mine: int = 0, ansicht: str = "", db: Session = Depends(models.get_db)):
    ev = _get_event(db, slug, request)
    if not _pin_ok(request, db, ev):
        return util.templates.TemplateResponse(request, "pin.html", {"ev": ev, "error": ""})
    token = _token(request)
    days = []
    for d in ev.dates:
        blocks = []
        for area in ev.areas:
            shifts = [s for s in area.shifts if s.date == d]
            if mine:
                shifts = [s for s in shifts if token and any(su.token == token for su in s.signups)]
            if shifts:
                blocks.append((area, shifts))
        if blocks:
            days.append((d, blocks))
    my_count = sum(1 for s in ev.shifts for su in s.signups if token and su.token == token)
    open_total = sum(s.free for s in ev.shifts)
    return util.templates.TemplateResponse(request, "event.html", {
        "ev": ev, "days": days, "mine": mine, "my_token": token, "my_count": my_count,
        "can_signup": ev.signup_open(), "name_default": _remembered_name(request), "ask_email": _ask_email(ev),
        "open_total": open_total, "is_admin": _is_admin(request, db, ev),
        # Standard ist die kompakte Übersicht; die Liste (zum Eintragen) mit ?ansicht=liste
        "overview": ansicht != "liste" and not mine, "err": _err_from_query(request),
    })


@router.post("/e/{slug}/pin", response_class=HTMLResponse)
def submit_pin(slug: str, request: Request, pin: str = Form(""), db: Session = Depends(models.get_db)):
    ev = _get_event(db, slug, request)
    ip = util.client_ip(request)
    if not util.rate_limiter.allow("pin:" + ip):
        return util.templates.TemplateResponse(request, "pin.html", {"ev": ev, "error": "Zu viele Versuche, bitte später nochmal."}, status_code=429)
    if pin.strip().casefold() != ev.pin.strip().casefold():
        return util.templates.TemplateResponse(request, "pin.html", {"ev": ev, "error": "Code stimmt nicht."}, status_code=403)
    resp = RedirectResponse(f"/e/{ev.slug}", status_code=303)
    resp.set_cookie(f"hp_pin_{ev.id}", util.pin_cookie_value(ev), max_age=COOKIE_AGE, httponly=True,
                    samesite="lax", secure=config.COOKIE_SECURE)
    return resp


@router.post("/e/{slug}/s/{shift_id}", response_class=HTMLResponse)
def signup(slug: str, shift_id: int, request: Request, bg: BackgroundTasks,
           vorname: str = Form(""), nachname: str = Form(""),
           name: str = Form(""),  # alte Seiten im Browser-Cache: ein Feld für den ganzen Namen
           phone: str = Form(""), email: str = Form(""), item: str = Form(""),
           comment: str = Form(""), website: str = Form(""),  # Honeypot
           db: Session = Depends(models.get_db)):
    ev = _get_event(db, slug, request)
    shift = db.get(models.Shift, shift_id)
    if not shift or shift.area.event_id != ev.id:
        raise HTTPException(404)
    htmx = request.headers.get("HX-Request") == "true"
    vorname, nachname = " ".join(vorname.split())[:60], " ".join(nachname.split())[:60]
    split = bool(vorname or nachname)
    if split:
        remember = f"{vorname}\t{nachname}"          # fürs Formular und das Cookie
        name = f"{vorname} {nachname}".strip()
    else:
        name = " ".join(name.split())[:120]
        remember = name

    def fail(err: str, code: int = 400):
        if htmx:
            return _card(request, ev, shift, error=err, name=remember)
        return RedirectResponse(f"/e/{ev.slug}?ansicht=liste&{_err_qs(err)}#s{shift.id}", status_code=303)

    if not _pin_ok(request, db, ev):
        return fail("Bitte Seite neu laden und Code eingeben.")
    if website:  # Bot
        return fail("Eintrag nicht möglich.")
    if not ev.signup_open():
        return fail("Eintragen ist für dieses Event nicht (mehr) möglich.")
    ip = util.client_ip(request)
    if not util.rate_limiter.allow("act:" + ip):
        return fail("Zu viele Einträge in kurzer Zeit – bitte etwas warten.")
    phone = phone.strip()[:60]
    item = item.strip()[:200]
    comment = comment.strip()[:300]
    if split and not (vorname and nachname):
        return fail("Bitte Vor- und Nachnamen eintragen.")
    if split and ev.name_display != models.NAME_FULL and len(nachname.rstrip(".")) < 2:
        return fail("Bitte den ganzen Nachnamen eintragen – öffentlich wird er sowieso abgekürzt.")
    if len(name) < 2:
        return fail("Bitte deinen Namen eintragen.")
    if ev.phone_mode == models.PHONE_OFF:
        phone = ""
    if ev.phone_mode == models.PHONE_REQUIRED and not phone:
        return fail("Bitte deine Handynummer angeben.")
    phone = util.norm_phone(phone)
    if phone is None:
        return fail(util.PHONE_ERROR)
    email = email.strip()[:200] if _ask_email(ev) else ""
    if email and not util.EMAIL_RE.match(email):
        return fail("Die E-Mail-Adresse sieht nicht richtig aus.")
    if shift.area.ask_item and not item:
        return fail(f"Bitte ausfüllen: {shift.area.item_label}")
    if shift.full:
        return fail("Diese Schicht ist leider schon voll.")
    if any(util.norm_name(su.name) == util.norm_name(name) for su in shift.signups):
        return fail(f"{name} ist hier schon eingetragen.")

    token = _token(request) or secrets.token_urlsafe(24)
    su = models.Signup(shift=shift, name=name, phone=phone or None, email=email or None, item=item, comment=comment, token=token)
    db.add(su)
    detail = f"{name} → {shift.area.name}, {util.fmt_day(shift.date, True)} {shift.time_text} {shift.label}".strip()
    if item:
        detail += f" ({item})"
    util.add_log(db, ev, "eingetragen", detail, ip)
    db.commit()
    db.refresh(shift)

    # Zwei gleichzeitige Einträge in den letzten Platz: beide haben oben „nicht voll“ gesehen.
    # Wer später gespeichert wurde (höhere id), fliegt wieder raus.
    if su.id not in sorted(x.id for x in shift.signups)[:shift.slots]:
        db.delete(su)
        util.add_log(db, ev, "zurückgenommen", f"{name} ← {shift.area.name}: Schicht war gerade voll", ip)
        db.commit()
        db.refresh(shift)
        return fail("Schade – gerade eben hat sich jemand anderes den letzten Platz geschnappt.")

    warn = ""
    mine = [s for s in ev.shifts if s.id != shift.id and any(x.token == token for x in s.signups)]
    clash = [s for s in mine if s.overlaps(shift)]
    if clash:
        c = clash[0]
        warn = f"Hinweis: überschneidet sich mit deiner Schicht {c.area.name} {c.time_text}."
    bg.add_task(webhooks.dispatch, ev.id, util.webhook_payload("eingetragen", ev, shift, name, item))

    if htmx:
        resp = _card(request, ev, shift, msg=warn or "Danke, du bist eingetragen! 🙌", token=token, name=remember,
                     cal=shift.date is not None)
    else:
        resp = RedirectResponse(f"/e/{ev.slug}?ansicht=liste#s{shift.id}", status_code=303)
    _set_cookies(resp, token, remember)
    return resp


@router.post("/e/{slug}/u/{signup_id}/delete", response_class=HTMLResponse)
def unsign(slug: str, signup_id: int, request: Request, bg: BackgroundTasks,
           db: Session = Depends(models.get_db)):
    ev = _get_event(db, slug, request)
    su = db.get(models.Signup, signup_id)
    if not su or su.shift.area.event_id != ev.id:
        raise HTTPException(404)
    shift = su.shift
    token = _token(request)
    htmx = request.headers.get("HX-Request") == "true"
    if not token or su.token != token:
        err = "Du kannst nur deine eigenen Einträge löschen."
        if htmx:
            return _card(request, ev, shift, error=err)
        raise HTTPException(403, err)
    err = ""
    if not ev.signup_open():
        err = "Austragen ist nicht mehr möglich – bitte bei der Orga melden."
    elif not util.rate_limiter.allow("act:" + util.client_ip(request)):
        err = "Zu viele Aktionen in kurzer Zeit – bitte etwas warten."
    if err:
        if htmx:
            return _card(request, ev, shift, error=err)
        return RedirectResponse(f"/e/{ev.slug}?ansicht=liste&{_err_qs(err)}#s{shift.id}", status_code=303)
    name, item = su.name, su.item
    util.add_log(db, ev, "ausgetragen",
                 f"{name} ← {shift.area.name}, {util.fmt_day(shift.date, True)} {shift.time_text} {shift.label}".strip(),
                 util.client_ip(request))
    db.delete(su)
    db.commit()
    db.refresh(shift)
    bg.add_task(webhooks.dispatch, ev.id, util.webhook_payload("ausgetragen", ev, shift, name, item))
    if htmx:
        return _card(request, ev, shift, msg="Du bist ausgetragen.")
    return RedirectResponse(f"/e/{ev.slug}?ansicht=liste#s{shift.id}", status_code=303)


VTIMEZONE_BERLIN = [
    "BEGIN:VTIMEZONE", "TZID:Europe/Berlin",
    "BEGIN:DAYLIGHT", "TZOFFSETFROM:+0100", "TZOFFSETTO:+0200", "TZNAME:CEST", "DTSTART:19700329T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "END:DAYLIGHT",
    "BEGIN:STANDARD", "TZOFFSETFROM:+0200", "TZOFFSETTO:+0100", "TZNAME:CET", "DTSTART:19701025T030000",
    "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "END:STANDARD",
    "END:VTIMEZONE",
]


def _ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _ics_duration(d: dt.timedelta) -> str:
    minutes = int(d.total_seconds() // 60)
    return f"-PT{minutes // 60}H{minutes % 60}M"


def _ics_alarms(ev: models.Event, s: models.Shift, summary: str) -> list[str]:
    """Erinnerungen im Kalender (Apple, Outlook; Google nimmt beim Import seine eigenen):
    am Vorabend zur Erinnerungs-Uhrzeit des Events und 2 Stunden vor Beginn."""
    start = dt.datetime.combine(s.date, s.start or dt.time(0))
    evening = dt.datetime.combine(s.date - dt.timedelta(days=1), ev.reminder_time or models.DEFAULT_REMINDER_TIME)
    before = [start - evening]
    if s.start:
        before.append(dt.timedelta(hours=2))
    out = []
    for i, d in enumerate(before):
        if i == 0 and s.start and d <= dt.timedelta(hours=2):
            continue                                     # Vorabend läge nach der 2-h-Erinnerung
        text = "Morgen" if i == 0 else "In 2 Stunden"
        out += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_escape(f'{text}: {summary}')}",
                f"TRIGGER:{_ics_duration(d)}", "END:VALARM"]
    return out


@router.get("/e/{slug}/meine.ics")
def my_ics(slug: str, request: Request, db: Session = Depends(models.get_db)):
    ev = _get_event(db, slug, request)
    token = _token(request)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//helferplan//DE", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_ics_escape(ev.title)}", *VTIMEZONE_BERLIN]
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for s in ev.shifts:
        for su in s.signups:
            if not token or su.token != token or not s.date:
                continue
            summary = f"{s.area.name}{' – ' + s.label if s.label else ''} ({ev.title})"
            lines += ["BEGIN:VEVENT", f"UID:helferplan-{su.id}@{config.BASE_URL.split('//')[-1]}", f"DTSTAMP:{stamp}"]
            if s.start:
                end = s.end or (dt.datetime.combine(s.date, s.start) + dt.timedelta(hours=1)).time()
                end_date = s.date if end > s.start else s.date + dt.timedelta(days=1)
                lines += [f"DTSTART;TZID=Europe/Berlin:{dt.datetime.combine(s.date, s.start):%Y%m%dT%H%M%S}",
                          f"DTEND;TZID=Europe/Berlin:{dt.datetime.combine(end_date, end):%Y%m%dT%H%M%S}"]
            else:
                lines += [f"DTSTART;VALUE=DATE:{s.date:%Y%m%d}",
                          f"DTEND;VALUE=DATE:{s.date + dt.timedelta(days=1):%Y%m%d}"]
            desc = f"Eingetragen als {su.name}." + (f" Mitbringen: {su.item}." if su.item else "")
            desc += f" {config.BASE_URL}/e/{ev.slug}"
            lines += [f"SUMMARY:{_ics_escape(summary)}", f"DESCRIPTION:{_ics_escape(desc)}"]
            if ev.location:
                lines.append(f"LOCATION:{_ics_escape(ev.location)}")
            lines += _ics_alarms(ev, s, summary)
            lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{ev.slug}-meine-schichten.ics"'})


@router.get("/datenschutz", response_class=HTMLResponse)
def privacy(request: Request, e: str = "", db: Session = Depends(models.get_db)):
    """Datenschutzhinweise (Art. 13 DSGVO), aus den tatsächlichen Einstellungen erzeugt.
    Mit ?e=<slug> passend zu einem Event (nur offen/geschlossen, damit kein Entwurf sichtbar wird)."""
    ev = db.query(models.Event).filter_by(slug=e).first() if e else None
    if ev and ev.status not in (models.OPEN, models.CLOSED):
        ev = None
    hooks = [h for h in db.query(models.Webhook).filter_by(active=True).all() if h.applies_to(ev.id if ev else None)]
    phone_hooks = [h for h in hooks if h.reminders and webhooks.reminder_allowed(h)]
    return util.templates.TemplateResponse(request, "datenschutz.html", {
        "ev": ev,
        "notify": bool(hooks or config.WEBHOOK_URL),
        "remind_phone": bool(phone_hooks) and (ev.reminder if ev else True),
        "remind_mail": (ev.reminder and _ask_email(ev)) if ev else util.mail_configured(),
        "cookie_years": COOKIE_AGE // (365 * 24 * 3600),
    })
