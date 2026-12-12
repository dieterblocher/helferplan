# Helferplan

Einfacher Helferplan für Vereinsfeste, Turniere und andere Veranstaltungen: Die Orga legt Schichten an, verschickt einen Link (z. B. in die WhatsApp-Gruppe), und Helferinnen und Helfer tragen sich **ohne Anmeldung, ohne App, ohne Konto** ein.

Ein Docker-Container, eine SQLite-Datei, läuft auf jedem kleinen Server oder Raspberry Pi.

## Funktionen

**Für Helfer** (Link aus der WhatsApp-Gruppe, fürs Handy gemacht)
- Schichten nach Tag und Bereich, Ampel (rot frei / gelb teilweise / grün voll)
- Umschalter **Liste / Übersicht**: kompakt pro Tag und Bereich, was noch frei ist
- Eintragen mit Name, optional Handy, bei Kuchenspenden „Was bringst du mit?“
- Der Name wird im Browser gemerkt, ein Klick pro weiterer Schicht
- Hinweis bei überschneidenden Schichten
- Eigene Einträge wieder austragen (im selben Browser, bis zum Anmeldeschluss)
- „Meine Schichten“ und Kalender-Export (.ics)
- Funktioniert auch ohne JavaScript

**Für die Orga** (`/admin`)
- Persönliche Zugänge per E-Mail und Passwort, Einladung und „Passwort vergessen“ per Mail
- Rollen: **Admin** (alle Events, Benutzer, Einstellungen) und **Orga** (nur zugewiesene Events)
- Beliebig viele Events: Entwurf → Offen → Geschlossen → Archiv
- Bereiche und Schichten anlegen, mehrere Schichten auf einmal (z. B. Sa 08:00–22:00 in 3,5-h-Blöcken)
- Leute manuell eintragen, austragen, umtragen
- Kompakte Übersicht (druckbar) und **QR-Aushang** (A4 mit QR-Code zum Event-Link)
- Namensanzeige pro Event: voll / „Max M.“ / „Ma*** Mu***“ / nur Zähler
- Handynummer: aus / optional / Pflicht, wird automatisch X Tage nach dem Event gelöscht
- Optionaler Code (PIN) pro Event, „Neuer Link“ macht den alten ungültig
- Anmeldeschluss, Druckansicht, Excel/CSV-Export, Protokoll aller Änderungen
- Event als Vorlage kopieren (fürs nächste Jahr, Termine werden verschoben)
- Archivierte Events anonymisieren (Handy, IPs usw. weg, Namen bleiben für die Statistik)
- Statistik: wer wie oft und wie viele Stunden geholfen hat
- **Vereinsname, Logo/Wappen und Farbe** im Admin einstellbar
- Mailversand (SMTP) mit Testmail, **Webhooks** (z. B. für n8n), **Backups** (nächtlich + Download)

**Datenschutz & Schutz:** Handynummern sehen nur die Orga, nie öffentlich oder im Webhook. Nicht erratbare Links, `noindex`, Honeypot, Rate-Limit pro IP.

## Installation

Voraussetzung: ein Server mit Docker und Docker Compose.

```bash
mkdir helferplan && cd helferplan
curl -fsSLO https://raw.githubusercontent.com/dieterblocher/helferplan/main/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/dieterblocher/helferplan/main/.env.example -o .env
# .env bearbeiten: BASE_URL, SECRET_KEY (openssl rand -hex 32), ADMIN_PASSWORD, CLUB_NAME
mkdir -p data && sudo chown 1000:1000 data      # der Container läuft als UID 1000
docker compose up -d
```

Dann `http://<server>:8000/admin` öffnen. Für den echten Betrieb gehört ein Reverse-Proxy mit HTTPS davor (Traefik, Caddy, nginx …). Ohne HTTPS in der `.env` `COOKIE_SECURE=false` setzen, sonst klappt der Login nicht.

### Mit Traefik

Läuft Traefik auf demselben Host im Docker-Netz `traefik`:

```bash
curl -fsSLO https://raw.githubusercontent.com/dieterblocher/helferplan/main/docker-compose.traefik.yml
# in .env: DOMAIN=helfer.example.org und BASE_URL=https://helfer.example.org
docker compose -f docker-compose.yml -f docker-compose.traefik.yml up -d
```

