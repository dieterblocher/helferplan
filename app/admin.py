import csv
import datetime as dt
import hmac
import io
import re
from collections import defaultdict
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import Session

from . import auth, branding, config, models, util, webhooks

router = APIRouter(prefix="/admin", dependencies=[Depends(auth.csrf_protect)])


# ---------------------------------------------------------------- Zugriff
def require_actor(request: Request, db: Session = Depends(models.get_db)) -> auth.Actor:
    actor = auth.current_actor(request, db)
    if not actor:
        raise HTTPException(status_code=303, headers={"Location": "/admin/login"})
    request.state.actor = actor
    return actor


def require_superadmin(actor: auth.Actor = Depends(require_actor)) -> auth.Actor:
    if not actor.is_admin:
        raise HTTPException(403, "Nur für Admins.")
    return actor


AdminDep = Depends(require_actor)
SuperDep = Depends(require_superadmin)


def _check(request: Request, ev: models.Event) -> models.Event:
    """Orga-Benutzer sehen nur ihre Events – fremde gibt es für sie nicht (404)."""
    if not request.state.actor.can(ev):
        raise HTTPException(404)
    return ev


def _ev(db: Session, event_id: int, request: Request) -> models.Event:
    ev = db.get(models.Event, event_id)
    if not ev:
        raise HTTPException(404)
    return _check(request, ev)


def _get(db: Session, model, obj_id: int, request: Request):
    """Bereich/Schicht/Eintrag laden und prüfen, ob das zugehörige Event bearbeitet werden darf."""
    obj = db.get(model, obj_id)
    if not obj:
        raise HTTPException(404)
    ev = {models.Area: lambda o: o.event, models.Shift: lambda o: o.area.event,
          models.Signup: lambda o: o.shift.area.event}[model](obj)
    _check(request, ev)
    return obj


def _log(db: Session, request: Request, ev: models.Event, detail: str, action: str = "admin", ip: bool = True) -> None:
    util.add_log(db, ev, action, detail, util.client_ip(request) if ip else "", actor=request.state.actor.label)


def slugify(text: str) -> str:
    t = text.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return (t[:60].rstrip("-") or "event") + "-" + models.new_slug_suffix()


def _parse(fn, v: str, what: str):
    v = (v or "").strip()
    if not v:
        return None
    try:
        return fn(v)
    except ValueError:
        raise HTTPException(400, f"Ungültige Angabe bei {what}: {v}") from None


def parse_date(v: str) -> dt.date | None:
    return _parse(dt.date.fromisoformat, v, "Datum")


def parse_time(v: str) -> dt.time | None:
    return _parse(dt.time.fromisoformat, v, "Uhrzeit")


def parse_dt(v: str) -> dt.datetime | None:
    return _parse(dt.datetime.fromisoformat, v, "Datum/Uhrzeit")


def _back(ev_id: int, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/admin/e/{ev_id}{'#' + anchor if anchor else ''}", status_code=303)


def _redirect_msg(url: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"{url}?msg={quote(msg)}", status_code=303)


def render(request: Request, name: str, ctx: dict, status_code: int = 200):
    ctx.setdefault("actor", getattr(request.state, "actor", None))
    ctx.setdefault("msg", request.query_params.get("msg", ""))
    return util.templates.TemplateResponse(request, name, ctx, status_code=status_code)


# ---------------------------------------------------------------- Login / Passwort
@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return render(request, "admin/login.html", {"error": "", "email": ""})


@router.post("/login", response_class=HTMLResponse)
def login(request: Request, email: str = Form(""), password: str = Form(""), db: Session = Depends(models.get_db)):
    ip = util.client_ip(request)
    if not util.rate_limiter.allow("login:" + ip):
        return render(request, "admin/login.html", {"error": "Zu viele Versuche.", "email": email}, 429)
    email = auth.norm_email(email)
    if not email:
        # Notfall-Zugang: nur Passwort aus ADMIN_PASSWORD
        if config.ADMIN_PASSWORD and hmac.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode()):
            request.session.clear()
            request.session["admin"] = True
            util.log.info("Notfall-Login von %s", ip)
            return RedirectResponse("/admin", status_code=303)
    else:
        user = db.query(models.User).filter_by(email=email).first()
        if user and user.active and user.password_hash and auth.verify_password(password, user.password_hash):
            auth.login_session(request, user)
            user.last_login = dt.datetime.now()
            db.commit()
            util.log.info("Login %s von %s", user.email, ip)
            return RedirectResponse("/admin", status_code=303)
        if not user:
            auth.burn_time(password)
    return render(request, "admin/login.html", {"error": "E-Mail oder Passwort falsch.", "email": email}, 403)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


def _send_reset(user: models.User, invite: bool) -> None:
    link = auth.reset_url(user)
    hallo = f"Hallo {user.name}," if user.name else "Hallo,"
    if invite:
        subject = f"Einladung: {branding.get()['title']}"
        text = (f"{hallo}\n\ndu hast einen Orga-Zugang für den {branding.get()['title']} bekommen.\n"
                f"Über diesen Link legst du dein Passwort fest (7 Tage gültig):\n\n{link}\n\n"
                f"Danach meldest du dich unter {config.BASE_URL}/admin mit deiner E-Mail-Adresse {user.email} an.\n")
    else:
        subject = f"Passwort zurücksetzen: {branding.get()['title']}"
        text = (f"{hallo}\n\nüber diesen Link setzt du ein neues Passwort (1 Stunde gültig):\n\n{link}\n\n"
                "Wenn du das nicht angefordert hast, ignoriere diese Mail einfach – dein Passwort bleibt unverändert.\n")
    util.send_mail(user.email, subject, text)


@router.get("/forgot", response_class=HTMLResponse)
def forgot_form(request: Request):
    return render(request, "admin/forgot.html", {"sent": False, "error": ""})


