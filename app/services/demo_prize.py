"""The demonstration t-shirt: one prize, posted, not copied to real towns."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.catalog.rewards import (
    SEED_REWARD_MEDIA_DIR,
    demo_reward_id,
)
from app.models import Reward, RewardMedia, Redemption
from app.services.reward_media import media_public_path, media_version
from app.services.towns import ensure_demo_town

PRIZE_NAME = "Samarreta KM0 LAB"
PRIZE_KEY = "demo-only:Samarreta KM0 LAB"
PRIZE_POINTS = 650
PRIZE_STOCK = 10
PRIZE_TYPE = "merchandise"
CATALOG_IMAGE = "recompensa-camiseta.png"
SHIP_PURGE_DAYS = 90

PRIZE_I18N = {
    "name": {
        "ca": "Samarreta KM0 LAB",
        "es": "Camiseta KM0 LAB",
        "en": "KM0 LAB t-shirt",
    },
    "description": {
        "ca": "Samarreta de cotó per completar la demo. L'enviem a casa.",
        "es": "Camiseta de algodón por completar la demo. La enviamos a casa.",
        "en": "Cotton t-shirt for completing the demo. We post it to you.",
    },
}


def prize_id() -> str:
    return demo_reward_id(PRIZE_KEY)


@dataclass
class PrizeReport:
    created: bool = False
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    image: str | None = None

    def lines(self) -> list[str]:
        out: list[str] = []
        if self.created:
            out.append(f"created «{PRIZE_NAME}» at {PRIZE_POINTS} points, {PRIZE_STOCK} units")
        for change in self.updated:
            out.append(change)
        if self.image:
            out.append(self.image)
        if self.unchanged and not self.created and not self.updated:
            out.append("already in place")
        return out


def _image_path() -> Path | None:
    path = SEED_REWARD_MEDIA_DIR / CATALOG_IMAGE
    if path.is_file():
        return path
    nested = SEED_REWARD_MEDIA_DIR / "rewards" / CATALOG_IMAGE
    return nested if nested.is_file() else None


async def seed_demo_prize(db: AsyncSession, *, apply: bool) -> PrizeReport:
    """Create or refresh the demonstration t-shirt. Repeatable."""
    report = PrizeReport()
    town = await ensure_demo_town(db)
    rid = prize_id()
    reward = await db.get(Reward, rid)
    if reward is None:
        reward = (
            await db.execute(
                select(Reward).where(
                    Reward.town_id == town.id,
                    Reward.demo_only.is_(True),
                    Reward.name == PRIZE_NAME,
                )
            )
        ).scalars().first()
    wanted = {
        "name": PRIZE_NAME,
        "description": PRIZE_I18N["description"]["ca"],
        "type": PRIZE_TYPE,
        "points_required": PRIZE_POINTS,
        "stock": PRIZE_STOCK,
        "status": "active",
        "is_fake": True,
        "demo_only": True,
        "i18n_source_lang": "ca",
    }
    if reward is None:
        report.created = True
        if apply:
            reward = Reward(id=rid, town_id=town.id, **wanted)
            reward.name_i18n = dict(PRIZE_I18N["name"])
            reward.description_i18n = dict(PRIZE_I18N["description"])
            db.add(reward)
            await db.flush()
        else:
            return report
    else:
        for field, after in wanted.items():
            before = getattr(reward, field)
            if before != after:
                report.updated.append(f"{field}: {before} -> {after}")
                if apply:
                    setattr(reward, field, after)
        if reward.name_i18n != PRIZE_I18N["name"]:
            report.updated.append("name translations refreshed")
            if apply:
                reward.name_i18n = dict(PRIZE_I18N["name"])
        if reward.description_i18n != PRIZE_I18N["description"]:
            report.updated.append("description translations refreshed")
            if apply:
                reward.description_i18n = dict(PRIZE_I18N["description"])
        if not report.updated:
            report.unchanged += 1

    path = _image_path()
    if path is None:
        report.image = "catalog image missing"
        return report
    data = path.read_bytes()
    existing = (
        await db.execute(select(RewardMedia).where(RewardMedia.reward_id == reward.id))
    ).scalar_one_or_none()
    if existing is None or existing.data != data:
        report.image = "image attached"
        if apply:
            if existing is None:
                existing = RewardMedia(
                    reward_id=reward.id,
                    content_type="image/png",
                    data=data,
                    byte_size=len(data),
                )
                db.add(existing)
                await db.flush()
            else:
                existing.content_type = "image/png"
                existing.data = data
                existing.byte_size = len(data)
            reward.image_url = media_public_path(reward.id, media_version(existing))
    else:
        report.image = "image already attached"
    return report


@dataclass
class PurgeReport:
    cleared: int = 0

    def lines(self) -> list[str]:
        if self.cleared:
            return [f"cleared shipping data on {self.cleared} delivered redemptions"]
        return ["nothing older than 90 days still holds an address"]


async def purge_shipping_data(db: AsyncSession, *, apply: bool) -> PurgeReport:
    """Wipe ship_* on redemptions delivered more than 90 days ago."""
    report = PurgeReport()
    cutoff = datetime.now(timezone.utc) - timedelta(days=SHIP_PURGE_DAYS)
    rows = (
        (
            await db.execute(
                select(Redemption).where(
                    Redemption.delivered_at.is_not(None),
                    Redemption.delivered_at < cutoff,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if not any((row.ship_name, row.ship_address, row.ship_size, row.ship_phone)):
            continue
        report.cleared += 1
        if apply:
            row.ship_name = None
            row.ship_address = None
            row.ship_size = None
            row.ship_phone = None
    return report


async def load_demo_prize(db: AsyncSession) -> Reward | None:
    town = await ensure_demo_town(db)
    reward = (
        await db.execute(
            select(Reward)
            .options(selectinload(Reward.media))
            .where(Reward.id == prize_id())
        )
    ).scalars().first()
    if reward is not None:
        return reward
    return (
        (
            await db.execute(
                select(Reward)
                .options(selectinload(Reward.media))
                .where(
                    Reward.town_id == town.id,
                    Reward.demo_only.is_(True),
                )
            )
        )
        .scalars()
        .first()
    )
