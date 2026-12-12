import sqlite3

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app import models


def test_modelle_passen_zu_migrationen(tmp_path):
    url = f"sqlite:///{tmp_path}/neu.db"
    models.init_db(url)
    eng = create_engine(url)
    with eng.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), models.Base.metadata)
    eng.dispose()
    assert diff == [], "Modelle und Migrationen weichen ab – neue Revision anlegen"


def test_bestands_db_ohne_alembic_wird_uebernommen(tmp_path):
    """DB aus der ersten Version (ohne alembic_version) mit Daten → stamp 0001 + upgrade."""
    from alembic import command
    url = f"sqlite:///{tmp_path}/alt.db"
    command.upgrade(models.alembic_config(url), models.BASELINE)
    con = sqlite3.connect(tmp_path / "alt.db")
    con.execute("DROP TABLE alembic_version")
    con.execute("INSERT INTO events (title, slug, location, description, status, name_display, phone_mode, pin,"
                " phone_retention_days, contact, created_at) VALUES ('Alt', 'alt-x', '', '', 'offen', 'kurz',"
                " 'optional', '', 90, '', '2026-01-01')")
    con.execute("INSERT INTO log (event_id, ts, action, detail, ip) VALUES (1, '2026-01-01', 'admin', 'x', '1.2.3.4')")
    con.commit()
    con.close()

    models.init_db(url)

    eng = create_engine(url)
    insp = inspect(eng)
    assert {"users", "event_orgas"} <= set(insp.get_table_names())
    assert "actor" in {c["name"] for c in insp.get_columns("log")}
    with eng.connect() as conn:
        assert conn.exec_driver_sql("SELECT title FROM events").scalar() == "Alt"
        assert conn.exec_driver_sql("SELECT actor FROM log").scalar() == ""
    eng.dispose()