@router.post("/forgot", response_class=HTMLResponse)
def forgot(request: Request, bg: BackgroundTasks, email: str = Form(""), db: Session = Depends(models.get_db)):
    if not util.rate_limiter.allow("forgot:" + util.client_ip(request)):
        return render(request, "admin/forgot.html", {"sent": False, "error": "Zu viele Versuche, bitte später nochmal."}, 429)
    user = db.query(models.User).filter_by(email=auth.norm_email(email)).first()
    if user and user.active:
        bg.add_task(_send_reset, user, not user.password_hash)
    # Immer dieselbe Antwort – verrät nicht, ob es die Adresse gibt
    return render(request, "admin/forgot.html", {"sent": True, "error": ""})


@router.get("/reset/{token}", response_class=HTMLResponse)
def reset_form(token: str, request: Request, db: Session = Depends(models.get_db)):
    user = auth.user_from_token(db, token)
    return render(request, "admin/reset.html", {"user": user, "token": token, "error": ""}, 200 if user else 400)


@router.post("/reset/{token}", response_class=HTMLResponse)
def reset(token: str, request: Request, password: str = Form(""), password2: str = Form(""),
          db: Session = Depends(models.get_db)):
    user = auth.user_from_token(db, token)
    if not user:
        return render(request, "admin/reset.html", {"user": None, "token": token, "error": ""}, 400)
    if err := auth.password_problem(password, password2):
        return render(request, "admin/reset.html", {"user": user, "token": token, "error": err}, 400)
    user.password_hash = auth.hash_password(password)
    user.last_login = dt.datetime.now()
    db.commit()
    auth.login_session(request, user)
    return _redirect_msg("/admin", "Passwort gespeichert – du bist angemeldet.")


@router.get("/account", response_class=HTMLResponse, dependencies=[AdminDep])
def account(request: Request):
    return render(request, "admin/account.html", {"error": ""})


@router.post("/account", dependencies=[AdminDep])
def save_account(request: Request, name: str = Form(""), db: Session = Depends(models.get_db)):
    actor = request.state.actor
    if actor.user:
        actor.user.name = name.strip()[:120]
        db.commit()
    return _redirect_msg("/admin/account", "Gespeichert.")


@router.post("/account/password", response_class=HTMLResponse, dependencies=[AdminDep])
def change_password(request: Request, current: str = Form(""), password: str = Form(""), password2: str = Form(""),
                    db: Session = Depends(models.get_db)):
    user = request.state.actor.user
    if not user:
        raise HTTPException(400, "Der Notfall-Zugang hat kein eigenes Passwort.")
    if not auth.verify_password(current, user.password_hash):
        return render(request, "admin/account.html", {"error": "Aktuelles Passwort stimmt nicht."}, 400)
    if err := auth.password_problem(password, password2):
        return render(request, "admin/account.html", {"error": err}, 400)
    user.password_hash = auth.hash_password(password)
    db.commit()
    auth.login_session(request, user)  # diese Sitzung bleibt, alle anderen sind abgemeldet
    return _redirect_msg("/admin/account", "Passwort geändert. Andere Geräte sind abgemeldet.")


# ---------------------------------------------------------------- Benutzer (nur Admin)
def _all_events(db: Session) -> list[models.Event]:
    events = db.query(models.Event).all()
    events.sort(key=lambda e: (models.STATUSES.index(e.status), -(e.first_date or dt.date.min).toordinal()))
    return events


@router.get("/users", response_class=HTMLResponse, dependencies=[SuperDep])
def users(request: Request, db: Session = Depends(models.get_db)):
    rows = db.query(models.User).order_by(models.User.name, models.User.email).all()
    return render(request, "admin/users.html", {"users": rows, "error": "", "mail_ok": util.mail_configured()})


@router.post("/users", response_class=HTMLResponse, dependencies=[SuperDep])
def create_user(request: Request, bg: BackgroundTasks, email: str = Form(""), name: str = Form(""),
                role: str = Form(models.ROLE_ORGA), db: Session = Depends(models.get_db)):
    email = auth.norm_email(email)
    err = ""
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        err = "Bitte eine gültige E-Mail-Adresse eintragen."
    elif db.query(models.User).filter_by(email=email).first():
        err = f"{email} gibt es schon."
    if err:
        rows = db.query(models.User).order_by(models.User.name, models.User.email).all()
        return render(request, "admin/users.html", {"users": rows, "error": err, "mail_ok": util.mail_configured()}, 400)
    user = models.User(email=email, name=name.strip()[:120],
                       role=role if role in models.ROLES else models.ROLE_ORGA)
    db.add(user)
    db.commit()
    bg.add_task(_send_reset, user, True)
    return _user_page(request, db, user, invite_link=auth.reset_url(user))


def _user_page(request: Request, db: Session, user: models.User, invite_link: str = ""):
    return render(request, "admin/user.html", {
        "u": user, "events": _all_events(db), "invite_link": invite_link, "mail_ok": util.mail_configured(),
        "is_self": request.state.actor.id == user.id,
    })


def _user(db: Session, user_id: int) -> models.User:
    user = db.get(models.User, user_id)
    if not user:
        raise HTTPException(404)
    return user


@router.get("/users/{user_id}", response_class=HTMLResponse, dependencies=[SuperDep])
def user_detail(user_id: int, request: Request, db: Session = Depends(models.get_db)):
    return _user_page(request, db, _user(db, user_id))


@router.post("/users/{user_id}", dependencies=[SuperDep])
def save_user(user_id: int, request: Request, name: str = Form(""), role: str = Form(models.ROLE_ORGA),
              active: str = Form(""), event_ids: list[int] = Form([]), db: Session = Depends(models.get_db)):
    user = _user(db, user_id)
    user.name = name.strip()[:120]
    if request.state.actor.id != user.id:  # sich selbst nicht aussperren
        user.role = role if role in models.ROLES else models.ROLE_ORGA
        user.active = bool(active)
    wanted = set(event_ids)
    user.events = [e for e in db.query(models.Event).all() if e.id in wanted]
    db.commit()
    return _redirect_msg(f"/admin/users/{user.id}", "Gespeichert.")


