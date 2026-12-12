"""Legt ein Demo-Event mit erfundenen Daten an – zum Ausprobieren.

Aufruf (im Container):  docker compose exec helferplan python -m seed.demo
Das Event steht auf „Offen“; Link steht in der Ausgabe und im Admin.
"""
import datetime as dt

from app import models
from app.admin import slugify

TITLE = "Sommerfest (Demo)"


def main() -> None:
    models.init_db()
    with models.SessionLocal() as db:
        if db.query(models.Event).filter_by(title=TITLE).first():
            print("Demo-Event existiert schon – nichts zu tun.")
            return
        sa = dt.date.today() + dt.timedelta(days=(5 - dt.date.today().weekday()) % 7 + 14)  # Samstag in ~2 Wochen
        so = sa + dt.timedelta(days=1)
        t = dt.time.fromisoformat
        ev = models.Event(
            title=TITLE, slug=slugify("sommerfest-demo"), status=models.OPEN,
            location="Sportplatz, Musterstraße 1, 12345 Musterdorf",
            description="Danke, dass du hilfst! Trag dich einfach in eine oder mehrere Schichten ein.\n"
                        "(Das ist ein Demo-Event mit erfundenen Namen.)",
            name_display=models.NAME_SHORT, phone_mode=models.PHONE_OPTIONAL, contact="Orga-Team, 0123 456789",
        )
        db.add(ev)

        def area(name, sort, **kw):
            a = models.Area(name=name, sort=sort, **kw)
            ev.areas.append(a)
            return a

        def shift(a, date, start, end, slots, label="", people=()):
            s = models.Shift(date=date, start=t(start) if start else None, end=t(end) if end else None,
                             slots=slots, label=label)
            for p in people:
                name, item = p if isinstance(p, tuple) else (p, "")
                s.signups.append(models.Signup(name=name, item=item, by_admin=True))
            a.shifts.append(s)

        aufbau = area("Auf- und Abbau", 10)
        shift(aufbau, sa - dt.timedelta(days=1), "17:00", "20:00", 6, "Aufbau", ["Max Mustermann", "Erika Musterfrau"])
        shift(aufbau, so, "18:00", "21:00", 6, "Abbau")
        theke = area("Getränke", 20)
        for d, people in ((sa, ["Lena Beispiel", "Tom Test", "Jana Muster"]), (so, ["Paul Probe"])):
            shift(theke, d, "11:00", "14:30", 3, "Schicht 1", people)
            shift(theke, d, "14:30", "18:00", 3, "Schicht 2")
        grill = area("Grill", 30)
        shift(grill, sa, "11:00", "15:00", 2, people=["Max Mustermann", "Ole Ofen"])
        shift(grill, sa, "15:00", "19:00", 2)
        kuchen = area("Kuchenspende", 40, ask_item=True, item_label="Welchen Kuchen bringst du mit?", count_hours=False)
        shift(kuchen, sa, None, None, 8, "für den ganzen Tag",
              [("Erika Musterfrau", "Käsekuchen"), ("Lena Beispiel", "Apfelstrudel")])
        orga = area("Vorab", 5, count_hours=False)
        shift(orga, None, None, None, 2, "Plakate aufhängen")
        db.commit()
        print(f"Demo angelegt: /e/{ev.slug}  – Admin: /admin/e/{ev.id}")


if __name__ == "__main__":
    main()
