"""Accounts, revocable sessions and the sender of a support letter."""

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("login", sa.String(), primary_key=True),
        sa.Column("username", sa.String(), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "browser_sessions",
        sa.Column("token_hash", sa.String(), primary_key=True),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )
    op.add_column(
        "tickets", sa.Column("requester", sa.String(), sa.ForeignKey("accounts.username"))
    )
    # Обновляем только данные прежнего демооператора. Тексты писем и ответов не меняем.
    op.execute("UPDATE tickets SET assignee = 'Артём' WHERE assignee = 'Анна Белова'")
    for table in ("events", "runs", "decisions"):
        op.execute(f"UPDATE {table} SET actor = 'Артём' WHERE actor = 'Анна Белова'")


def downgrade() -> None:
    op.drop_column("tickets", "requester")
    op.drop_table("browser_sessions")
    op.drop_table("accounts")