@router.post("/users/{user_id}/invite", response_class=HTMLResponse, dependencies=[SuperDep])
def invite_user(user_id: int, request: Request, bg: BackgroundTasks, db: Session = Depends(models.get_db)):
    user = _user(db, user_id)
    bg.add_task(_send_reset, user, not user.password_hash)
    return _user_page(request, db, user, invite_link=auth.reset_url(user))


@router.post("/users/{user_id}/delete", dependencies=[SuperDep])
def delete_user(user_id: int, request: Request, db: Session = Depends(models.get_db)):
    user = _user(db, user_id)
    if request.state.actor.id == user.id:
        return _redirect_msg(f"/admin/users/{user.id}", "Du kannst dich nicht selbst löschen.")
    db.delete(user)
    db.commit()
    return _redirect_msg("/admin/users", f"{user.label} gelöscht.")


# ---------------------------------------------------------------- Einstellungen (nur Admin)
def _settings_page(request: Request, db: Session, error: str = "", status: int = 200):
    from . import backup
    cfg = util.smtp_config()
    st = models.get_settings(db, "smtp_")
    return render(request, "admin/settings.html", {
        "cfg": cfg, "st": st, "has_password": bool(st.get("smtp_password")), "error": error,
        "br": branding.get(), "bk": backup.settings(), "backups": backup.list_backups(), "backup_hour": backup.BACKUP_HOUR,
    }, status)


@router.get("/settings", response_class=HTMLResponse, dependencies=[SuperDep])
def settings(request: Request, db: Session = Depends(models.get_db)):
    return _settings_page(request, db)


@router.post("/settings/branding", dependencies=[SuperDep])
async def save_branding(request: Request, db: Session = Depends(models.get_db)):
    form = await request.form()
    err = branding.save(db, str(form.get("name", "")), str(form.get("title", "")), str(form.get("color", "")))
    logo = form.get("logo")
    if not err and form.get("remove_logo"):
        branding.remove_logo()
    elif not err and logo is not None and getattr(logo, "filename", ""):
        err = branding.save_logo(await logo.read(branding.MAX_LOGO_BYTES + 1))
    if err:
        return _settings_page(request, db, err, 400)
    return _redirect_msg("/admin/settings", "Aussehen gespeichert.")


@router.post("/settings/legal", dependencies=[SuperDep])
def save_legal(request: Request, imprint_url: str = Form(""), privacy_url: str = Form(""), controller: str = Form(""),
               extra: str = Form(""), db: Session = Depends(models.get_db)):
    err = branding.save_legal(db, imprint_url, privacy_url, controller, extra)
    if err:
        return _settings_page(request, db, err, 400)
    util.log.info("Rechtliches geändert von %s", request.state.actor.label)
    return _redirect_msg("/admin/settings", "Impressum & Datenschutz gespeichert.")


@router.post("/settings/guide", dependencies=[SuperDep])
async def save_guide(request: Request, db: Session = Depends(models.get_db)):
    form = await request.form()
    f = form.get("guide")
    if form.get("remove_guide"):
        branding.remove_guide()
        return _redirect_msg("/admin/settings", "Anleitung entfernt.")
    if f is None or not getattr(f, "filename", ""):
        return _settings_page(request, db, "Bitte eine PDF-Datei auswählen.", 400)
    err = branding.save_guide(await f.read(branding.MAX_GUIDE_BYTES + 1))
    if err:
        return _settings_page(request, db, err, 400)
    return _redirect_msg("/admin/settings", "Anleitung hochgeladen – sie steht jetzt oben in der Leiste für alle Orga-Zugänge.")


@router.get("/anleitung", dependencies=[AdminDep])
def guide(request: Request):
    f = branding.guide_file()
    if not f:
        raise HTTPException(404)
    return FileResponse(f, media_type="application/pdf", filename="Helferplan-Anleitung.pdf",
                        content_disposition_type="inline")


@router.post("/settings/mail", dependencies=[SuperDep])
def save_mail_settings(request: Request, host: str = Form(""), port: str = Form(""), security: str = Form("starttls"),
                       user: str = Form(""), password: str = Form(""), clear_password: str = Form(""),
                       sender: str = Form(""), db: Session = Depends(models.get_db)):
    port = port.strip()
    if port and not port.isdigit():
        return _settings_page(request, db, "Port muss eine Zahl sein.", 400)
    vals = {"host": host.strip(), "port": port, "security": security if security in ("starttls", "ssl", "none") else "starttls",
            "user": user.strip(), "from": sender.strip()}
    for k, v in vals.items():
        models.set_setting(db, "smtp_" + k, v)
    if clear_password:
        models.set_setting(db, "smtp_password", "")
    elif password:  # leer = unverändert lassen
        models.set_setting(db, "smtp_password", password)
    db.commit()
    util.log.info("SMTP-Einstellungen geändert von %s", request.state.actor.label)
    return _redirect_msg("/admin/settings", "Mail-Einstellungen gespeichert.")


@router.post("/settings/mail/test", response_class=HTMLResponse, dependencies=[SuperDep])
def test_mail(request: Request, to: str = Form(""), db: Session = Depends(models.get_db)):
    to = auth.norm_email(to) or (request.state.actor.user.email if request.state.actor.user else "")
    cfg = util.smtp_config()
    if not to:
        return _settings_page(request, db, "Bitte eine Empfänger-Adresse angeben.", 400)
    if not (cfg["host"] and cfg["from"]):
        return _settings_page(request, db, "Erst Server und Absender eintragen und speichern.", 400)
    try:
        util.smtp_send(cfg, to, f"Testmail: {branding.get()['title']}",
                       f"Hallo,\n\ndiese Testmail kommt vom {branding.get()['title']} ({config.BASE_URL}).\n"
                       "Wenn du sie liest, funktioniert der Mailversand. 👍\n")
    except Exception as e:  # noqa: BLE001
        return _settings_page(request, db, f"Testmail an {to} fehlgeschlagen: {e}", 400)
    return _redirect_msg("/admin/settings", f"Testmail an {to} verschickt.")


