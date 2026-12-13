"""Erinnerung am Vortag: E-Mail der Helfer (optional), Erinnerungs-Zeit pro Event, Erinnerungs-Webhooks

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("events") as b:
        b.add_column(sa.Column("email_mode", sa.String(20), nullable=False, server_default="aus"))
        b.add_column(sa.Column("reminder", sa.Boolean(), nullable=False, server_default="0"))
        b.add_column(sa.Column("reminder_time", sa.Time(), nullable=False, server_default="18:00:00"))
    with op.batch_alter_table("signups") as b:
        b.add_column(sa.Column("email", sa.String(200), nullable=True))
        b.add_column(sa.Column("reminded_at", sa.DateTime(), nullable=True))
    with op.batch_alter_table("webhooks") as b:
        b.add_column(sa.Column("reminders", sa.Boolean(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("webhooks") as b:
        b.drop_column("reminders")
    with op.batch_alter_table("signups") as b:
        b.drop_column("reminded_at")
        b.drop_column("email")
    with op.batch_alter_table("events") as b:
        b.drop_column("reminder_time")
        b.drop_column("reminder")
        b.drop_column("email_mode")
