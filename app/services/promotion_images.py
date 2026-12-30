"""Generate and store the image of one offer, off the request path."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.models import Promotion, Shop, TownPostalCode
from app.qa import is_qa_postal_code
from app.services.image_gen import (
    english_or_source,
    generate_jpeg,
    offer_prompt,
)
from app.services.promotion_media import (
    delete_promotion_media,
    upsert_promotion_media,
)

logger = logging.getLogger(__name__)


def text_fingerprint(promo: Promotion) -> tuple[str, str, str]:
    return (promo.type or "", promo.title or "", promo.detail or "")


async def shop_is_qa(db, shop: Shop) -> bool:
    if is_qa_postal_code(shop.postal_code):
        return True
    codes = (
        await db.execute(
            select(TownPostalCode.postal_code).where(
                TownPostalCode.town_id == shop.town_id
            )
        )
    ).scalars().all()
    return any(is_qa_postal_code(code) for code in codes)


def prompt_for(promo: Promotion, shop: Shop) -> str:
    categories = shop.categories if isinstance(shop.categories, list) else []
    category = ", ".join(str(item) for item in categories if item)
    source = promo.i18n_source_lang
    return offer_prompt(
        offer_type=promo.type or "",
        title=english_or_source(promo.title_i18n, promo.title, source),
        detail=english_or_source(promo.detail_i18n, promo.detail, source),
        category=category,
    )


async def generate_promotion_image(promotion_id: str) -> None:
    """Own sessions: none stays open while OpenAI works. Never raises."""
    from app import db as dbmod

    try:
        async with dbmod.SessionLocal() as session:
            promo = await session.get(Promotion, promotion_id)
            if promo is None:
                return
            shop = await session.get(Shop, promo.shop_id)
            if shop is None:
                return
            if await shop_is_qa(session, shop):
                logger.info(
                    "Image generation skipped: QA shop %s", shop.id
                )
                return
            fingerprint = text_fingerprint(promo)
            prompt = prompt_for(promo, shop)

        generated = await generate_jpeg(prompt, count_toward_cap=True)
        if generated is None:
            return
        jpeg, _cost = generated

        async with dbmod.SessionLocal() as session:
            promo = await session.get(Promotion, promotion_id)
            if promo is None or text_fingerprint(promo) != fingerprint:
                logger.info(
                    "Image discarded: offer %s changed while generating",
                    promotion_id,
                )
                return
            await upsert_promotion_media(
                session, promotion_id=promotion_id, data=jpeg
            )
            await session.commit()
    except Exception as exc:
        logger.warning(
            "Offer image task failed (%s)", type(exc).__name__
        )


async def drop_image_if_text_changed(
    db, promo: Promotion, before: tuple[str, str, str]
) -> bool:
    if text_fingerprint(promo) == before:
        return False
    await delete_promotion_media(db, promotion_id=promo.id)
    return True