@router.get("/settings/backup", dependencies=[SuperDep])
def backup_download(request: Request):
    """Aktuelle Kopie der DB zum Herunterladen (im laufenden Betrieb)."""
    import os
    import tempfile
    from pathlib import Path

    from starlette.background import BackgroundTask

    from . import backup
    from .version import VERSION
    fd, tmp = tempfile.mkstemp(prefix="helferplan-backup-", suffix=".db")
    os.close(fd)
    backup.write_backup(Path(tmp))
    util.log.info("Backup heruntergeladen von %s (%s)", request.state.actor.label, util.client_ip(request))
    return FileResponse(tmp, media_type="application/vnd.sqlite3",
                        filename=f"helferplan-v{VERSION}-{dt.datetime.now():%Y-%m-%d-%H%M}.db",
                        background=BackgroundTask(os.unlink, tmp))


@router.get("/settings/backups/{name}", dependencies=[SuperDep])
def backup_file(name: str, request: Request):
    from . import backup
    path = backup.backup_path(name)
    if not path:
        raise HTTPException(404)
    util.log.info("Nacht-Backup %s heruntergeladen von %s", name, request.state.actor.label)
    return FileResponse(path, media_type="application/vnd.sqlite3", filename=name)


@router.post("/settings/backup/now", dependencies=[SuperDep])
def backup_now(request: Request):
    from . import backup
    path = backup.run()
    if not path:
        return _redirect_msg("/admin/settings", "Backup fehlgeschlagen – siehe Status unten.")
    return _redirect_msg("/admin/settings", f"Backup {path.name} angelegt.")


@router.post("/settings/backup/config", dependencies=[SuperDep])
def backup_config(request: Request, keep_days: int = Form(14), notify: str = Form(""),
                  db: Session = Depends(models.get_db)):
    models.set_setting(db, "backup_keep_days", str(max(0, min(keep_days, 365))))
    models.set_setting(db, "backup_notify", "1" if notify else "0")
    db.commit()
    return _redirect_msg("/admin/settings", "Backup-Einstellungen gespeichert.")


# ---------------------------------------------------------------- Webhooks (nur Admin)
@router.get("/webhooks", response_class=HTMLResponse, dependencies=[SuperDep])
def webhook_list(request: Request, db: Session = Depends(models.get_db)):
    hooks = db.query(models.Webhook).order_by(models.Webhook.name, models.Webhook.id).all()
    return render(request, "admin/webhooks.html", {"hooks": hooks, "env_url": config.WEBHOOK_URL, "error": ""})


def _hook_form(url: str) -> str:
    url = url.strip()
    if not re.match(r"https?://\S+$", url):
        raise HTTPException(400, "Die Adresse muss mit http:// oder https:// beginnen.")
    return url


@router.post("/webhooks", dependencies=[SuperDep])
def create_webhook(request: Request, name: str = Form(""), url: str = Form(""), db: Session = Depends(models.get_db)):
    hook = models.Webhook(name=name.strip()[:120], url=_hook_form(url))
    db.add(hook)
    db.commit()
    return _redirect_msg(f"/admin/webhooks/{hook.id}", "Webhook angelegt – jetzt Events wählen und testen.")


def _hook(db: Session, hook_id: int) -> models.Webhook:
    hook = db.get(models.Webhook, hook_id)
    if not hook:
        raise HTTPException(404)
    return hook


@router.get("/webhooks/{hook_id}", response_class=HTMLResponse, dependencies=[SuperDep])
def webhook_detail(hook_id: int, request: Request, db: Session = Depends(models.get_db)):
    return render(request, "admin/webhook.html", {"hook": _hook(db, hook_id), "events": _all_events(db)})


@router.post("/webhooks/{hook_id}", dependencies=[SuperDep])
def save_webhook(hook_id: int, request: Request, name: str = Form(""), url: str = Form(""), secret: str = Form(""),
                 clear_secret: str = Form(""), active: str = Form(""), scope: str = Form("all"),
                 reminders: str = Form(""), event_ids: list[int] = Form([]), db: Session = Depends(models.get_db)):
    from . import webhooks
    hook = _hook(db, hook_id)
    hook.name, hook.url, hook.active = name.strip()[:120], _hook_form(url), bool(active)
    hook.all_events = scope != "some"
    wanted = set(event_ids)
    hook.events = [e for e in db.query(models.Event).all() if e.id in wanted]
    if clear_secret:
        hook.secret = ""
    elif secret:
        hook.secret = secret.strip()[:200]
    hook.reminders = bool(reminders)
    msg = "Gespeichert."
    if hook.reminders and not webhooks.reminder_allowed(hook):
        hook.reminders = False
        msg = "Gespeichert – Erinnerungen aber NICHT eingeschaltet: Die enthalten Handynummern und gehen nur an eine https-Adresse mit Geheimnis."
    db.commit()
    return _redirect_msg(f"/admin/webhooks/{hook.id}", msg)


@router.post("/webhooks/{hook_id}/test", dependencies=[SuperDep])
def test_webhook(hook_id: int, request: Request, db: Session = Depends(models.get_db)):
    from . import webhooks
    hook = _hook(db, hook_id)
    d = webhooks.deliver(db, hook, webhooks.test_payload(request.state.actor.label))
    msg = f"Test zugestellt (HTTP {d.status_code}, {d.duration_ms} ms)." if d.ok else f"Test fehlgeschlagen: {d.error}"
    return _redirect_msg(f"/admin/webhooks/{hook.id}", msg)


@router.post("/webhooks/{hook_id}/test-reminder", dependencies=[SuperDep])
def test_reminder_webhook(hook_id: int, request: Request, db: Session = Depends(models.get_db)):
    from . import webhooks
    hook = _hook(db, hook_id)
    if not webhooks.reminder_allowed(hook):
        return _redirect_msg(f"/admin/webhooks/{hook.id}", "Test fehlgeschlagen: Erinnerungen gehen nur an https mit Geheimnis.")
    d = webhooks.deliver(db, hook, webhooks.test_reminder_payload())
    msg = f"Test-Erinnerung zugestellt (HTTP {d.status_code})." if d.ok else f"Test fehlgeschlagen: {d.error}"
    return _redirect_msg(f"/admin/webhooks/{hook.id}", msg)


