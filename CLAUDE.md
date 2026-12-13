# CLAUDE.md – helferplan

Kontext für Claude Code. Projekt: Helfer-Selbsteintragung für Vereinsfeste (1–3-Tages-Events mit Schichten), entstanden bei der SpVgg Leidringen, als Open Source (MIT) für alle Vereine. Ein Docker-Container hinter einem Reverse-Proxy. Sprache der UI und der Commit-Messages: **Deutsch**.

Interner Betrieb der SpVgg (Hosts, Registry, Release, Export nach GitHub): `intern/BETRIEB.md` – nur im internen Repo vorhanden.

## Leitlinien
- **Keine Anmeldung für Helfer.** Das ist der Kern des Projekts. Nichts einbauen, das Helfern ein Konto, eine E-Mail-Bestätigung oder eine App abverlangt.
- **Einfach halten:** ein Container, SQLite, serverseitig gerendertes HTML + HTMX. Kein JS-Framework, kein Build-Schritt, kein externes CDN (htmx liegt lokal in `app/static/`).
- **Mobil zuerst:** Helfer kommen fast nur per Handy aus WhatsApp. Jede öffentliche Änderung bei 390 px Breite prüfen.
- **Für alle Vereine:** nichts Vereinsspezifisches in den Code. Name, Logo, Farbe kommen aus `app/branding.py` (Admin-Einstellungen). Keine echten Namen in Code, Tests oder Beispielen (Platzhalter: Max Mustermann).
- **Datenschutz:** Die Seite `/datenschutz` beschreibt, was tatsächlich passiert – wer etwas an der Datenverarbeitung ändert (neue Felder, neue Weitergabe, Cookies), passt auch `templates/datenschutz.html` an. Handynummern nur für die Orga (nie öffentlich; im Webhook nur bei der Erinnerung an ausdrücklich freigeschaltete Webhooks mit Geheimnis + https) und automatisch löschen (`phone_retention_days`, gilt auch für die optionale E-Mail). Öffentlich nur Namen in der eingestellten Form (`display_name`).
- Ohne JavaScript muss Ein- und Austragen weiter funktionieren (Formulare haben `action` und `hx-post`; die Endpunkte unterscheiden über den Header `HX-Request`).

## Stack
- Python 3.13, FastAPI, SQLAlchemy 2 (ORM, `Mapped`), Alembic, Jinja2, HTMX 2, openpyxl, segno (QR-Code), phonenumberslite (Handynummern prüfen)
- Admin-Session: Starlette `SessionMiddleware` (Cookie `hp_admin`). Siehe `app/auth.py`:
  - Benutzer (`User`) mit E-Mail und Passwort (scrypt). Rolle `admin` (alles, Benutzer verwalten) oder `orga` (nur die über `event_orgas` zugewiesenen Events; fremde Events → 404).
  - Session hält `uid` + `pv` (Fingerabdruck des Passwort-Hashes). Bei Passwortwechsel oder Sperre sind alle anderen Sitzungen ungültig.
  - Einladung/„Passwort vergessen“: signierter Link (itsdangerous) mit dem Fingerabdruck des Passwort-Hashes, nach Benutzung verbraucht. Gültig 7 Tage ohne Passwort bzw. 1 h zum Zurücksetzen. Kein eigenes Token-Table.
  - Notfall-Zugang: E-Mail leer + `ADMIN_PASSWORD` → `session["admin"]`, gilt als Admin. Damit den ersten Benutzer anlegen.
  - Mail per SMTP (`SMTP_*`). Ohne `SMTP_HOST` landet der Link im Log und wird dem Admin im UI angezeigt.
  - In Admin-Routen Events immer über `_ev()` / `_get()` laden, die prüfen die Rechte. Admin-Aktionen per `_log()` protokollieren (mit `actor`).
  - CSRF: Token pro Sitzung (`session["csrf"]`), `auth.csrf_protect` hängt am ganzen `/admin`-Router und prüft jeden POST (Feld `csrf` oder Header `X-CSRF-Token`). **Jedes neue Admin-POST-Formular braucht `{{ csrf_input() }}`.** Öffentliche Helfer-Formulare brauchen keins. In Tests schickt `CsrfClient` (conftest) das Token automatisch mit, `csrf=False` lässt es weg.
- Helfer-Identität: zufälliges Token im Cookie `hp_t` (3 Jahre), wird an `Signup.token` gespeichert. Nur Einträge mit eigenem Token dürfen gelöscht werden. Der Name wird im Cookie `hp_name` gemerkt.
- PIN: Cookie `hp_pin_<event_id>` = HMAC(SECRET_KEY, id:pin)

