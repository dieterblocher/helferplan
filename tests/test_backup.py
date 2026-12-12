import datetime as dt
import sqlite3

import pytest

from app import backup, models

from .conftest import PW, login, notfall


@pytest.fixture(autouse=True)
def _leerer_backup_ordner():
    for b in backup.list_backups():
        (backup.backup_dir() / b["name"]).unlink()
    with models.SessionLocal() as db:
        db.query(models.Setting).filter(models.Setting.key.startswith("backup_")).delete()
        db.commit()
    yield


def _ok(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()


def test_run_legt_backup_an_und_raeumt_auf():
    for tage in (20, 14, 13, 1):
        backup.write_backup(backup.backup_dir() / f"helferplan-{dt.date(2027, 3, 1) - dt.timedelta(days=tage)}.db")
    path = backup.run(dt.datetime(2027, 3, 1, 3, 5))
    assert path.name == "helferplan-2027-03-01.db" and _ok(path)
    namen = [b["name"] for b in backup.list_backups()]
    assert namen == ["helferplan-2027-03-01.db", "helferplan-2027-02-28.db", "helferplan-2027-02-16.db"]
    assert backup.settings()["last_ok"].startswith("2027-03-01T03:05")
    assert not list(backup.backup_dir().glob(".tmp-*"))


def test_faellig():
    assert not backup.due(dt.datetime(2027, 3, 1, 2, 59))          # vor 3 Uhr
    assert backup.due(dt.datetime(2027, 3, 1, 3, 0))
    backup.run(dt.datetime(2027, 3, 1, 3, 0))
    assert not backup.due(dt.datetime(2027, 3, 1, 15, 0))          # heute schon gemacht
    assert backup.due(dt.datetime(2027, 3, 2, 9, 0))               # nachholen nach Ausfall
    with models.SessionLocal() as db:
        models.set_setting(db, "backup_keep_days", "0")
        db.commit()
    assert not backup.due(dt.datetime(2027, 3, 2, 9, 0))           # aus


def test_fehler_mail_hoechstens_einmal_am_tag(monkeypatch, mails, make_user):
    make_user(role=models.ROLE_ADMIN)

    def kaputt(dest):
        raise OSError("Platte voll")
    monkeypatch.setattr(backup, "write_backup", kaputt)
    assert backup.run(dt.datetime(2027, 3, 1, 3, 0)) is None
    st = backup.settings()
    assert "Platte voll" in st["last_error"]
    assert mails and all("Backup fehlgeschlagen" in m[1] for m in mails)
    n = len(mails)
    assert not backup.due(dt.datetime(2027, 3, 1, 3, 30))          # erst nach 1 h neu versuchen
    assert backup.due(dt.datetime(2027, 3, 1, 4, 1))
    backup.run(dt.datetime(2027, 3, 1, 4, 1))
    assert len(mails) == n                                          # keine zweite Mail am selben Tag


def test_admin_oberflaeche(client, make_user):
    u = make_user()
    login(client, u.email, PW)
    assert client.post("/admin/settings/backup/now").status_code == 403
    notfall(client)
    r = client.post("/admin/settings/backup/now")
    assert "angelegt" in r.text
    name = backup.list_backups()[0]["name"]
    assert name in client.get("/admin/settings").text
    r = client.get(f"/admin/settings/backups/{name}")
    assert r.status_code == 200 and r.content[:15] == b"SQLite format 3"
    for bad in ("..%2Fhelferplan.db", "helferplan.db", "helferplan-2027-01-01.db"):
        assert client.get(f"/admin/settings/backups/{bad}").status_code == 404, bad
    client.post("/admin/settings/backup/config", data={"keep_days": "7"})
    assert backup.settings() == {**backup.settings(), "keep_days": 7, "notify": False}