@router.post("/webhooks/{hook_id}/delete", dependencies=[SuperDep])
def delete_webhook(hook_id: int, db: Session = Depends(models.get_db)):
    hook = _hook(db, hook_id)
    db.delete(hook)
    db.commit()
    return _redirect_msg("/admin/webhooks", "Webhook gelöscht.")


# ---------------------------------------------------------------- Übersicht
@router.get("", response_class=HTMLResponse, dependencies=[AdminDep])
def dashboard(request: Request, db: Session = Depends(models.get_db)):
    actor = request.state.actor
    events = [e for e in db.query(models.Event).all() if actor.can(e)]
    events.sort(key=lambda e: (e.first_date or dt.date.max), reverse=True)
    groups = {s: [e for e in events if e.status == s] for s in models.STATUSES}
    return render(request, "admin/dashboard.html", {"groups": groups})


@router.post("/events", dependencies=[AdminDep])
def create_event(request: Request, title: str = Form(...), db: Session = Depends(models.get_db)):
    ev = models.Event(title=title.strip(), slug=slugify(title))
    if request.state.actor.user and not request.state.actor.is_admin:
        ev.orgas.append(request.state.actor.user)  # Orga legt an → darf es auch bearbeiten
    db.add(ev)
    db.flush()
    _log(db, request, ev, "Event angelegt")
    db.commit()
    return _back(ev.id)


