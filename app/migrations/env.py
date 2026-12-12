"""Alembic-Umgebung. Wird von models.init_db() beim Start aufgerufen,
lässt sich aber auch per CLI nutzen:  alembic revision --autogenerate -m "..." """
from alembic import context
from sqlalchemy import create_engine

from app import models

target_metadata = models.Base.metadata
url = context.config.get_main_option("sqlalchemy.url")


def run_offline() -> None:
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    engine = create_engine(url)
    with engine.connect() as conn:
        # SQLite kann kein ALTER TABLE ... → batch-Modus (Tabelle neu anlegen + kopieren)
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
