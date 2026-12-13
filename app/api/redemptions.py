"""Redemptions: create (resident), manage status (admin), use voucher (merchant)."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import get_db
from app.demo import is_demo_player
from app.deps import get_current_user, require_admin, require_resident, resolve_acting_shop
from app.models import DemoProgress, Redemption, RedemptionEvent, Reward, Shop, User
from app.schemas import (
    RedemptionCreate,
    RedemptionOut,
    RedemptionStatusUpdate,
    RedemptionUseIn,
    RedemptionValidateIn,
)
from app.services.points import apply_points, lock_user_points
from app.services.towns import assign_user_to_town
from app.services.voucher_codes import allocate_voucher_code
from app.services.voucher_guard import (
    expiry_for,
    is_expired,
    is_self_validated,
    miss_refusal,
    note_attempt,
)

router = APIRouter(prefix="/redemptions", tags=["redemptions"])

VOUCHER_TYPES = {"discount", "balance"}


def derive_flow(reward_type: str) -> str:
    return "voucher_qr" if reward_type in VOUCHER_TYPES else "delivery"


def initial_status(flow: str) -> str:
    return "pending_use" if flow == "voucher_qr" else "requested"


def _can_see_ship(viewer: User | None, redemption: Redemption) -> bool:
    if viewer is None:
        return False
    if viewer.id == redemption.user_id:
        return True
    return viewer.has_role("admin") and viewer.town_id == redemption.town_id


def _to_out(
    r: Redemption, shop: Shop | None = None, *, viewer: User | None = None
) -> RedemptionOut:
    out = RedemptionOut.model_validate(r)
    updates: dict = {}
    if shop is not None:
        updates["shop_name"] = shop.name
        updates["shop_address"] = shop.address
    if not _can_see_ship(viewer, r):
        updates.update(
            ship_name=None, ship_address=None, ship_size=None, ship_phone=None
        )
    return out.model_copy(update=updates) if updates else out


async def _out(
    db: AsyncSession, redemption: Redemption, *, viewer: User | None = None
) -> RedemptionOut:
    shop = None
    if redemption.shop_id:
        shop = await db.get(Shop, redemption.shop_id)
    return _to_out(redemption, shop, viewer=viewer)


async def _pickup_shop(
    db: AsyncSession, reward: Reward, shop_id: str | None
) -> str | None:
    """A delivery may name a shop. A voucher never keeps one."""
    if derive_flow(reward.type) != "delivery" or not shop_id:
        return None
    shop = await db.get(Shop, shop_id)
    if (
        shop is None
        or shop.status != "active"
        or shop.town_id != reward.town_id
        or shop.is_fake != reward.is_fake
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid_pickup_shop"
        )
    return shop.id


async def _load(db: AsyncSession, redemption_id: str) -> Redemption | None:
    return (
        await db.execute(
            select(Redemption)
            .options(selectinload(Redemption.events))
            .where(Redemption.id == redemption_id)
        )
    ).scalars().first()


async def _lock_voucher(
    db: AsyncSession, *, code: str | None = None, redemption_id: str | None = None
) -> Redemption | None:
    stmt = select(Redemption).where(Redemption.flow == "voucher_qr")
    if code is not None:
        stmt = stmt.where(Redemption.code == code)
    else:
        stmt = stmt.where(Redemption.id == redemption_id)
    return (await db.execute(stmt.with_for_update())).scalars().first()


def _hidden() -> HTTPException:
    """Same answer as a code that does not exist. No hint that it is real."""
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="Voucher not found")


async def _mark_used(
    db: AsyncSession,
    redemption: Redemption,
    *,
    shop: Shop,
    actor: User,
    amount_applied: str | None,
) -> None:
    redemption.status = "used"
    redemption.used_at = datetime.now(timezone.utc)
    applied = amount_applied if amount_applied is not None else redemption.amount
    redemption.amount_applied = applied
    if not redemption.shop_id:
        redemption.shop_id = shop.id
    redemption.validated_by_user_id = actor.id
    redemption.self_validated = await is_self_validated(db, redemption, shop, actor)
    db.add(
        RedemptionEvent(
            redemption_id=redemption.id, status="used", note="Voucher used"
        )
    )


async def _refund(db: AsyncSession, redemption: Redemption) -> None:
    """Give the points and the unit back. Same transaction as the cancel."""
    resident = await db.get(User, redemption.user_id)
    if resident is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Cannot cancel")
    await lock_user_points(db, resident)
    # A free reward has nothing to give back. apply_points rejects zero.
    if redemption.points_spent:
        await apply_points(
            db,
            user=resident,
            points=redemption.points_spent,
            type="refund",
            town_id=redemption.town_id,
            ref_id=redemption.id,
            description="Cancelled redemption",
        )
    reward = await db.get(
        Reward, redemption.reward_id, with_for_update=True, populate_existing=True
    )
    if reward is not None and reward.stock is not None:
        reward.stock += 1
        if reward.stock > 0 and reward.status == "sold_out":
            reward.status = "active"


@router.post("", response_model=RedemptionOut, status_code=status.HTTP_201_CREATED)
async def create_redemption(
    payload: RedemptionCreate,
    user: User = Depends(require_resident),
    db: AsyncSession = Depends(get_db),
):
    await lock_user_points(db, user)
    # Locked too, so the last unit in stock cannot be redeemed twice.
    reward = await db.get(
        Reward, payload.reward_id, with_for_update=True, populate_existing=True
    )
    if (
        not reward
        or reward.status != "active"
        or reward.is_fake != user.is_fake
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Reward not available")
    if user.town_id and reward.town_id != user.town_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Out of town scope")
    if reward.stock is not None and reward.stock <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Out of stock")
    if user.points < reward.points_required:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Insufficient points")

    player = is_demo_player(user)
    if reward.demo_only and not player:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Reward not available")
    if player and not reward.demo_only:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="demo_only_prize")

    ship_name = ship_address = ship_size = ship_phone = None
    pickup_id = payload.shop_id
    if player and reward.demo_only:
        progress = await db.get(DemoProgress, user.id)
        if progress is None or progress.completed_at is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="demo_incomplete")
        ship_name = (payload.ship_name or "").strip()
        ship_address = (payload.ship_address or "").strip()
        ship_size = (payload.ship_size or "").strip()
        ship_phone = (payload.ship_phone or "").strip() or None
        if not ship_name or not ship_address or not ship_size:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, detail="shipping_required"
            )
        pickup_id = None

    flow = derive_flow(reward.type)
    code = await allocate_voucher_code(db) if flow == "voucher_qr" else None
    expires_at = await expiry_for(db, reward.town_id) if flow == "voucher_qr" else None
    redemption = Redemption(
        town_id=reward.town_id,
        user_id=user.id,
        reward_id=reward.id,
        flow=flow,
        points_spent=reward.points_required,
        status=initial_status(flow),
        code=code,
        expires_at=expires_at,
        amount=payload.amount,
        shop_id=await _pickup_shop(db, reward, pickup_id),
        ship_name=ship_name,
        ship_address=ship_address,
        ship_size=ship_size,
        ship_phone=ship_phone,
        is_fake=user.is_fake,
    )
    db.add(redemption)
    await db.flush()
    db.add(
        RedemptionEvent(
            redemption_id=redemption.id,
            status=redemption.status,
            note="Created",
            is_fake=user.is_fake,
        )
    )
    try:
        await apply_points(
            db,
            user=user,
            points=-reward.points_required,
            type="redemption",
            town_id=reward.town_id,
            ref_id=redemption.id,
            description=f"Redeemed {reward.name}",
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if reward.stock is not None:
        reward.stock -= 1
        if reward.stock <= 0:
            reward.status = "sold_out"

    # Link resident to town on first redemption if missing.
    await assign_user_to_town(db, user, reward.town_id)

    await db.commit()
    redemption = await _load(db, redemption.id)
    return await _out(db, redemption, viewer=user)  # type: ignore[arg-type]


@router.get("", response_model=list[RedemptionOut])
async def list_redemptions(
    status_filter: str | None = Query(default=None, alias="status"),
    reward_type: str | None = None,
    shop_id: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Redemption).options(selectinload(Redemption.events)).where(
        Redemption.is_fake.is_(user.is_fake)
    )
    if user.has_role("admin"):
        if not user.town_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Admin has no town")
        stmt = stmt.where(Redemption.town_id == user.town_id)
    elif user.has_role("merchant") and not user.has_role("resident"):
        stmt = stmt.where(Redemption.shop_id == user.shop_id)
    elif user.has_role("merchant") and user.has_role("resident"):
        # Dual role: own redemptions + shop queue (client can filter).
        stmt = stmt.where(
            or_(Redemption.user_id == user.id, Redemption.shop_id == user.shop_id)
        )
    else:
        stmt = stmt.where(Redemption.user_id == user.id)
    if status_filter:
        stmt = stmt.where(Redemption.status == status_filter)
    if shop_id:
        stmt = stmt.where(Redemption.shop_id == shop_id)
    if reward_type:
        stmt = stmt.join(Reward).where(Reward.type == reward_type)
    stmt = stmt.order_by(Redemption.requested_at.desc())
    rows = (await db.execute(stmt)).scalars().unique().all()
    return [await _out(db, r, viewer=user) for r in rows]


async def _count_miss(db: AsyncSession, shop_id: str, exc: HTTPException) -> None:
    """The try counts toward the cap. The answer the shop sees stays."""
    await note_attempt(db, shop_id, success=False)
    raise exc


def _refuse_unusable(redemption: Redemption) -> None:
    if is_expired(redemption):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="expired")
    if redemption.status == "used":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="already_used")
    if redemption.status == "cancelled":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="cancelled")
    if redemption.status != "pending_use":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Not pending use")


@router.post("/validate", response_model=RedemptionOut)
async def validate_voucher(
    payload: RedemptionValidateIn,
    shop: Shop = Depends(resolve_acting_shop),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Merchant validates a voucher by its 5-digit code (lookup + use)."""
    blocked = await miss_refusal(db, shop.id)
    if blocked is not None:
        return blocked
    redemption = await _lock_voucher(db, code=payload.code)
    if (
        not redemption
        or redemption.is_fake != shop.is_fake
        or redemption.town_id != shop.town_id
    ):
        await note_attempt(db, shop.id, success=False)
        raise _hidden()
    if redemption.shop_id and redemption.shop_id != shop.id:
        await _count_miss(
            db,
            shop.id,
            HTTPException(status.HTTP_403_FORBIDDEN, detail="Out of shop scope"),
        )
    try:
        _refuse_unusable(redemption)
    except HTTPException as exc:
        await _count_miss(db, shop.id, exc)
    await _mark_used(
        db, redemption, shop=shop, actor=actor, amount_applied=payload.amount_applied
    )
    await note_attempt(db, shop.id, success=True)
    redemption = await _load(db, redemption.id)
    return await _out(db, redemption, viewer=actor)  # type: ignore[arg-type]


