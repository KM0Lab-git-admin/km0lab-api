"""One row per demonstration account.

Additive. The API that was running before ignores the new table.
Downgrade drops only this table.

Revision ID: 0034_demo_progress
Revises: 0033_invite_rings
Create Date: 2026-11-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0034_demo_progress"
down_revision: Union[str, None] = "0033_invite_rings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "demo_progress"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("user_id", sa.String(length=32), primary_key=True),
        sa.Column("demo_town_id", sa.String(length=32), nullable=True),
        sa.Column("shared_friend_at", sa.DateTime(), nullable=True),
        sa.Column("shared_shop_at", sa.DateTime(), nullable=True),
        sa.Column("survey_answers", sa.JSON(), nullable=True),
        sa.Column("survey_at", sa.DateTime(), nullable=True),
        sa.Column(
            "contact_ok", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["demo_town_id"], ["towns.id"], ondelete="SET NULL"
        ),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
