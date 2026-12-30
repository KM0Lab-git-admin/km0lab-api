"""Store and look up the generated image of a promotion.

Listings must not load ``data``: thirty offers would be several megabytes
per request. ``media_index`` reads only the columns needed to build the
public URL.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.base import NO_VALUE

from app.models import PromotionMedia


def _loaded_timestamp(row: PromotionMedia, name: str) -> datetime | None:
    value = inspect(row).attrs[name].loaded_value
    if value is NO_VALUE or value is None:
        return None
    if isinstance(value, datetime):
        return value
    return None


def media_version_from(
    *,
    updated_at: datetime | None,
    created_at: datetime | None,
    byte_size: int | None,
) -> str:
    ts = updated_at or created_at
    if ts is None:
        return str(byte_size or 0)
    return str(int(ts.timestamp()))


def media_version(row: PromotionMedia | None) -> str | None:
    if row is None:
        return None
    ts = _loaded_timestamp(row, "updated_at") or _loaded_timestamp(
        row, "created_at"
    )
    if ts is None:
        return str(row.byte_size or 0)
    return str(int(ts.timestamp()))


def media_public_path(promotion_id: str, version: str | None = None) -> str:
    path = f"/api/v1/promotions/{promotion_id}/media"
    if version:
        return f"{path}?v={version}"
    return path


async def get_promotion_media(
    db: AsyncSession, promotion_id: str
) -> PromotionMedia | None:
    stmt = select(PromotionMedia).where(
        PromotionMedia.promotion_id == promotion_id
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def media_index(
    db: AsyncSession, promotion_ids: list[str]
) -> dict[str, str]:
    """``promotion_id`` → cache version. Does not read image bytes."""
    if not promotion_ids:
        return {}
    rows = (
        await db.execute(
            select(
                PromotionMedia.promotion_id,
                PromotionMedia.updated_at,
                PromotionMedia.created_at,
                PromotionMedia.byte_size,
            ).where(PromotionMedia.promotion_id.in_(promotion_ids))
        )
    ).all()
    return {
        promotion_id: media_version_from(
            updated_at=updated_at,
            created_at=created_at,
            byte_size=byte_size,
        )
        for promotion_id, updated_at, created_at, byte_size in rows
    }


async def upsert_promotion_media(
    db: AsyncSession,
    *,
    promotion_id: str,
    data: bytes,
    content_type: str = "image/jpeg",
) -> PromotionMedia:
    existing = await get_promotion_media(db, promotion_id)
    now = datetime.utcnow()
    if existing:
        existing.content_type = content_type
        existing.data = data
        existing.byte_size = len(data)
        existing.updated_at = now
        await db.flush()
        await db.refresh(existing, attribute_names=["created_at", "updated_at"])
        return existing
    row = PromotionMedia(
        promotion_id=promotion_id,
        content_type=content_type,
        data=data,
        byte_size=len(data),
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()
    await db.refresh(row, attribute_names=["created_at", "updated_at"])
    return row


async def delete_promotion_media(
    db: AsyncSession, *, promotion_id: str
) -> bool:
    row = await get_promotion_media(db, promotion_id)
    if not row:
        return False
    await db.delete(row)
    await db.flush()
    return True
