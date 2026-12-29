"""add the timestamp columns agent_events and ai_usage were created without

Revision ID: 072
Revises: 071
Create Date: 2026-12-28 00:00:00.000000

Migration 010 created ``agent_events`` without ``created_at`` / ``updated_at`` and
``ai_usage`` without ``updated_at``, although both models have them, so recording an
agent event failed on PostgreSQL. Existing rows take the best time they already
hold: the event time for events, the creation time for usage rows.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "072"
down_revision = "071"
branch_labels = None
depends_on = None

# (table, column, existing column its old rows are filled from); order matters.
ADDED = (
    ("agent_events", "created_at", "timestamp"),
    ("agent_events", "updated_at", "created_at"),
    ("ai_usage", "updated_at", "created_at"),
)


def _has_column(table: str, column: str) -> bool:
    if context.is_offline_mode():
        return False
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    for table, column, source in ADDED:
        if _has_column(table, column):
            continue
        op.add_column(table, sa.Column(column, sa.DateTime(timezone=True), nullable=True))
        op.execute(sa.text(f'UPDATE {table} SET {column} = "{source}"'))
        with op.batch_alter_table(table) as batch:
            batch.alter_column(
                column,
                existing_type=sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )


def downgrade() -> None:
    for table, column, _source in reversed(ADDED):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column)
