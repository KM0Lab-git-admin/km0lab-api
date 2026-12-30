"""promotion_media LONGBLOB for one image per offer.

Additive. Older APIs ignore the new table.

Revision ID: 0036_promotion_media
Revises: 0035_demo_prize
Create Date: 2026-12-30
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import LONGBLOB

revision: str = "0036_promotion_media"
down_revision: Union[str, None] = "0035_demo_prize"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table("promotion_media"):
        return
    op.create_table(
        "promotion_media",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("promotion_id", sa.String(length=32), nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("data", LONGBLOB(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["promotion_id"], ["promotions.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "promotion_id", name="uq_promotion_media_promotion_id"
        ),
    )
    op.create_index(
        "ix_promotion_media_promotion_id",
        "promotion_media",
        ["promotion_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("promotion_media"):
        return
    op.drop_index(
        "ix_promotion_media_promotion_id", table_name="promotion_media"
    )
    op.drop_table("promotion_media")
