import asyncio
import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import admin, backup, reminders, branding, config, models, public, util
from .version import GIT_COMMIT, VERSION

logging.basicConfig(level=logging.INFO)


async def _cleanup_loop():
    while True:
        try:
            with models.SessionLocal() as db:
                util.cleanup_phones(db)
        except Exception:  # noqa: BLE001
            logging.exception("Cleanup fehlgeschlagen")
        await asyncio.sleep(6 * 3600)


async def _backup_loop():
    """Prüft alle 10 Minuten, ob das Nacht-Backup fällig ist (ab 03:00, einmal pro Tag)."""
    await asyncio.sleep(60)  # Start nicht ausbremsen
    while True:
        try:
            await asyncio.to_thread(backup.run_if_due)
        except Exception:  # noqa: BLE001
            logging.exception("Backup-Prüfung fehlgeschlagen")
        await asyncio.sleep(600)


async def _reminder_loop():
    """Prüft alle 10 Minuten auf fällige Erinnerungen (Vortag, Uhrzeit pro Event)."""
    await asyncio.sleep(30)
    while True:
        try:
            await asyncio.to_thread(reminders.run)
        except Exception:  # noqa: BLE001
            logging.exception("Erinnerungen fehlgeschlagen")
        await asyncio.sleep(600)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    Path(config.DATA_DIR).mkdir(parents=True, exist_ok=True)
    logging.info("Helferplan v%s%s", VERSION, f" (Build {GIT_COMMIT})" if GIT_COMMIT else "")
    models.init_db()
    if not config.ADMIN_PASSWORD:
        logging.info("ADMIN_PASSWORD ist nicht gesetzt – Notfall-Zugang ist aus.")
    if not util.mail_configured():
        logging.warning("Kein SMTP eingerichtet (Admin → Einstellungen oder SMTP_*) – Links landen nur im Log.")
    tasks = [asyncio.create_task(_cleanup_loop()), asyncio.create_task(_backup_loop()),
             asyncio.create_task(_reminder_loop())]
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Helferplan", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, session_cookie="hp_admin",
                   https_only=config.COOKIE_SECURE, same_site="lax", max_age=14 * 24 * 3600)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.include_router(public.router)
app.include_router(admin.router)


@app.exception_handler(public.EventNotPublic)
async def event_not_public(request: Request, exc: public.EventNotPublic):
    return util.templates.TemplateResponse(request, "unavailable.html", {"title": exc.title, "status": exc.status},
                                           status_code=404)


@app.exception_handler(StarletteHTTPException)
async def http_error_page(request: Request, exc: StarletteHTTPException):
    """Fehler als lesbare Seite statt JSON. Weiterleitungen (Admin-Login) unverändert."""
    if exc.status_code < 400 or request.headers.get("HX-Request") == "true":
        return await http_exception_handler(request, exc)
    texts = {404: "Diese Seite gibt es nicht. Vielleicht ist der Link veraltet oder unvollständig.",
             403: "Das ist leider nicht erlaubt.", 400: "Da stimmt etwas mit der Eingabe nicht."}
    msg = exc.detail if isinstance(exc.detail, str) and exc.status_code != 404 and exc.detail not in (
        "Not Found", "Forbidden", "Bad Request") else texts.get(exc.status_code, "Da ist etwas schiefgelaufen.")
    return util.templates.TemplateResponse(request, "error.html", {"code": exc.status_code, "msg": msg},
                                           status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return util.templates.TemplateResponse(request, "index.html", {})


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    logo = branding.logo_file()
    if logo:
        return FileResponse(logo, media_type=branding.LOGO_TYPES[logo.suffix[1:]])
    return FileResponse(Path(__file__).parent / "static" / "default-logo.svg", media_type="image/svg+xml")


@app.get("/branding/logo", include_in_schema=False)
def branding_logo():
    logo = branding.logo_file()
    if not logo:
        return RedirectResponse("/static/default-logo.svg")
    return FileResponse(logo, media_type=branding.LOGO_TYPES[logo.suffix[1:]],
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return "ok"


@app.get("/version", response_class=PlainTextResponse)
def version():
    return f"helferplan v{VERSION}" + (f" ({GIT_COMMIT})" if GIT_COMMIT else "")
