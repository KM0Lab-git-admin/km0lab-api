"""The demonstration t-shirt, and a home address on a redemption.

``rewards.demo_only`` keeps that prize out of the shared catalog.
``redemptions.ship_*`` hold the address of a prize that is posted.

Additive. The API that was running before ignores the new columns.

Revision ID: 0035_demo_prize
Revises: 0034_demo_progress
Create Date: 2026-12-13
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0035_demo_prize"
down_revision: Union[str, None] = "0034_demo_progress"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REWARDS = "rewards"
REDEMPTIONS = "redemptions"
SHIP = ("ship_name", "ship_address", "ship_size", "ship_phone")
SHIP_LEN = {"ship_name": 120, "ship_address": 255, "ship_size": 20, "ship_phone": 40}


def _columns(table: str) -> set[str]:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table(table):
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    reward_cols = _columns(REWARDS)
    if "demo_only" not in reward_cols:
        op.add_column(
            REWARDS,
            sa.Column(
                "demo_only",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )
    redemption_cols = _columns(REDEMPTIONS)
    for name in SHIP:
        if name not in redemption_cols:
            op.add_column(
                REDEMPTIONS,
                sa.Column(name, sa.String(length=SHIP_LEN[name]), nullable=True),
            )


def downgrade() -> None:
    redemption_cols = _columns(REDEMPTIONS)
    for name in reversed(SHIP):
        if name in redemption_cols:
            op.drop_column(REDEMPTIONS, name)
    reward_cols = _columns(REWARDS)
    if "demo_only" in reward_cols:
        op.drop_column(REWARDS, "demo_only")
