"""Backups der SQLite-DB: Download im Admin und nächtliche Kopie nach DATA_DIR/backups.

- Kopie über die sqlite3-Backup-API (konsistent im laufenden Betrieb), erst in eine
  Temp-Datei, dann umbenennen → nie halbe Dateien im Backup-Ordner.
- Nacht-Job: ab BACKUP_HOUR Uhr, wenn es für heute noch kein Backup gibt (holt also nach,
  wenn der Container nachts aus war). Hebt keep_days Tage auf (0 = Nacht-Backup aus).
- Status (letzter Lauf, Fehler) in der Tabelle settings; bei Fehlern optional Mail an alle Admins.
- Schützt vor versehentlichem Löschen, nicht vor Plattenausfall: data/backups gehört
  zusätzlich in ein Backup auf Host-Ebene.
"""
import datetime as dt
import os
import re
import sqlite3
import tempfile
from pathlib import Path

from . import branding, config, models, util

BACKUP_HOUR = 3
DEFAULT_KEEP_DAYS = 14
NAME_RE = re.compile(r"^helferplan-(\d{4}-\d{2}-\d{2})\.db$")


def backup_dir() -> Path:
    return Path(config.DATA_DIR) / "backups"


def write_backup(dest: Path) -> Path:
    """Konsistente Kopie der Datenbank nach dest (atomar per Umbenennen)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".db", dir=dest.parent)
    os.close(fd)
    src = models.engine.raw_connection()
    try:
        dst = sqlite3.connect(tmp)
        with dst:
            src.driver_connection.backup(dst)
        dst.close()
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    finally:
        src.close()
    return dest


def list_backups() -> list[dict]:
    d = backup_dir()
    if not d.is_dir():
        return []
    out = []
    for f in d.iterdir():
        m = NAME_RE.match(f.name)
        if m and f.is_file():
            st = f.stat()
            out.append({"name": f.name, "date": dt.date.fromisoformat(m.group(1)), "size": st.st_size,
                        "mtime": dt.datetime.fromtimestamp(st.st_mtime)})
    return sorted(out, key=lambda b: b["name"], reverse=True)


def backup_path(name: str) -> Path | None:
    """Pfad zu einem vorhandenen Backup – nur Dateinamen nach Muster, kein ../ o. Ä."""
    if not NAME_RE.match(name):
        return None
    p = backup_dir() / name
    return p if p.is_file() else None


def prune(keep_days: int, today: dt.date | None = None) -> int:
    if keep_days <= 0:
        return 0
    today = today or dt.date.today()
    n = 0
    for b in list_backups():
        if (today - b["date"]).days >= keep_days:
            (backup_dir() / b["name"]).unlink(missing_ok=True)
            n += 1
    return n


def settings() -> dict:
    with models.SessionLocal() as db:
        st = models.get_settings(db, "backup_")
    keep = st.get("backup_keep_days", "")
    return {
        "keep_days": int(keep) if keep.isdigit() else DEFAULT_KEEP_DAYS,
        "notify": st.get("backup_notify", "1") == "1",
        "last_ok": st.get("backup_last_ok", ""),
        "last_error": st.get("backup_last_error", ""),
        "last_error_at": st.get("backup_last_error_at", ""),
    }


def _save_status(**kw: str) -> None:
    with models.SessionLocal() as db:
        for k, v in kw.items():
            models.set_setting(db, "backup_" + k, v)
        db.commit()


def _notify_failure(err: str) -> None:
    with models.SessionLocal() as db:
        admins = [u.email for u in db.query(models.User).filter_by(active=True, role=models.ROLE_ADMIN)]
    for to in admins:
        util.send_mail(to, f"Backup fehlgeschlagen: {branding.get()['title']}",
                       f"Hallo,\n\ndas nächtliche Backup des {branding.get()['title']} ist fehlgeschlagen:\n\n{err}\n\n"
                       f"Details unter {config.BASE_URL}/admin/settings\n")


def run(now: dt.datetime | None = None) -> Path | None:
    """Backup für heute anlegen, alte aufräumen, Status speichern. Gibt den Pfad zurück (None bei Fehler)."""
    now = now or dt.datetime.now()
    cfg = settings()
    try:
        path = write_backup(backup_dir() / f"helferplan-{now:%Y-%m-%d}.db")
        removed = prune(cfg["keep_days"], now.date())
        _save_status(last_ok=now.isoformat(timespec="seconds"), last_error="", last_error_at="")
        util.log.info("Backup %s angelegt (%d alte gelöscht)", path.name, removed)
        return path
    except Exception as e:  # noqa: BLE001
        err = f"{e.__class__.__name__}: {e}"
        util.log.exception("Backup fehlgeschlagen")
        already_today = cfg["last_error_at"][:10] == now.date().isoformat()
        _save_status(last_error=err, last_error_at=now.isoformat(timespec="seconds"))
        if cfg["notify"] and not already_today:  # höchstens eine Mail pro Tag
            _notify_failure(err)
        return None


def due(now: dt.datetime | None = None) -> bool:
    """Nacht-Backup fällig? Ab BACKUP_HOUR Uhr, wenn es für heute noch keins gibt und es nicht aus ist."""
    now = now or dt.datetime.now()
    cfg = settings()
    if cfg["keep_days"] <= 0 or now.hour < BACKUP_HOUR:
        return False
    if cfg["last_error_at"]:  # nach einem Fehler höchstens einmal pro Stunde neu versuchen
        if now - dt.datetime.fromisoformat(cfg["last_error_at"]) < dt.timedelta(hours=1):
            return False
    return not (backup_dir() / f"helferplan-{now:%Y-%m-%d}.db").exists()


def run_if_due(now: dt.datetime | None = None) -> Path | None:
    return run(now) if due(now) else None