@router.patch("/{redemption_id}/status", response_model=RedemptionOut)
async def update_status(
    redemption_id: str,
    payload: RedemptionStatusUpdate,
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    redemption = await db.get(
        Redemption, redemption_id, with_for_update=True, populate_existing=True
    )
    if not redemption or redemption.town_id != user.town_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Redemption not found")
    # A used or delivered reward has already left. Nothing moves it back.
    if (
        redemption.status in {"used", "delivered"}
        and payload.status != redemption.status
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Cannot cancel")
    if payload.status == "cancelled":
        if redemption.status == "cancelled" or redemption.payment_id is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="Cannot cancel")
        await _refund(db, redemption)
    elif redemption.status == "cancelled":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Cannot cancel")
    redemption.status = payload.status
    if payload.status == "delivered":
        redemption.delivered_at = datetime.now(timezone.utc)
    if payload.status == "used":
        redemption.used_at = datetime.now(timezone.utc)
    db.add(
        RedemptionEvent(
            redemption_id=redemption.id,
            status=payload.status,
            note=payload.note,
        )
    )
    await db.commit()
    redemption = await _load(db, redemption_id)
    return await _out(db, redemption, viewer=user)  # type: ignore[arg-type]


@router.post("/{redemption_id}/use", response_model=RedemptionOut)
async def use_voucher(
    redemption_id: str,
    payload: RedemptionUseIn,
    shop: Shop = Depends(resolve_acting_shop),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    redemption = await _lock_voucher(db, redemption_id=redemption_id)
    if (
        not redemption
        or redemption.is_fake != shop.is_fake
        or redemption.town_id != shop.town_id
    ):
        raise _hidden()
    if redemption.shop_id and redemption.shop_id != shop.id:
        await _count_miss(
            db,
            shop.id,
            HTTPException(status.HTTP_403_FORBIDDEN, detail="Out of shop scope"),
        )
    try:
        _refuse_unusable(redemption)
    except HTTPException as exc:
        await _count_miss(db, shop.id, exc)
    await _mark_used(
        db, redemption, shop=shop, actor=actor, amount_applied=payload.amount_applied
    )
    await db.commit()
    redemption = await _load(db, redemption_id)
    return await _out(db, redemption, viewer=actor)  # type: ignore[arg-type]