## Aufbau
```
app/
  config.py    Umgebungsvariablen
  branding.py  Vereinsname, Seitentitel, Hauptfarbe (+ abgeleitete Töne), Logo-Upload (PNG/JPEG/WebP) – Admin vor .env;
               Rechtliches (legal_*: Impressum-Link, Datenschutz-Link, Verantwortlicher, Zusatztext);
               Anleitung (PDF) für die Orga: DATA_DIR/branding/anleitung.pdf, Download /admin/anleitung
  auth.py      Passwort-Hashing, Session/Actor, Rechte (can), Links zum Passwort setzen
  models.py    Event → Area → Shift → Signup, LogEntry, User (+ event_orgas), Webhook (+ webhook_events,
               WebhookDelivery), Setting (Schlüssel/Wert); Konstanten; init_db (Alembic)
  migrations/  Alembic: 0001 Ausgangsstand, 0002 Benutzer, 0003 Einstellungen, 0004 Webhooks, 0005 Erinnerung, 0006 Webhook-Kanal
  reminders.py Erinnerung am Vortag (Uhrzeit pro Event): Mail an optionale Helfer-E-Mail, Webhooks mit
               `reminders` (mit Handynummer, nur Geheimnis + https); Signup.reminded_at, Protokoll-Eintrag
  webhooks.py  dispatch (Hintergrund-Task) an passende Webhooks, Signatur, Zustell-Protokoll (KEEP=100)
  backup.py    write_backup (sqlite3-Backup-API, atomar), Nacht-Backup nach DATA_DIR/backups (ab 03:00,
               holt nach, keep_days aus settings, Fehler-Mail max. 1×/Tag, Retry max. 1×/h)
  util.py      Templates-Env, norm_phone (phonenumbers → E.164, Land aus PHONE_COUNTRY), display_name, fmt_day, overview_days, RateLimiter (in-memory), smtp_config/send_mail
               (Admin-Einstellungen vor SMTP_*), sign (für ?err=), cleanup_phones, Log
  public.py    /e/{slug} (Seite), /pin, /s/{shift}/ (eintragen), /u/{signup}/delete, /meine.ics (mit VALARM),
               /datenschutz (?e=slug: aus den Event-Einstellungen und Webhooks erzeugt)
  admin.py     /admin/... Login, Passwort vergessen/setzen, Mein Zugang, Benutzer, Einstellungen (SMTP),
               Webhooks, Dashboard, Übersicht, QR-Aushang, Schichten in Blöcken, Event/Bereich/Schicht-CRUD, ein-/aus-/umtragen,
               Druck, Export xlsx/csv, Kopieren, neuer Link, Löschen, Anonymisieren
               (nur Archiv: Handy/Kommentar/Token/IPs weg, Namen bleiben), Protokoll, Statistik
  main.py      App, Middleware (Security-Header, noindex), Lifespan (init_db, Handy-Cleanup alle 6 h,
               Backup- und Erinnerungs-Prüfung alle 10 min), Fehlerseiten, /version
  templates/   base (Fuß: Datenschutz · Impressum · Version), datenschutz, event, _shift (HTMX-Fragment einer Schicht-Karte), _overview (Übersicht, Helfer + Admin),
               unavailable (Entwurf/Archiv), error, pin, index, admin/*
  static/      style.css, htmx.min.js (2.0.11), default-logo.svg (neutral, wenn kein Logo hochgeladen)
seed/demo.py   Demo-Event mit erfundenen Namen (python -m seed.demo)
intern/        nur internes Repo (export-ignore): Betrieb, Dev-Compose, alter Import mit echten Namen
tests/       pytest (TestClient, frische Temp-DB pro Lauf)
```

## Datenmodell (Kurz)
- `Event`: title, slug (unique, mit 6-stelligem Zufallssuffix), status (`entwurf|offen|geschlossen|archiv`), name_display (`voll|kurz|maskiert|zaehler`), phone_mode (`aus|optional|pflicht`), email_mode (`aus|optional`, Feld erscheint nur mit Erinnerung + SMTP), reminder + reminder_time, webhook_channel (geht als `channel` in jedem Webhook mit), pin, signup_deadline, phone_retention_days, contact, location, description
- `Area`: name, note, sort, ask_item + item_label (z. B. Kuchen), count_hours (für die Statistik)
- `Shift`: date (nullable = „Allgemein / vorab“), start/end (nullable), slots, label
- `Signup`: name, phone, email (beide nullable), reminded_at, item, token, by_admin, created_at
- `LogEntry`: jede Ein-/Austragung und Admin-Aktion mit IP und `actor` (wer im Admin)
- `User`: email (unique, klein geschrieben), name, password_hash (leer = noch eingeladen), role (`admin|orga`), active, last_login; `events` über `event_orgas`

Schema-Änderungen: **Alembic.** `init_db()` migriert beim Start auf `head`. Bestands-DBs ohne `alembic_version` werden auf `0001` gestempelt. Neue Revision: Modell ändern, dann `DATA_DIR=./data alembic revision --autogenerate -m "…"` und prüfen (SQLite → `render_as_batch`). `tests/test_migrations.py` schlägt fehl, wenn Modelle und Migrationen auseinanderlaufen.

