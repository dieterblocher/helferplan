"""Webhook-Kanal pro Event (geht als „channel“ in jedem Webhook mit)

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("events") as b:
        b.add_column(sa.Column("webhook_channel", sa.String(200), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("events") as b:
        b.drop_column("webhook_channel")