Entrypoint (`websecure`) und Cert-Resolver (`letsencrypt`) ggf. in `docker-compose.traefik.yml` anpassen. Läuft der Reverse-Proxy auf einem anderen Host, den Port veröffentlichen und in der `.env` `FORWARDED_ALLOW_IPS=<IP des Proxys>` setzen, damit niemand seine IP fälschen kann.

### Erste Schritte

1. Unter `/admin/login` das **E-Mail-Feld leer lassen** und `ADMIN_PASSWORD` eingeben (Notfall-Zugang).
2. **Einstellungen:** Vereinsname, Logo/Wappen und Farbe eintragen. Am besten gleich auch den Mailversand (SMTP) einrichten und eine Testmail schicken.
3. **Benutzer:** einen Zugang mit Rolle **Admin** für dich anlegen. Die Einladung kommt per Mail; ohne SMTP wird der Link angezeigt.
4. Ab dann mit E-Mail und Passwort anmelden, weitere Leute als **Orga** einladen und ihnen Events zuweisen.
5. Event anlegen, Bereiche und Schichten eintragen, Status auf **Offen** stellen und den Link (oder den QR-Aushang) verteilen.

Zum Ausprobieren gibt es ein Demo-Event mit erfundenen Namen:

```bash
docker compose exec helferplan python -m seed.demo
```

### Update

```bash
docker compose pull && docker compose up -d
```

Das Datenbankschema wird beim Start automatisch migriert. Vorher ein Backup machen. Die laufende Version steht unten auf jeder Seite und unter `/version`.

## Backup

Alles liegt in `./data`: Datenbank (`helferplan.db`), Logo (`branding/`) und Backups (`backups/`).

- **Nächtlich automatisch:** ab 03:00 eine Kopie nach `data/backups/helferplan-JJJJ-MM-TT.db`, die letzten 14 Tage bleiben. Fällt eine Nacht aus, wird nachgeholt. Einstellbar im Admin unter **Einstellungen → Backup**, dort auch Liste, Download und „Jetzt Backup anlegen“.
- Die Kopien liegen auf derselben Platte. Gegen Plattenausfall `data/` zusätzlich auf Host-Ebene sichern (NAS, restic …).
- Backups enthalten Handynummern und das SMTP-Passwort – sicher aufbewahren.
- **Zurückspielen:** Container stoppen, Datei als `data/helferplan.db` ablegen (`chown 1000:1000`), Container starten.

## Webhooks (z. B. n8n)

Unter **Admin → Webhooks** beliebig viele Webhooks anlegen, jeweils für **alle Events** oder **ausgewählte**. Bei jedem Ein- und Austragen geht ein POST mit JSON raus – nie mit Handynummer:

```json
{"action":"eingetragen","event_id":1,"event":"Sommerfest","event_url":"https://…/e/…","area":"Getränke",
 "date":"2027-07-10","day":"Samstag, 10.07.2027","time":"11:00–14:30","label":"Schicht 1",
 "name":"Max Mustermann","item":"","taken":2,"slots":3}
```

- `action`: `eingetragen`, `ausgetragen` oder `test`
- Mit **Geheimnis**: Header `X-Helferplan-Signature: sha256=<HMAC-SHA256 des Bodys>`
- **Zustell-Protokoll** je Webhook (letzte 100 Aufrufe mit Ergebnis), Test-Button

## Konfiguration

Alle Einstellungen stehen kommentiert in [`.env.example`](.env.example). Vereinsname, Logo, Farbe, Mailversand und Webhooks lassen sich bequemer im Admin unter **Einstellungen** pflegen; dort eingetragene Werte haben Vorrang.

## Entwicklung

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
DATA_DIR=./data ADMIN_PASSWORD=test COOKIE_SECURE=false SECRET_KEY=dev uvicorn app.main:app --reload
python -m pytest -q
```

Python 3.13, FastAPI, SQLAlchemy 2 + Alembic, Jinja2, HTMX – kein JavaScript-Framework, kein Build-Schritt. Mehr zum Aufbau in [`CLAUDE.md`](CLAUDE.md).

## Lizenz

[MIT](LICENSE)
