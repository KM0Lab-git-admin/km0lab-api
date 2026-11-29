"""The five steps of the demonstration, for one account.

Points go through the ledger, once each. Sharing again, or sending the
survey again, changes nothing about the points.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DemoProgress, PointsTransaction, QrScan, Shop, Town, User
from app.services.demo_catalog import DEMO_SCORING_SHOPS
from app.services.points import apply_points, lock_user_points

SHARE_FRIEND_POINTS = 50
SHARE_SHOP_POINTS = 50
SURVEY_POINTS = 200
SCANS_REQUIRED = 3

TX_SHARE_FRIEND = "demo_share_friend"
TX_SHARE_SHOP = "demo_share_shop"
TX_SURVEY = "demo_survey"
_POINT_TYPES = frozenset(
    {"welcome", "scan", TX_SHARE_FRIEND, TX_SHARE_SHOP, TX_SURVEY}
)

WHO = (
    "Un veí o veïna",
    "Tinc un comerç",
    "Treballo a un ajuntament",
    "Soc d'una associació de comerciants",
    "Una altra cosa",
)
CONTACT_WHO = frozenset(WHO[1:4])
LIKED = (
    "L'agenda i les notícies del poble",
    "Els comerços i les seves ofertes",
    "Sumar punts escanejant",
    "Els premis",
    "Res en especial",
)
WOULD_USE = ("Sí", "Potser", "No")
MUNICIPALITY_MAX = 80
COMMENT_MAX = 500


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_survey(payload: dict, *, contact_ok: bool) -> dict:
    """The six questions, with the options written in the questionnaire."""
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    unknown = set(payload) - {
        "who",
        "municipality",
        "rating",
        "liked",
        "would_use",
        "comment",
        "phone",
    }
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    who = payload.get("who")
    if who not in WHO:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    municipality = payload.get("municipality")
    if (
        not isinstance(municipality, str)
        or not municipality.strip()
        or len(municipality.strip()) > MUNICIPALITY_MAX
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    rating = payload.get("rating")
    if type(rating) is not int or not 1 <= rating <= 5:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    liked = payload.get("liked")
    if (
        not isinstance(liked, list)
        or not liked
        or len(set(liked)) != len(liked)
        or any(item not in LIKED for item in liked)
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    would = payload.get("would_use")
    if would not in WOULD_USE:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    comment = payload.get("comment", "")
    if comment is None:
        comment = ""
    if not isinstance(comment, str) or len(comment) > COMMENT_MAX:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    if contact_ok and who not in CONTACT_WHO:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    phone = payload.get("phone", "")
    if phone is None:
        phone = ""
    if not isinstance(phone, str) or len(phone.strip()) > 80:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_survey")
    clean = {
        "who": who,
        "municipality": municipality.strip(),
        "rating": rating,
        "liked": list(liked),
        "would_use": would,
        "comment": comment.strip(),
    }
    if contact_ok and phone.strip():
        clean["phone"] = phone.strip()
    return clean


async def progress_view(db: AsyncSession, user: User) -> dict:
    row = await db.get(DemoProgress, user.id)
    scans = await _scans(db, user.id)
    done = _done(row, scans)
    if all(done.values()):
        row = await _mark_complete(db, user, row)
    points = await _demo_points(db, user.id)
    return {
        "steps": [
            {"id": "register", "done": done["register"]},
            {"id": "scan", "done": done["scan"], "count": scans, "of": SCANS_REQUIRED},
            {"id": "share_friend", "done": done["share_friend"]},
            {"id": "share_shop", "done": done["share_shop"]},
            {"id": "survey", "done": done["survey"]},
        ],
        "scans": scans,
        "points": points,
        "completed": row is not None and row.completed_at is not None,
        "demo_town_id": None if row is None else row.demo_town_id,
    }


async def share(db: AsyncSession, user: User, kind: str) -> dict:
    if kind not in {"friend", "shop"}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_share")
    await lock_user_points(db, user)
    row = await _row(db, user)
    stamp = "shared_friend_at" if kind == "friend" else "shared_shop_at"
    tx_type = TX_SHARE_FRIEND if kind == "friend" else TX_SHARE_SHOP
    amount = SHARE_FRIEND_POINTS if kind == "friend" else SHARE_SHOP_POINTS
    awarded = False
    if getattr(row, stamp) is None:
        setattr(row, stamp, _now())
        await apply_points(
            db,
            user=user,
            points=amount,
            type=tx_type,
            ref_id=user.id,
            description="Compartir la demostració",
        )
        awarded = True
    view = await progress_view(db, user)
    view["awarded"] = awarded
    return view


async def save_survey(
    db: AsyncSession, user: User, answers: dict, *, contact_ok: bool
) -> dict:
    clean = parse_survey(answers, contact_ok=contact_ok)
    await lock_user_points(db, user)
    row = await _row(db, user)
    awarded = row.survey_at is None
    row.survey_answers = clean
    row.contact_ok = contact_ok
    if awarded:
        row.survey_at = _now()
        await apply_points(
            db,
            user=user,
            points=SURVEY_POINTS,
            type=TX_SURVEY,
            ref_id=user.id,
            description="Qüestionari de la demostració",
        )
    view = await progress_view(db, user)
    view["awarded"] = awarded
    return view


async def set_town(db: AsyncSession, user: User, town_id: str) -> dict:
    town = await db.get(Town, town_id)
    if town is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="town_not_found")
    row = await _row(db, user)
    row.demo_town_id = town.id
    return await progress_view(db, user)


async def _row(db: AsyncSession, user: User) -> DemoProgress:
    row = await db.get(DemoProgress, user.id)
    if row is None:
        row = DemoProgress(user_id=user.id, contact_ok=False)
        db.add(row)
        await db.flush()
    return row


def _done(row: DemoProgress | None, scans: int) -> dict[str, bool]:
    return {
        "register": True,
        "scan": scans >= SCANS_REQUIRED,
        "share_friend": row is not None and row.shared_friend_at is not None,
        "share_shop": row is not None and row.shared_shop_at is not None,
        "survey": row is not None and row.survey_at is not None,
    }


async def _mark_complete(
    db: AsyncSession, user: User, row: DemoProgress | None
) -> DemoProgress | None:
    if row is None or row.completed_at is not None:
        return row
    row.completed_at = _now()
    await db.flush()
    return row


async def _scans(db: AsyncSession, user_id: str) -> int:
    shop_ids = list(
        (
            await db.execute(
                select(Shop.id).where(
                    Shop.is_fake.is_(True), Shop.name.in_(DEMO_SCORING_SHOPS)
                )
            )
        ).scalars().all()
    )
    if not shop_ids:
        return 0
    seen = (
        await db.execute(
            select(QrScan.shop_id)
            .where(QrScan.user_id == user_id, QrScan.shop_id.in_(shop_ids))
            .distinct()
        )
    ).scalars().all()
    return min(len(seen), SCANS_REQUIRED)


async def _demo_points(db: AsyncSession, user_id: str) -> int:
    amounts = (
        await db.execute(
            select(PointsTransaction.points).where(
                PointsTransaction.user_id == user_id,
                PointsTransaction.type.in_(_POINT_TYPES),
            )
        )
    ).scalars().all()
    return int(sum(amounts))