# ---------------------------------------------------------------- Event bearbeiten
@router.get("/e/{event_id}", response_class=HTMLResponse, dependencies=[AdminDep])
def edit_event(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    all_shifts = [(s.id, f"{s.area.name} · {util.fmt_day(s.date, True)} {s.time_text} {s.label}".strip())
                  for s in ev.shifts]
    sus = [su for s in ev.shifts for su in s.signups]
    personal = {
        "phones": sum(1 for su in sus if su.phone),
        "emails": sum(1 for su in sus if su.email),
        "tokens": sum(1 for su in sus if su.token),
        "comments": sum(1 for su in sus if su.comment),
        "ips": sum(1 for lg in ev.logs if lg.ip),
    }
    hooks = [h for h in db.query(models.Webhook).filter_by(active=True, reminders=True).all() if h.applies_to(ev.id)]
    reminder_info = {"mail": util.mail_configured(), "hooks": hooks,
                     "sent": sum(1 for su in sus if su.reminded_at)}
    return render(request, "admin/event.html", {
        "ev": ev, "public_url": f"{config.BASE_URL}/e/{ev.slug}", "all_shifts": all_shifts, "personal": personal,
        "reminder_info": reminder_info, "notify_on": _notify_on(request, ev),
        "notify_muted": ev.id in request.session.get(MUTE_KEY, []),
        "has_hooks": bool(config.WEBHOOK_URL) or any(
            h.applies_to(ev.id) for h in db.query(models.Webhook).filter_by(active=True)),
    })


@router.post("/e/{event_id}/settings", dependencies=[AdminDep])
def save_settings(event_id: int, request: Request, title: str = Form(...), location: str = Form(""),
                  description: str = Form(""), status: str = Form(models.DRAFT),
                  name_display: str = Form(models.NAME_SHORT), phone_mode: str = Form(models.PHONE_OPTIONAL),
                  pin: str = Form(""), signup_deadline: str = Form(""), phone_retention_days: int = Form(90),
                  contact: str = Form(""), email_mode: str = Form(models.EMAIL_OFF), reminder: str = Form(""),
                  reminder_time: str = Form(""), webhook_channel: str = Form(""),
                  db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    ev.title, ev.location, ev.description, ev.contact = title.strip(), location.strip(), description.strip(), contact.strip()
    old_status = ev.status
    if status in models.STATUSES:
        ev.status = status
    if name_display in models.NAME_MODES:
        ev.name_display = name_display
    if phone_mode in models.PHONE_MODES:
        ev.phone_mode = phone_mode
    ev.pin = pin.strip()
    ev.signup_deadline = parse_dt(signup_deadline)
    ev.phone_retention_days = max(0, phone_retention_days)
    if email_mode in models.EMAIL_MODES:
        ev.email_mode = email_mode
    ev.reminder = bool(reminder)
    ev.reminder_time = parse_time(reminder_time) or models.DEFAULT_REMINDER_TIME
    ev.webhook_channel = webhook_channel.strip()[:200]
    detail = "Einstellungen gespeichert"
    if ev.status != old_status:
        detail += f" (Status: {models.STATUS_LABELS[old_status]} → {models.STATUS_LABELS[ev.status]})"
    _log(db, request, ev, detail)
    db.commit()
    return _back(ev.id)


@router.post("/e/{event_id}/newlink", dependencies=[AdminDep])
def new_link(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    old = ev.slug
    ev.slug = slugify(ev.title)
    _log(db, request, ev, f"Neuer Link (alt: {old})")
    db.commit()
    return _redirect_msg(f"/admin/e/{ev.id}", "Neuer Link erzeugt – der alte funktioniert nicht mehr.")


@router.post("/e/{event_id}/copy", dependencies=[AdminDep])
def copy_event(event_id: int, request: Request, title: str = Form(...), first_date: str = Form(""),
               db: Session = Depends(models.get_db)):
    src = _ev(db, event_id, request)
    new_first = parse_date(first_date)
    delta = (new_first - src.first_date) if (new_first and src.first_date) else dt.timedelta(0)
    ev = models.Event(
        title=title.strip(), slug=slugify(title), location=src.location, description=src.description,
        status=models.DRAFT, name_display=src.name_display, phone_mode=src.phone_mode, pin=src.pin,
        phone_retention_days=src.phone_retention_days, contact=src.contact, email_mode=src.email_mode,
        reminder=src.reminder, reminder_time=src.reminder_time, webhook_channel=src.webhook_channel,
        signup_deadline=(src.signup_deadline + delta) if src.signup_deadline else None)
    for a in src.areas:
        na = models.Area(name=a.name, note=a.note, sort=a.sort, ask_item=a.ask_item, item_label=a.item_label,
                         count_hours=a.count_hours)
        for s in a.shifts:
            na.shifts.append(models.Shift(date=(s.date + delta) if s.date else None, start=s.start, end=s.end,
                                          slots=s.slots, label=s.label))
        ev.areas.append(na)
    # Orga-Zugänge übernehmen (fürs nächste Jahr meist dieselben Leute)
    ev.orgas = list(src.orgas)
    me = request.state.actor.user
    if me and not me.is_admin and me not in ev.orgas:
        ev.orgas.append(me)
    db.add(ev)
    db.flush()
    _log(db, request, ev, f"Kopiert von „{src.title}“")
    db.commit()
    return _back(ev.id)


@router.post("/e/{event_id}/delete", dependencies=[SuperDep])
def delete_event(event_id: int, request: Request, confirm: str = Form(""), db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    if confirm.strip() != ev.title:
        return _redirect_msg(f"/admin/e/{ev.id}", "Zum Löschen den Titel exakt eintippen.")
    db.delete(ev)
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/e/{event_id}/anonymize", dependencies=[AdminDep])
def anonymize_event(event_id: int, request: Request, confirm: str = Form(""), db: Session = Depends(models.get_db)):
    """Personenbezogene Daten außer Namen entfernen: Handy, Kommentar, Browser-Token, IPs im Protokoll.
    Namen und Mitbringsel bleiben (Statistik). Nur für archivierte Events, nicht umkehrbar."""
    ev = _ev(db, event_id, request)
    if ev.status != models.ARCHIVED:
        return _redirect_msg(f"/admin/e/{ev.id}", "Anonymisieren geht nur bei archivierten Events.")
    if not confirm:
        return _redirect_msg(f"/admin/e/{ev.id}", "Bitte das Häkchen zur Bestätigung setzen.")
    n = 0
    for s in ev.shifts:
        for su in s.signups:
            if su.phone or su.email or su.comment or su.token:
                n += 1
            su.phone, su.email, su.comment, su.token = None, None, "", ""
    for lg in ev.logs:
        lg.ip = ""
    _log(db, request, ev, f"Daten anonymisiert ({n} Einträge, IPs im Protokoll gelöscht)", ip=False)
    db.commit()
    return _redirect_msg(f"/admin/e/{ev.id}", "Daten anonymisiert.")


# ---------------------------------------------------------------- Bereiche
@router.post("/e/{event_id}/areas", dependencies=[AdminDep])
def add_area(event_id: int, request: Request, name: str = Form(...), db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    area = models.Area(name=name.strip(), sort=(max([a.sort for a in ev.areas], default=0) + 10))
    ev.areas.append(area)
    db.commit()
    return _back(ev.id, f"a{area.id}")


@router.post("/a/{area_id}", dependencies=[AdminDep])
def save_area(area_id: int, request: Request, name: str = Form(...), note: str = Form(""), sort: int = Form(0),
              ask_item: str = Form(""), item_label: str = Form("Was bringst du mit?"),
              count_hours: str = Form(""), db: Session = Depends(models.get_db)):
    area = _get(db, models.Area, area_id, request)
    area.name, area.note, area.sort = name.strip(), note.strip(), sort
    area.ask_item, area.count_hours = bool(ask_item), bool(count_hours)
    area.item_label = item_label.strip() or "Was bringst du mit?"
    db.commit()
    return _back(area.event_id, f"a{area.id}")


@router.post("/a/{area_id}/delete", dependencies=[AdminDep])
def delete_area(area_id: int, request: Request, db: Session = Depends(models.get_db)):
    area = _get(db, models.Area, area_id, request)
    ev_id = area.event_id
    if any(s.signups for s in area.shifts):
        return _redirect_msg(f"/admin/e/{ev_id}", "Bereich hat noch Einträge – erst austragen.")
    db.delete(area)
    db.commit()
    return _back(ev_id)


# ---------------------------------------------------------------- Schichten
@router.post("/a/{area_id}/shifts", dependencies=[AdminDep])
def add_shift(area_id: int, request: Request, date: str = Form(""), start: str = Form(""), end: str = Form(""),
              slots: int = Form(1), label: str = Form(""), db: Session = Depends(models.get_db)):
    area = _get(db, models.Area, area_id, request)
    s = models.Shift(date=parse_date(date), start=parse_time(start), end=parse_time(end),
                     slots=max(1, slots), label=label.strip())
    area.shifts.append(s)
    db.commit()
    return _back(area.event_id, f"a{area.id}")


def parse_duration(v: str) -> dt.timedelta:
    """„3,5“, „3.5“ oder „3:30“ → 3 h 30 min."""
    v = (v or "").strip().replace(",", ".")
    try:
        if ":" in v:
            h, m = v.split(":", 1)
            d = dt.timedelta(hours=int(h or 0), minutes=int(m or 0))
        else:
            d = dt.timedelta(minutes=round(float(v) * 60))
    except ValueError:
        raise HTTPException(400, f"Ungültige Schichtlänge: {v}") from None
    if not dt.timedelta(minutes=15) <= d <= dt.timedelta(hours=24):
        raise HTTPException(400, "Die Schichtlänge muss zwischen 15 Minuten und 24 Stunden liegen.")
    return d


def shift_blocks(start: dt.time, end: dt.time, length: dt.timedelta) -> list[tuple[dt.time, dt.time]]:
    """Zeitraum in Blöcke teilen; der letzte Block endet genau bei „bis“ (kann kürzer sein)."""
    base = dt.date(2000, 1, 1)
    a, b = dt.datetime.combine(base, start), dt.datetime.combine(base, end)
    if b <= a:
        raise HTTPException(400, "„Bis“ muss nach „Von“ liegen (über Mitternacht bitte einzeln anlegen).")
    out = []
    while a < b:
        nxt = min(a + length, b)
        out.append((a.time(), nxt.time()))
        a = nxt
    return out


@router.post("/a/{area_id}/shifts/bulk", dependencies=[AdminDep])
def add_shifts_bulk(area_id: int, request: Request, date: str = Form(""), date_to: str = Form(""),
                    start: str = Form(...), end: str = Form(...), length: str = Form(...), slots: int = Form(1),
                    label: str = Form(""), db: Session = Depends(models.get_db)):
    """Z. B. „Sa 08:00–22:00 in 3,5-h-Blöcken“, optional für mehrere Tage hintereinander."""
    area = _get(db, models.Area, area_id, request)
    d0, d1 = parse_date(date), parse_date(date_to)
    t0, t1 = parse_time(start), parse_time(end)
    if not (t0 and t1):
        raise HTTPException(400, "Bitte „Von“ und „Bis“ angeben.")
    if d1 and not d0:
        raise HTTPException(400, "Für „bis Tag“ bitte auch das Datum angeben.")
    if d0 and d1 and d1 < d0:
        raise HTTPException(400, "„bis Tag“ liegt vor dem Datum.")
    days = [d0 + dt.timedelta(days=i) for i in range(((d1 or d0) - d0).days + 1)] if d0 else [None]
    blocks = shift_blocks(t0, t1, parse_duration(length))
    if len(days) * len(blocks) > 60:
        raise HTTPException(400, f"Das wären {len(days) * len(blocks)} Schichten – höchstens 60 auf einmal.")
    label = label.strip()
    for d in days:
        for i, (a, b) in enumerate(blocks, start=1):
            area.shifts.append(models.Shift(date=d, start=a, end=b, slots=max(1, slots),
                                            label=label.replace("{n}", str(i)) if label else ""))
    _log(db, request, area.event, f"{len(days) * len(blocks)} Schichten angelegt in {area.name}")
    db.commit()
    return RedirectResponse(f"/admin/e/{area.event_id}?msg={quote(f'{len(days) * len(blocks)} Schichten angelegt.')}#a{area.id}",
                            status_code=303)


@router.post("/s/{shift_id}", dependencies=[AdminDep])
def save_shift(shift_id: int, request: Request, date: str = Form(""), start: str = Form(""), end: str = Form(""),
               slots: int = Form(1), label: str = Form(""), db: Session = Depends(models.get_db)):
    s = _get(db, models.Shift, shift_id, request)
    s.date, s.start, s.end = parse_date(date), parse_time(start), parse_time(end)
    s.slots, s.label = max(1, slots), label.strip()
    db.commit()
    return _back(s.area.event_id, f"a{s.area_id}")


@router.post("/s/{shift_id}/delete", dependencies=[AdminDep])
def delete_shift(shift_id: int, request: Request, db: Session = Depends(models.get_db)):
    s = _get(db, models.Shift, shift_id, request)
    ev_id, area_id = s.area.event_id, s.area_id
    if s.signups:
        return RedirectResponse(f"/admin/e/{ev_id}?msg={quote('Schicht hat noch Einträge.')}#a{area_id}", status_code=303)
    db.delete(s)
    db.commit()
    return _back(ev_id, f"a{area_id}")


MUTE_KEY = "mute_events"


def _notify_on(request: Request, ev: models.Event) -> bool:
    """Änderungen der Orga an die Webhooks melden? Nur bei öffentlichen Events (nicht im Entwurf/Archiv)
    und solange die Orga es für dieses Event nicht in ihrer Sitzung abgeschaltet hat."""
    return ev.status in (models.OPEN, models.CLOSED) and ev.id not in request.session.get(MUTE_KEY, [])


def _notify(request: Request, bg: BackgroundTasks, ev: models.Event, payload: dict) -> None:
    if _notify_on(request, ev):
        bg.add_task(webhooks.dispatch, ev.id, payload)


@router.post("/e/{event_id}/notify", dependencies=[AdminDep])
def toggle_notify(event_id: int, request: Request, on: str = Form(""), db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    muted = set(request.session.get(MUTE_KEY, []))
    if on:
        muted.discard(ev.id)
    else:
        muted.add(ev.id)
    request.session[MUTE_KEY] = sorted(muted)
    return _redirect_msg(f"/admin/e/{ev.id}", "Änderungen der Orga werden an die Webhooks gemeldet." if on
                         else "Änderungen der Orga werden für dieses Event nicht gemeldet (gilt für deine Sitzung).")


@router.post("/s/{shift_id}/signup", dependencies=[AdminDep])
def admin_signup(shift_id: int, request: Request, bg: BackgroundTasks, name: str = Form(...), phone: str = Form(""),
                 email: str = Form(""), item: str = Form(""), db: Session = Depends(models.get_db)):
    s = _get(db, models.Shift, shift_id, request)
    name = " ".join(name.split())[:120]
    email = email.strip()[:200]
    if email and not util.EMAIL_RE.match(email):
        raise HTTPException(400, "Die E-Mail-Adresse sieht nicht richtig aus.")
    phone = util.norm_phone(phone[:60])
    if phone is None:
        raise HTTPException(400, util.PHONE_ERROR)
    s.signups.append(models.Signup(name=name, phone=phone or None, email=email or None,
                                   item=item.strip(), by_admin=True))
    _log(db, request, s.area.event,
         f"{name} eingetragen → {s.area.name}, {util.fmt_day(s.date, True)} {s.time_text} {s.label}".strip())
    db.commit()
    db.refresh(s)
    _notify(request, bg, s.area.event, util.webhook_payload("eingetragen", s.area.event, s, name, item.strip(), True))
    return _back(s.area.event_id, f"a{s.area_id}")


@router.post("/u/{signup_id}/delete", dependencies=[AdminDep])
def admin_unsign(signup_id: int, request: Request, bg: BackgroundTasks, db: Session = Depends(models.get_db)):
    su = _get(db, models.Signup, signup_id, request)
    s = su.shift
    name, item = su.name, su.item
    _log(db, request, s.area.event,
         f"{su.name} ausgetragen ← {s.area.name}, {util.fmt_day(s.date, True)} {s.time_text} {s.label}".strip())
    db.delete(su)
    db.commit()
    db.refresh(s)
    _notify(request, bg, s.area.event, util.webhook_payload("ausgetragen", s.area.event, s, name, item, True))
    return _back(s.area.event_id, f"a{s.area_id}")


@router.post("/u/{signup_id}/move", dependencies=[AdminDep])
def admin_move(signup_id: int, request: Request, bg: BackgroundTasks, target: int = Form(...),
               db: Session = Depends(models.get_db)):
    su = _get(db, models.Signup, signup_id, request)
    t = db.get(models.Shift, target)
    if not t or t.area.event_id != su.shift.area.event_id:
        raise HTTPException(404)
    old = su.shift
    su.shift = t
    _log(db, request, t.area.event,
         f"{su.name} umgetragen: {old.area.name} {util.fmt_day(old.date, True)} {old.time_text} → "
         f"{t.area.name} {util.fmt_day(t.date, True)} {t.time_text}")
    db.commit()
    db.refresh(old)
    db.refresh(t)
    if old.id != t.id:
        payload = util.webhook_payload("umgetragen", t.area.event, t, su.name, su.item, True)
        payload["from"] = util.shift_info(old)
        _notify(request, bg, t.area.event, payload)
    return _back(t.area.event_id, f"a{t.area_id}")


# ---------------------------------------------------------------- Druck / Export / Log
def _rows(ev: models.Event, with_phone: bool = True):
    for d in ev.dates:
        for a in ev.areas:
            for s in a.shifts:
                if s.date != d:
                    continue
                names = s.signups or [None]
                for su in names:
                    yield {
                        "Tag": util.fmt_day(d, True), "Datum": d.isoformat() if d else "", "Bereich": a.name,
                        "Zeit": s.time_text, "Bezeichnung": s.label, "Plätze": s.slots,
                        "Belegt": len(s.signups), "Name": su.name if su else "",
                        "Handy": (su.phone or "") if (su and with_phone) else "",
                        "E-Mail": (su.email or "") if (su and with_phone) else "",
                        "Mitbringen": su.item if su else "",
                        "Eingetragen am": su.created_at.strftime("%d.%m.%Y %H:%M") if su else "",
                    }


@router.get("/e/{event_id}/print", response_class=HTMLResponse, dependencies=[AdminDep])
def print_view(event_id: int, request: Request, phone: int = 0, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    return render(request, "admin/print.html", {"ev": ev, "show_phone": bool(phone)})


@router.get("/e/{event_id}/overview", response_class=HTMLResponse, dependencies=[AdminDep])
def overview(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    return render(request, "admin/overview.html", {"ev": ev})


def _qr_svg(url: str, scale: int = 8) -> str:
    import segno
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=scale, border=2, xmldecl=False, svgns=True, omitsize=True,
                                    dark=branding.get()["color_dark"], title="QR-Code zum Helferplan")
    return buf.getvalue().decode()


@router.get("/e/{event_id}/qr.svg", dependencies=[AdminDep])
def qr_svg(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    return Response(_qr_svg(f"{config.BASE_URL}/e/{ev.slug}"), media_type="image/svg+xml",
                    headers={"Content-Disposition": f'inline; filename="{ev.slug}-qr.svg"'})


@router.get("/e/{event_id}/aushang", response_class=HTMLResponse, dependencies=[AdminDep])
def poster(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    url = f"{config.BASE_URL}/e/{ev.slug}"
    return render(request, "admin/poster.html", {"ev": ev, "url": url, "qr": _qr_svg(url, scale=12)})


@router.get("/e/{event_id}/export.csv", dependencies=[AdminDep])
def export_csv(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    rows = list(_rows(ev))
    buf = io.StringIO()
    buf.write("﻿")
    fields = list(rows[0].keys()) if rows else ["Tag"]
    w = csv.DictWriter(buf, fieldnames=fields, delimiter=";")
    w.writeheader()
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{ev.slug}.csv"'})


@router.get("/e/{event_id}/export.xlsx", dependencies=[AdminDep])
def export_xlsx(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    wb = Workbook()
    ws = wb.active
    ws.title = "Helferplan"
    rows = list(_rows(ev))
    head = list(rows[0].keys()) if rows else ["Tag"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True, color=branding.get()["ink"][1:])
        c.fill = PatternFill("solid", fgColor=branding.get()["color"][1:])
    for r in rows:
        ws.append(list(r.values()))
    widths = {"Tag": 10, "Datum": 11, "Bereich": 24, "Zeit": 13, "Bezeichnung": 20, "Plätze": 7, "Belegt": 7,
              "Name": 24, "Handy": 16, "E-Mail": 26, "Mitbringen": 26, "Eingetragen am": 16}
    for i, h in enumerate(head, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = widths.get(h, 14)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top")
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{ev.slug}.xlsx"'})


@router.get("/e/{event_id}/log", response_class=HTMLResponse, dependencies=[AdminDep])
def event_log(event_id: int, request: Request, db: Session = Depends(models.get_db)):
    ev = _ev(db, event_id, request)
    return render(request, "admin/log.html", {"ev": ev})


# ---------------------------------------------------------------- Statistik
@router.get("/stats", response_class=HTMLResponse, dependencies=[AdminDep])
def stats(request: Request, year: int | None = None, db: Session = Depends(models.get_db)):
    actor = request.state.actor
    events = [e for e in db.query(models.Event).all() if actor.can(e)]
    years = sorted({e.first_date.year for e in events if e.first_date}, reverse=True)
    people: dict[str, dict] = defaultdict(lambda: {"name": "", "count": 0, "hours": 0.0, "events": set()})
    for ev in events:
        for s in ev.shifts:
            if year and (not s.date or s.date.year != year):
                continue
            for su in s.signups:
                p = people[util.norm_name(su.name)]
                p["name"] = p["name"] or su.name
                p["count"] += 1
                p["hours"] += s.hours
                p["events"].add(ev.title)
    rows = sorted(people.values(), key=lambda p: (-p["hours"], -p["count"], p["name"].casefold()))
    return render(request, "admin/stats.html", {"rows": rows, "years": years, "year": year})
