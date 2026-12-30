"""Find offers and catalog rewards that have no image, and fill them."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Promotion, PromotionMedia, Reward, RewardMedia, Shop
from app.services.image_gen import (
    english_or_source,
    fallback_cost_usd,
    generate_jpeg,
    reward_prompt,
)
from app.services.promotion_images import prompt_for, shop_is_qa
from app.services.promotion_media import upsert_promotion_media
from app.services.reward_media import (
    media_public_path,
    media_version,
    upsert_reward_media_bytes,
)


@dataclass
class ImageReport:
    listed: list[str] = field(default_factory=list)
    generated: int = 0
    failed: int = 0
    pending: int = 0
    skipped_limit: int = 0
    cost: float = 0.0
    estimated: float = 0.0

    def lines(self) -> list[str]:
        out = list(self.listed)
        if self.skipped_limit:
            out.append(f"fuera del límite: {self.skipped_limit}")
        if self.estimated:
            out.append(
                f"coste estimado aproximado: {self.estimated:.4f} USD"
            )
        if self.generated or self.failed or self.pending:
            out.append(
                f"generadas: {self.generated}; fallidas: {self.failed}; "
                f"pendientes: {self.pending}; coste real: {self.cost:.4f} USD"
            )
        return out


async def _offers_missing(db: AsyncSession) -> list[tuple[Promotion, Shop]]:
    have = select(PromotionMedia.promotion_id)
    rows = (
        await db.execute(
            select(Promotion, Shop)
            .join(Shop, Shop.id == Promotion.shop_id)
            .where(
                Promotion.active.is_(True),
                Shop.status == "active",
                Promotion.id.notin_(have),
            )
            .order_by(Promotion.created_at.asc())
        )
    ).all()
    out: list[tuple[Promotion, Shop]] = []
    for promo, shop in rows:
        if await shop_is_qa(db, shop):
            continue
        out.append((promo, shop))
    return out


async def _rewards_missing(db: AsyncSession) -> list[Reward]:
    have = select(RewardMedia.reward_id)
    return list(
        (
            await db.execute(
                select(Reward)
                .where(
                    Reward.is_fake.is_(True),
                    Reward.id.notin_(have),
                )
                .order_by(Reward.created_at.asc())
            )
        ).scalars().all()
    )


async def generate_missing(
    db: AsyncSession,
    *,
    only: str,
    limit: int,
    apply: bool,
) -> ImageReport:
    report = ImageReport()
    jobs: list[tuple[str, str, object]] = []
    if only in ("offers", "all"):
        for promo, shop in await _offers_missing(db):
            jobs.append(("offer", f"oferta {shop.name}: {promo.title}", (promo, shop)))
    if only in ("rewards", "all"):
        for reward in await _rewards_missing(db):
            jobs.append(("reward", f"premio {reward.name}", reward))

    chosen = jobs[: max(limit, 0)]
    report.skipped_limit = max(0, len(jobs) - len(chosen))
    report.estimated = fallback_cost_usd() * len(chosen)
    for _kind, label, _payload in chosen:
        report.listed.append(label)

    if not apply:
        report.pending = len(chosen)
        return report

    for kind, label, payload in chosen:
        if kind == "offer":
            promo, shop = payload  # type: ignore[misc]
            prompt = prompt_for(promo, shop)
        else:
            reward = payload  # type: ignore[assignment]
            source = reward.i18n_source_lang
            prompt = reward_prompt(
                name=english_or_source(
                    reward.name_i18n, reward.name, source
                ),
                description=english_or_source(
                    reward.description_i18n, reward.description, source
                ),
            )
        generated = await generate_jpeg(prompt, count_toward_cap=False)
        if generated is None:
            report.failed += 1
            continue
        jpeg, cost = generated
        report.cost += cost
        if kind == "offer":
            promo, _shop = payload  # type: ignore[misc]
            await upsert_promotion_media(
                db, promotion_id=promo.id, data=jpeg
            )
        else:
            reward = payload  # type: ignore[assignment]
            row = await upsert_reward_media_bytes(
                db, reward_id=reward.id, data=jpeg
            )
            reward.image_url = media_public_path(
                reward.id, media_version(row)
            )
        await db.commit()
        report.generated += 1

    remaining_offers = (
        await _offers_missing(db) if only in ("offers", "all") else []
    )
    remaining_rewards = (
        await _rewards_missing(db) if only in ("rewards", "all") else []
    )
    report.pending = len(remaining_offers) + len(remaining_rewards)
    return report