## Lokal starten & testen
```bash
pip install -r requirements.txt
DATA_DIR=./data ADMIN_PASSWORD=test COOKIE_SECURE=false SECRET_KEY=dev uvicorn app.main:app --reload
DATA_DIR=./data python -m seed.demo         # Demo-Daten
```
Tests (pytest, lokal ist Python 3.12, deshalb im Container):
```bash
docker run --rm -v $PWD:/srv -w /srv -e HOME=/tmp helferplan:dev sh -c "pip install -q --user -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider"
```
Abgedeckt: Login/Notfall, Einladung, Passwort vergessen/setzen, Link-Ablauf und Einmal-Nutzung, Sperren, Passwortwechsel meldet andere Geräte ab, Orga sieht nur eigene Events (alle Admin-Routen), Entwurf-Vorschau, Protokoll-Akteur, Migrationen (inkl. Übernahme Bestands-DB), CSRF (ohne/falsches Token, Formularfeld, Upload, neues Token nach Login), öffentliches Ein-/Austragen, voll, doppelt, gleichzeitig letzter Platz, Austragen nach Anmeldeschluss, signiertes ?err=, ICS-Zeitzone, Handy-Löschung, Honeypot, PIN, Übersicht, Entwurf/Archiv-Seiten, Mail-Einstellungen + Testmail, Webhooks (Geltungsbereich, Signatur, Protokoll), Schichten in Blöcken, QR-Aushang, Webhooks bei Orga-Aktionen (stumm, Entwurf), Erinnerung (Zeitpunkt, nur einmal, Mail, Webhook mit Handy nur mit Geheimnis + https, E-Mail-Feld, Löschen), Handynummern-Prüfung, Vor-/Nachname, Kalender-Erinnerungen, Datenschutz-Seite (passend zum Event, Weitergabe nur wenn eingerichtet, kein Entwurf sichtbar).
Außerdem (`test_admin.py`): Überschneidungs-Hinweis, Mitbringsel-Pflicht, Export-Inhalt (CSV/xlsx), Kopieren mit Datumsverschiebung, Statistik-Zahlen (Stunden, über Mitternacht, Jahresfilter, Namen zusammengefasst).
Nur manuell: Optik – Playwright-Screenshot bei 390 px aus einem Wegwerf-Container (python:3.13-slim + libatomic1 + `playwright install --with-deps chromium`).

## Deployment
`docker-compose.yml` zieht das Image von ghcr.io (Port 8000), `docker-compose.traefik.yml` ist die Ergänzung für Traefik im selben Host. uvicorn läuft mit `--proxy-headers` (vertrauenswürdige Proxys über `FORWARDED_ALLOW_IPS`, Standard `*`), damit Rate-Limit und Protokoll die echte Client-IP sehen. Daten liegen in `./data` (UID 1000): `helferplan.db`, `branding/`, `backups/`.

## Versionen & Release
Version steht nur in `app/version.py` (`VERSION = "0.5"`). Sie wird auf jeder Seite unten angezeigt („Helferplan v0.5“, im Admin zusätzlich der Build-Commit) und unter `/version` ausgegeben. Git-Tag und Image-Tag sind `v<VERSION>`.
Öffentlich: Tag `v*` auf GitHub → `.github/workflows/release.yml` testet und baut das Image (amd64 + arm64) nach `ghcr.io/dieterblocher/helferplan:v<VERSION>` und `:latest`. Interner Ablauf: `intern/BETRIEB.md`.

## Offene Ideen / TODO
- [x] pytest-Suite mit TestClient
- [x] Alembic für Migrationen
- [x] Mehrere Schichten auf einmal anlegen (z. B. „Sa 08:00–22:00 in 3,5-h-Blöcken“)
- [x] Erinnerung am Vortag (Mail und/oder Webhook mit Handynummer für n8n → WhatsApp/SMS)
- [x] Admin-Aktionen (ein-/aus-/umtragen durch die Orga) lösen Webhooks aus (`by_admin`, `umgetragen` mit `from`; nur offen/geschlossen; pro Sitzung stumm schaltbar)
- [x] Mehrere Admin-Benutzer bzw. Orga-Zugang pro Event (E-Mail + Passwort, Rollen admin/orga)
- [x] QR-Code für den Event-Link im Admin (A4-Aushang + SVG)
- [x] Branding im Admin (Name, Logo, Farbe) für andere Vereine
- [ ] Mehrsprachigkeit (UI ist nur Deutsch)
- [ ] Rate-Limiter ist in-memory: reicht für einen Container, bei mehreren Workern auf DB umstellen
- [x] CSRF-Tokens für alle Admin-Formulare (zusätzlich zu SameSite=Lax)
