import datetime as dt
import secrets
from pathlib import Path

from sqlalchemy import (Boolean, Column, Date, DateTime, ForeignKey, Integer,
                        String, Table, Text, Time, create_engine, event, inspect)
from sqlalchemy.orm import (DeclarativeBase, Mapped, mapped_column,
                            relationship, sessionmaker)

from . import config


class Base(DeclarativeBase):
    pass


def new_slug_suffix() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(6))


# Event-Status
DRAFT, OPEN, CLOSED, ARCHIVED = "entwurf", "offen", "geschlossen", "archiv"
STATUSES = [DRAFT, OPEN, CLOSED, ARCHIVED]
STATUS_LABELS = {DRAFT: "Entwurf", OPEN: "Offen", CLOSED: "Geschlossen", ARCHIVED: "Archiv"}

# Namensanzeige
NAME_FULL, NAME_SHORT, NAME_MASKED, NAME_COUNT = "voll", "kurz", "maskiert", "zaehler"
NAME_MODES = {
    NAME_FULL: "Volle Namen (Max Mustermann)",
    NAME_SHORT: "Kurz (Max M.)",
    NAME_MASKED: "Maskiert (Ma*** Mu***)",
    NAME_COUNT: "Nur Zähler (3/4)",
}

# Handy-Abfrage
PHONE_OFF, PHONE_OPTIONAL, PHONE_REQUIRED = "aus", "optional", "pflicht"
PHONE_MODES = {PHONE_OFF: "nicht abfragen", PHONE_OPTIONAL: "optional", PHONE_REQUIRED: "Pflicht"}

# E-Mail-Abfrage (nur für die Erinnerung, nie Pflicht – keine Anmeldung für Helfer)
EMAIL_OFF, EMAIL_OPTIONAL = "aus", "optional"
EMAIL_MODES = {EMAIL_OFF: "nicht abfragen", EMAIL_OPTIONAL: "optional (für die Erinnerung)"}
DEFAULT_REMINDER_TIME = dt.time(18, 0)

# Rollen der Orga-Zugänge
ROLE_ADMIN, ROLE_ORGA = "admin", "orga"
ROLES = {ROLE_ADMIN: "Admin (alle Events, Benutzer verwalten)", ROLE_ORGA: "Orga (nur zugewiesene Events)"}

# Welche Orga-Benutzer welches Event bearbeiten dürfen
event_orgas = Table(
    "event_orgas", Base.metadata,
    Column("event_id", ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    location: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default=DRAFT)
    name_display: Mapped[str] = mapped_column(String(20), default=NAME_SHORT)
    phone_mode: Mapped[str] = mapped_column(String(20), default=PHONE_OPTIONAL)
    pin: Mapped[str] = mapped_column(String(50), default="")
    signup_deadline: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    phone_retention_days: Mapped[int] = mapped_column(Integer, default=90)
    contact: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    email_mode: Mapped[str] = mapped_column(String(20), default=EMAIL_OFF, server_default=EMAIL_OFF)
    # Erinnerung am Vortag der Schicht (Mail an Helfer mit E-Mail, Webhook mit Handynummer)
    reminder: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    reminder_time: Mapped[dt.time] = mapped_column(Time, default=DEFAULT_REMINDER_TIME, server_default="18:00:00")
    # frei wählbares Ziel, das in jedem Webhook als „channel“ mitgeht (z. B. WhatsApp-Gruppen-ID für n8n)
    webhook_channel: Mapped[str] = mapped_column(String(200), default="", server_default="")

    areas: Mapped[list["Area"]] = relationship(
        back_populates="event", cascade="all, delete-orphan", order_by="Area.sort, Area.id")
    logs: Mapped[list["LogEntry"]] = relationship(
        back_populates="event", cascade="all, delete-orphan", order_by="LogEntry.id.desc()")
    orgas: Mapped[list["User"]] = relationship(
        secondary=event_orgas, back_populates="events", order_by="User.name, User.email")

    @property
    def shifts(self) -> list["Shift"]:
        return [s for a in self.areas for s in a.shifts]

    @property
    def dates(self) -> list[dt.date | None]:
        ds = {s.date for s in self.shifts}
        return sorted(ds, key=lambda d: (d is not None, d or dt.date.min))

    @property
    def first_date(self) -> dt.date | None:
        ds = [d for d in self.dates if d]
        return ds[0] if ds else None

    @property
    def last_date(self) -> dt.date | None:
        ds = [d for d in self.dates if d]
        return ds[-1] if ds else None

    @property
    def total_slots(self) -> int:
        return sum(s.slots for s in self.shifts)

    @property
    def total_signups(self) -> int:
        return sum(len(s.signups) for s in self.shifts)

    def signup_open(self, now: dt.datetime | None = None) -> bool:
        now = now or dt.datetime.now()
        if self.status != OPEN:
            return False
        if self.signup_deadline and now > self.signup_deadline:
            return False
        return True


class Area(Base):
    __tablename__ = "areas"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"))
    name: Mapped[str] = mapped_column(String(200))
    note: Mapped[str] = mapped_column(Text, default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    ask_item: Mapped[bool] = mapped_column(Boolean, default=False)
    item_label: Mapped[str] = mapped_column(String(100), default="Was bringst du mit?")
    count_hours: Mapped[bool] = mapped_column(Boolean, default=True)

    event: Mapped[Event] = relationship(back_populates="areas")
    shifts: Mapped[list["Shift"]] = relationship(
        back_populates="area", cascade="all, delete-orphan",
        order_by="Shift.date, Shift.start, Shift.id")


class Shift(Base):
    __tablename__ = "shifts"
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    start: Mapped[dt.time | None] = mapped_column(Time, nullable=True)
    end: Mapped[dt.time | None] = mapped_column(Time, nullable=True)
    slots: Mapped[int] = mapped_column(Integer, default=1)
    label: Mapped[str] = mapped_column(String(200), default="")

    area: Mapped[Area] = relationship(back_populates="shifts")
    signups: Mapped[list["Signup"]] = relationship(
        back_populates="shift", cascade="all, delete-orphan", order_by="Signup.id")

    @property
    def free(self) -> int:
        return max(0, self.slots - len(self.signups))

    @property
    def full(self) -> bool:
        return len(self.signups) >= self.slots

    @property
    def time_text(self) -> str:
        if self.start and self.end:
            return f"{self.start:%H:%M}–{self.end:%H:%M}"
        if self.start:
            return f"ab {self.start:%H:%M}"
        return ""

    @property
    def hours(self) -> float:
        if not (self.start and self.end) or not self.area.count_hours:
            return 0.0
        a = dt.datetime.combine(dt.date.min, self.start)
        b = dt.datetime.combine(dt.date.min, self.end)
        if b < a:
            b += dt.timedelta(days=1)
        return round((b - a).total_seconds() / 3600, 2)

    def overlaps(self, other: "Shift") -> bool:
        if self.date is None or other.date is None or self.date != other.date:
            return False
        if not (self.start and self.end and other.start and other.end):
            return False
        return self.start < other.end and other.start < self.end


class Signup(Base):
    __tablename__ = "signups"
    id: Mapped[int] = mapped_column(primary_key=True)
    shift_id: Mapped[int] = mapped_column(ForeignKey("shifts.id"))
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(60), nullable=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reminded_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    item: Mapped[str] = mapped_column(String(200), default="")
    comment: Mapped[str] = mapped_column(String(300), default="")
    token: Mapped[str] = mapped_column(String(64), default="", index=True)
    by_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    shift: Mapped[Shift] = relationship(back_populates="signups")


class LogEntry(Base):
    __tablename__ = "log"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"))
    ts: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text, default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    actor: Mapped[str] = mapped_column(String(200), default="", server_default="")

    event: Mapped[Event] = relationship(back_populates="logs")


webhook_events = Table(
    "webhook_events", Base.metadata,
    Column("webhook_id", ForeignKey("webhooks.id", ondelete="CASCADE"), primary_key=True),
    Column("event_id", ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
)


class Webhook(Base):
    """Ziel für Ein-/Austragungen (z. B. n8n). Gilt für alle Events oder nur für ausgewählte."""
    __tablename__ = "webhooks"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    url: Mapped[str] = mapped_column(String(500))
    secret: Mapped[str] = mapped_column(String(200), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    all_events: Mapped[bool] = mapped_column(Boolean, default=True)
    # bekommt die Erinnerungen am Vortag – als einziger Weg mit Handynummer, nur mit Geheimnis + https
    reminders: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    events: Mapped[list[Event]] = relationship(secondary=webhook_events, order_by="Event.id")
    deliveries: Mapped[list["WebhookDelivery"]] = relationship(
        back_populates="webhook", cascade="all, delete-orphan", passive_deletes=True,
        order_by="WebhookDelivery.id.desc()")

    def applies_to(self, event_id: int | None) -> bool:
        return self.active and (self.all_events or event_id is None or event_id in {e.id for e in self.events})


class WebhookDelivery(Base):
    """Zustell-Protokoll: ein Aufruf eines Webhooks und sein Ergebnis."""
    __tablename__ = "webhook_deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    webhook_id: Mapped[int] = mapped_column(ForeignKey("webhooks.id", ondelete="CASCADE"), index=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    action: Mapped[str] = mapped_column(String(40), default="")
    summary: Mapped[str] = mapped_column(String(300), default="")
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str] = mapped_column(String(500), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)

    webhook: Mapped[Webhook] = relationship(back_populates="deliveries")


class Setting(Base):
    """Einstellungen aus der Admin-Oberfläche (z. B. SMTP). Werte als Text."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


def get_settings(db, prefix: str = "") -> dict[str, str]:
    return {s.key: s.value for s in db.query(Setting).filter(Setting.key.startswith(prefix))}


def set_setting(db, key: str, value: str) -> None:
    s = db.get(Setting, key)
    if s:
        s.value = value
    else:
        db.add(Setting(key=key, value=value))


class User(Base):
    """Orga-/Admin-Zugang. Helfer haben bewusst kein Konto."""
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(300), default="")
    role: Mapped[str] = mapped_column(String(20), default=ROLE_ORGA)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    last_login: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)

    events: Mapped[list[Event]] = relationship(
        secondary=event_orgas, back_populates="orgas", order_by="Event.id")

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def label(self) -> str:
        return self.name or self.email


engine = create_engine(config.DATABASE_URL, connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.close()


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


MIGRATIONS = Path(__file__).parent / "migrations"
BASELINE = "0001"


def alembic_config(url: str | None = None):
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.set_main_option("sqlalchemy.url", url or config.DATABASE_URL)
    return cfg


def init_db(url: str | None = None) -> None:
    """Schema per Alembic auf den neuesten Stand bringen.

    Bestands-DBs von vor Alembic (Tabellen da, aber keine alembic_version) werden
    auf den Ausgangsstand gestempelt und dann normal migriert."""
    from alembic import command
    cfg = alembic_config(url)
    eng = create_engine(url) if url else engine
    tables = set(inspect(eng).get_table_names())
    if url:
        eng.dispose()
    if "events" in tables and "alembic_version" not in tables:
        command.stamp(cfg, BASELINE)
    command.upgrade(cfg, "head")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
