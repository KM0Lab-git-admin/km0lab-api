"""Shop CRUD (admin) + merchant profile / QR / binary media."""

import logging
from datetime import datetime, timedelta, timezone

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db
from app.catalog.email_shop_review import ADMIN_NEW, APPROVED, RECEIVED, REJECTED
from app.email import send_shop_invite_email, send_shop_review_email
from app.demo import DEMO_TOWN_SLUG, is_demo_postal_code, resolve_public_demo
from app.qa import is_qa_postal_code
from app.deps import (
    assert_shop_scope,
    assert_town_scope,
    get_current_user,
    get_optional_user,
    require_admin,
    resolve_acting_shop,
)
from app.catalog.i18n import DEFAULT_LANG, normalize_lang, resolve_i18n
from app.models import QrScan, Shop, Town, User
from app.ratelimit import limiter
from app.roles import (
    ROLE_ADMIN,
    ROLE_MERCHANT,
    ROLE_RESIDENT,
    flags_from_roles,
)
from app.schemas import (
    QrOut,
    ShopCreate,
    ShopOut,
    ShopResidentOut,
    ShopProfileUpdate,
    ShopUpdate,
)
from app.schemas.invites import ShopPublicSignupIn, ShopPublicSignupOut
from app.schemas.shops import ShopMediaOut, ShopRejectIn, ShopReviewOut
from app.services.action_grants import ACTION_TYPE_QR_SCAN, find_active_action
from app.services.i18n_fields import apply_text_i18n
from app.services.shop_categories import resolve_category_slugs
from app.services.media_http import media_bytes_response, media_not_found_response
from app.services.shop_media import (
    delete_shop_media,
    get_shop_media,
    media_kinds_present,
    media_public_path,
    upsert_shop_media,
)
from app.services.shop_qr import (
    QR_KIND,
    build_scan_url,
    ensure_shop_qr,
    qr_png_url,
)
from app.services.invitations import attach_business_conversion
from app.services.localities import (
    LocalityRefused,
    locality_for_postal_code,
    resolve_shop_locality,
)
from app.services.shop_review import (
    SHOP_REJECTED,
    SHOP_REVIEW,
    STANDING,
    ReviewRefused,
    approve_shop,
    reject_shop,
    review_checks,
    shops_with_tax_id,
)
from app.services.tax_id import is_valid_tax_id, normalize_tax_id
from app.services.towns import get_postal_code

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/shops", tags=["shops"])

DEFAULT_COOLDOWN_DAYS = 30


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _available_at(last_scan_at: datetime, cooldown_days: int) -> datetime:
    return _aware(last_scan_at) + timedelta(days=cooldown_days)


async def _shop_out(
    db: AsyncSession,
    shop: Shop,
    *,
    lang: str | None = None,
    fallback_lang: str | None = None,
    public: bool = False,
) -> ShopOut:
    """``public``: the card residents and visitors get. It leaves out what
    only the shop and its admin need — the scan code (it would let anyone
    collect the visit without going) and the contact email and tax id."""
    kinds = await media_kinds_present(db, shop.id)
    has_logo = "logo" in kinds
    has_hero = "hero" in kinds
    town = await db.get(Town, shop.town_id)
    data = ShopOut.model_validate(shop)
    show_demo_qr = bool(
        public
        and shop.is_fake
        and shop.qr_code
        and town is not None
        and town.slug == DEMO_TOWN_SLUG
    )
    fb = fallback_lang or DEFAULT_LANG
    resolved = normalize_lang(lang) if lang else fb
    data.description = resolve_i18n(
        shop.description_i18n, resolved, fb, legacy=shop.description
    )
    return data.model_copy(
        update={
            # What a resident reads next to a shop is its town, not the
            # municipality that manages it.
            "town_name": shop.locality.name
            if shop.locality is not None
            else (town.name if town else None),
            "has_qr": bool(shop.qr_code),
            **(
                {
                    "qr_code": shop.qr_code if show_demo_qr else None,
                    "scan_url": build_scan_url(shop.qr_code) if show_demo_qr else None,
                    "contact_email": "",
                    "tax_id": None,
                    "review_note": None,
                }
                if public
                else {}
            ),
            "has_logo": has_logo,
            "has_hero": has_hero,
            "logo_url": media_public_path(shop.id, "logo")
            if has_logo
            else shop.logo_url,
            "hero_url": media_public_path(shop.id, "hero")
            if has_hero
            else shop.hero_url,
        }
    )


async def _shop_locality_id(
    db: AsyncSession,
    *,
    town_id: str,
    locality_id: str | None = None,
    postal_code: str | None = None,
) -> str | None:
    """Town of the municipality for a shop, or 422 when it cannot be told."""
    try:
        locality = await resolve_shop_locality(
            db, town_id=town_id, locality_id=locality_id, postal_code=postal_code
        )
    except LocalityRefused as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.code
        ) from exc
    return locality.id if locality is not None else None


async def _default_lang_for_shop(db: AsyncSession, shop: Shop) -> str:
    town = await db.get(Town, shop.town_id)
    return (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG


async def _apply_shop_description_i18n(
    shop: Shop,
    *,
    description: str | None,
    description_i18n: dict | None,
    i18n_source_lang: str | None,
    default_lang: str,
) -> None:
    src = i18n_source_lang or shop.i18n_source_lang or default_lang
    shop.i18n_source_lang = normalize_lang(src)
    filled, plain = await apply_text_i18n(
        payload_i18n=description_i18n,
        payload_plain=description,
        existing_i18n=shop.description_i18n,
        existing_plain=shop.description,
        source_lang=src,
        default_lang=default_lang,
    )
    shop.description_i18n = filled
    shop.description = plain or None


async def _qr_out(db: AsyncSession, shop: Shop, *, is_fake: bool) -> QrOut:
    if shop.status in (SHOP_REVIEW, SHOP_REJECTED):
        # No QR exists for a shop nobody has approved.
        raise HTTPException(status.HTTP_409_CONFLICT, detail="shop_in_review")
    await ensure_shop_qr(db, shop)
    total_scans = (
        await db.execute(
            select(func.count())
            .select_from(QrScan)
            .where(QrScan.shop_id == shop.id, QrScan.is_fake.is_(is_fake))
        )
    ).scalar_one()
    points_awarded = (
        await db.execute(
            select(func.coalesce(func.sum(QrScan.points), 0)).where(
                QrScan.shop_id == shop.id, QrScan.is_fake.is_(is_fake)
            )
        )
    ).scalar_one()
    assert shop.qr_code is not None
    return QrOut(
        shop_id=shop.id,
        qr_code=shop.qr_code,
        scan_url=build_scan_url(shop.qr_code),
        png_url=qr_png_url(shop),
        visit_points=shop.visit_points,
        total_scans=total_scans,
        points_awarded=int(points_awarded),
    )


@router.get("/public", response_model=list[ShopOut])
async def list_shops_public(
    postal_code: str = Query(
        ...,
        min_length=4,
        max_length=10,
        description="Postal code that resolves to a town (e.g. 08380)",
    ),
    lang: str | None = Query(
        default=None,
        description="Response language (ca|es|en). Defaults to the town's default_lang.",
    ),
    demo: bool = Query(
        default=False,
        description="If true, return the fake/demo partition (is_fake=true)",
    ),
    db: AsyncSession = Depends(get_db),
):
    """Public shops catalog for the residents app (no auth).

    Resolves ``postal_code`` → town, then returns active shops with
    description translated to ``lang``.
    """
    postal = await get_postal_code(db, postal_code.strip())
    if postal is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="Unknown postal code",
        )
    town = await db.get(Town, postal.town_id)
    fallback = (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG
    use_demo = resolve_public_demo(postal.postal_code, demo)

    rows = (
        await db.execute(
            select(Shop)
            .where(
                Shop.town_id == postal.town_id,
                Shop.is_fake.is_(use_demo),
                Shop.status == "active",
            )
            .order_by(Shop.created_at.desc())
        )
    ).scalars().all()
    return [
        await _shop_out(db, s, lang=lang, fallback_lang=fallback, public=True)
        for s in rows
    ]


def _public_signup_limit() -> str:
    env = get_settings().environment.lower().strip()
    return "30/hour" if env in {"development", "staging"} else "10/hour"


@router.post("/public-signup", response_model=ShopPublicSignupOut)
@limiter.limit(_public_signup_limit)
async def public_shop_signup(
    request: Request,
    payload: ShopPublicSignupIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """A shop asks to join. It waits in ``review`` until the administrator
    of its municipality approves it: nothing of it is public and it has no
    QR until then (``app/services/shop_review.py``).

    The request carries the session of whoever asks, and the contact email
    is theirs: that is the confirmed email. What the machine can tell is
    wrong (tax id, postal code, duplicates) is refused here.
    """
    email = payload.contact_email.lower()
    if user.email.lower() != email:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="email_not_verified")
    if user.has_role(ROLE_ADMIN):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Admin cannot also be merchant"
        )
    if user.has_role(ROLE_MERCHANT) or user.shop_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Merchant already has a shop",
        )
    if not is_valid_tax_id(payload.tax_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, detail="tax_id_invalid"
        )

    postal = await get_postal_code(db, payload.postal_code.strip())
    town = await db.get(Town, postal.town_id) if postal is not None else None
    if postal is None or town is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Unknown postal code")
    # Shops registered in the QA territory are test data (erasable), and
    # only a test account registers them. Nobody registers a shop in Demo.
    shop_is_fake = is_qa_postal_code(postal.postal_code)
    if is_demo_postal_code(postal.postal_code) or user.is_fake != shop_is_fake:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="postal_code_not_allowed"
        )

    # One standing request or shop per email, wherever it is.
    duplicate = (
        await db.execute(
            select(Shop.id).where(
                Shop.contact_email == email,
                Shop.status.in_(STANDING),
                Shop.is_fake.is_(shop_is_fake),
            )
        )
    ).first()
    if duplicate:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Shop already registered for this email"
        )
    if await shops_with_tax_id(
        db, town_id=postal.town_id, tax_id=payload.tax_id, is_fake=shop_is_fake
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="tax_id_already_registered"
        )

    categories = await resolve_category_slugs(db, payload.categories)
    shop = Shop(
        town_id=postal.town_id,
        locality_id=await _shop_locality_id(
            db, town_id=postal.town_id, postal_code=postal.postal_code
        ),
        name=payload.name.strip(),
        categories=categories,
        contact_email=email,
        tax_id=normalize_tax_id(payload.tax_id),
        visit_points=town.default_visit_points,
        address=payload.address,
        postal_code=payload.postal_code.strip(),
        phone=payload.phone,
        website=payload.website,
        description=payload.description,
        status=SHOP_REVIEW,
        is_fake=shop_is_fake,
    )
    db.add(shop)
    await db.flush()
    # Whoever invited the shop is noted now and paid when it is approved.
    await attach_business_conversion(db, shop=shop, invite_code=payload.invite_code)
    applicant_lang = user.lang
    await db.commit()
    await db.refresh(shop)

    lang = town.default_lang or DEFAULT_LANG
    await _review_email(RECEIVED, shop, town, to=email, lang=applicant_lang or lang)
    for admin_email in await _town_admin_emails(db, shop):
        await _review_email(ADMIN_NEW, shop, town, to=admin_email, lang=lang)

    return ShopPublicSignupOut(
        shop_id=shop.id,
        status=shop.status,
        contact_email=email,
        needs_otp=False,
        message="Request received. The shop goes live when it is approved.",
    )


async def _town_admin_emails(db: AsyncSession, shop: Shop) -> list[str]:
    """Who validates the requests of this shop's municipality."""
    rows = (
        await db.execute(
            select(User).where(User.is_admin.is_(True), User.is_fake.is_(shop.is_fake))
        )
    ).scalars().all()
    return [u.email for u in rows if u.town_id == shop.town_id]


async def _review_email(
    kind: str,
    shop: Shop,
    town: Town | None,
    *,
    to: str,
    lang: str,
    reason: str | None = None,
) -> None:
    """One of the emails of a request. Make-believe shops (QA) get none; a
    failed email never undoes the step that was taken."""
    if shop.is_fake:
        return
    place = (
        shop.locality.name if shop.locality is not None else (town.name if town else "")
    )
    try:
        await send_shop_review_email(
            kind, to, shop_name=shop.name, town=place, reason=reason, lang=lang
        )
    except Exception:
        logger.exception(
            "Shop review email (%s) could not be sent (shop %s)", kind, shop.id
        )


async def _resident_shop_catalog(
    db: AsyncSession,
    *,
    postal,
    lang: str | None,
    fallback: str,
    use_demo: bool,
    user: User | None,
) -> list[ShopResidentOut]:
    rows = (
        await db.execute(
            select(Shop)
            .where(
                Shop.town_id == postal.town_id,
                Shop.is_fake.is_(use_demo),
                Shop.status == "active",
            )
            .order_by(Shop.created_at.desc())
        )
    ).scalars().all()
    if not rows:
        return []

    last_by_shop: dict[str, QrScan] = {}
    cooldown_days = DEFAULT_COOLDOWN_DAYS
    if user is not None:
        shop_ids = [s.id for s in rows]
        last_scans = (
            await db.execute(
                select(QrScan)
                .where(
                    QrScan.user_id == user.id,
                    QrScan.shop_id.in_(shop_ids),
                )
                .order_by(QrScan.created_at.desc())
            )
        ).scalars().all()
        for scan in last_scans:
            if scan.shop_id not in last_by_shop:
                last_by_shop[scan.shop_id] = scan
        action = await find_active_action(
            db,
            action_type=ACTION_TYPE_QR_SCAN,
            user=user,
            town_id=postal.town_id,
        )
        if action is not None and action.cooldown_days is not None:
            cooldown_days = action.cooldown_days

    now = datetime.now(timezone.utc)
    out: list[ShopResidentOut] = []
    for shop in rows:
        base = await _shop_out(
            db, shop, lang=lang, fallback_lang=fallback, public=True
        )
        last = last_by_shop.get(shop.id)
        scanned = last is not None
        available_at: str | None = None
        scan_available = True
        if last is not None:
            nxt = _available_at(last.created_at, cooldown_days)
            available_at = nxt.date().isoformat()
            scan_available = now >= nxt
        out.append(
            ShopResidentOut(
                **base.model_dump(),
                scanned=scanned,
                last_scanned_at=last.created_at if last else None,
                available_at=available_at,
                scan_available=scan_available,
            )
        )
    return out


@router.get("/for-me", response_model=list[ShopResidentOut])
async def list_shops_for_resident(
    postal_code: str | None = Query(
        default=None,
        min_length=4,
        max_length=10,
        description=(
            "Postal code that resolves to a town. "
            "Defaults to the authenticated user's postal_code."
        ),
    ),
    lang: str | None = Query(
        default=None,
        description="Response language (ca|es|en). Defaults to the town's default_lang.",
    ),
    demo: bool = Query(
        default=False,
        description=(
            "Guest / stale-token fallback: request the fake partition. "
            "Ignored when the caller is a valid resident (uses user.is_fake)."
        ),
    ),
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    """Resident shop list for a town, with this user's QR scan state.

    Note: ``GET /shops/me`` is the merchant profile; this endpoint is the
    resident catalog with ``scanned`` / ``scan_available`` per shop.
    Partition matches ``user.is_fake`` (same as ``POST /scans``).

    Missing, expired or unknown JWT does **not** 401: the public catalog
    is returned (scan fields at defaults) so a stale demo session still
    loads shops.
    """
    if user is not None and not user.has_role(ROLE_RESIDENT):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Insufficient role"
        )

    cp = (postal_code or (user.postal_code if user else None) or "").strip()
    if not cp:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="postal_code required (query or user profile)",
        )
    postal = await get_postal_code(db, cp)
    if postal is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="Unknown postal code",
        )
    town = await db.get(Town, postal.town_id)
    fallback = (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG
    if user is not None:
        # The side is the account's own (its postal code), never the one of
        # the town being looked at: a real resident browsing the demo stays
        # real, and sees none of its make-believe shops.
        use_demo = user.is_fake
    else:
        use_demo = resolve_public_demo(postal.postal_code, demo)

    return await _resident_shop_catalog(
        db,
        postal=postal,
        lang=lang,
        fallback=fallback,
        use_demo=use_demo,
        user=user,
    )


@router.get("", response_model=list[ShopOut])
async def list_shops(
    status_filter: str | None = Query(default=None, alias="status"),
    q: str | None = None,
    lang: str | None = Query(default=None),
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    if not user.town_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Admin has no town")
    stmt = select(Shop).where(
        Shop.town_id == user.town_id,
        Shop.is_fake.is_(user.is_fake),
    )
    if status_filter:
        stmt = stmt.where(Shop.status == status_filter)
    if q:
        stmt = stmt.where(Shop.name.ilike(f"%{q}%"))
    stmt = stmt.order_by(Shop.created_at.desc())
    rows = (await db.execute(stmt)).scalars().all()
    town = await db.get(Town, user.town_id)
    fallback = (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG
    return [await _shop_out(db, s, lang=lang, fallback_lang=fallback) for s in rows]


@router.post("", response_model=ShopOut, status_code=status.HTTP_201_CREATED)
async def create_shop(
    payload: ShopCreate,
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    if not user.town_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Admin has no town")
    categories = await resolve_category_slugs(db, payload.categories)
    locality_id = await _shop_locality_id(
        db,
        town_id=user.town_id,
        locality_id=payload.locality_id,
        postal_code=payload.postal_code,
    )
    town = await db.get(Town, user.town_id)
    default_lang = (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG
    visit_points = (
        payload.visit_points
        if payload.visit_points is not None
        else (town.default_visit_points if town else 10)
    )
    shop = Shop(
        town_id=user.town_id,
        locality_id=locality_id,
        name=payload.name,
        emoji=payload.emoji,
        categories=categories,
        contact_email=payload.contact_email.lower(),
        tax_id=payload.tax_id,
        visit_points=visit_points,
        address=payload.address,
        postal_code=payload.postal_code,
        phone=payload.phone,
        website=payload.website,
        opening_hours=(
            payload.opening_hours.model_dump() if payload.opening_hours else None
        ),
        status="pending",
        is_fake=user.is_fake,
    )
    if payload.description is not None or payload.description_i18n is not None:
        await _apply_shop_description_i18n(
            shop,
            description=payload.description,
            description_i18n=payload.description_i18n,
            i18n_source_lang=payload.i18n_source_lang,
            default_lang=default_lang,
        )
    db.add(shop)
    await db.flush()
    await ensure_shop_qr(db, shop)
    await db.commit()
    await db.refresh(shop)
    await _tell_the_shop(shop, town, lang=default_lang)
    return await _shop_out(db, shop, fallback_lang=default_lang)


async def _tell_the_shop(shop: Shop, town: Town | None, *, lang: str) -> None:
    """Email the shop that it has been registered and how to get in.

    Registering it with that email is the invitation, and nothing else tells
    the shop. Make-believe shops (demo, QA) are told nothing. If the email
    fails the shop is registered all the same: the administrator can still
    tell them, as before.
    """
    if shop.is_fake:
        return
    place = (
        shop.locality.name if shop.locality is not None else (town.name if town else "")
    )
    # "At the suggestion of X" only when X is an organisation the shop knows
    # (the council, the traders' association), not the place's own name.
    entity = (town.entity_name if town else "").strip()
    if entity.casefold() in {place.casefold(), (town.name if town else "").casefold()}:
        entity = ""
    try:
        await send_shop_invite_email(
            shop.contact_email,
            shop_name=shop.name,
            town=place,
            entity=entity or None,
            lang=lang,
        )
    except Exception:
        logger.exception("Shop invite email could not be sent (shop %s)", shop.id)


@router.get("/me", response_model=ShopOut)
async def get_my_shop(
    lang: str | None = Query(default=None),
    shop: Shop = Depends(resolve_acting_shop),
    db: AsyncSession = Depends(get_db),
):
    fallback = await _default_lang_for_shop(db, shop)
    return await _shop_out(db, shop, lang=lang, fallback_lang=fallback)


@router.patch("/me", response_model=ShopOut)
async def update_my_shop(
    payload: ShopProfileUpdate,
    shop: Shop = Depends(resolve_acting_shop),
    db: AsyncSession = Depends(get_db),
):
    default_lang = await _default_lang_for_shop(db, shop)
    data = payload.model_dump(exclude_unset=True)
    if "categories" in data:
        data["categories"] = await resolve_category_slugs(db, data["categories"])
    description = data.pop("description", None)
    description_i18n = data.pop("description_i18n", None)
    i18n_source_lang = data.pop("i18n_source_lang", None)
    for field, value in data.items():
        setattr(shop, field, value)
    if any(v is not None for v in (description, description_i18n, i18n_source_lang)):
        await _apply_shop_description_i18n(
            shop,
            description=description,
            description_i18n=description_i18n,
            i18n_source_lang=i18n_source_lang or shop.i18n_source_lang,
            default_lang=default_lang,
        )
    await db.commit()
    await db.refresh(shop)
    return await _shop_out(db, shop, fallback_lang=default_lang)


@router.put("/me/media/{kind}", response_model=ShopMediaOut)
async def upload_my_media(
    kind: str,
    file: UploadFile = File(...),
    shop: Shop = Depends(resolve_acting_shop),
    db: AsyncSession = Depends(get_db),
):
    row = await upsert_shop_media(db, shop_id=shop.id, kind=kind, upload=file)
    await db.commit()
    return ShopMediaOut(
        shop_id=shop.id,
        kind=row.kind,
        content_type=row.content_type,
        byte_size=row.byte_size,
        url=media_public_path(shop.id, row.kind),
    )


@router.delete("/me/media/{kind}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_media(
    kind: str,
    shop: Shop = Depends(resolve_acting_shop),
    db: AsyncSession = Depends(get_db),
):
    deleted = await delete_shop_media(db, shop_id=shop.id, kind=kind)
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Media not found")
    await db.commit()


@router.get("/me/qr", response_model=QrOut)
async def get_my_qr(
    shop: Shop = Depends(resolve_acting_shop),
    db: AsyncSession = Depends(get_db),
):
    """Merchant 'Mi QR' screen: PNG URL + scan/points stats."""
    out = await _qr_out(db, shop, is_fake=shop.is_fake)
    await db.commit()
    return out


@router.post("/me/qr", response_model=QrOut)
async def generate_my_qr(
    shop: Shop = Depends(resolve_acting_shop),
    db: AsyncSession = Depends(get_db),
):
    """Idempotent: ensure token+PNG exist (does not rotate)."""
    out = await _qr_out(db, shop, is_fake=shop.is_fake)
    await db.commit()
    return out


@router.put("/{shop_id}/media/{kind}", response_model=ShopMediaOut)
async def upload_shop_media(
    shop_id: str,
    kind: str,
    file: UploadFile = File(...),
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    shop = await db.get(Shop, shop_id)
    if not shop:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Shop not found")
    assert_town_scope(user, shop.town_id)
    row = await upsert_shop_media(db, shop_id=shop.id, kind=kind, upload=file)
    await db.commit()
    return ShopMediaOut(
        shop_id=shop.id,
        kind=row.kind,
        content_type=row.content_type,
        byte_size=row.byte_size,
        url=media_public_path(shop.id, row.kind),
    )


@router.api_route("/{shop_id}/media/{kind}", methods=["GET", "HEAD"])
async def download_shop_media(
    shop_id: str,
    kind: str,
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    """Serve logo/hero bytes (public so <img src> works without auth).

    The QR is not public: its picture *is* the scan code, and anyone holding
    it could collect the visit without going. Only the shop itself and the
    administrator of its municipality get it; to everyone else it does not
    exist.
    """
    if kind == QR_KIND and not await _may_see_qr(db, user, shop_id):
        return media_not_found_response()
    row = await get_shop_media(db, shop_id, kind)
    if not row:
        return media_not_found_response()
    return media_bytes_response(
        row.data,
        row.content_type,
        cache="private, max-age=3600" if kind == QR_KIND else "public, max-age=86400",
        byte_size=row.byte_size,
    )


async def _may_see_qr(db: AsyncSession, user: User | None, shop_id: str) -> bool:
    if user is None:
        return False
    if user.has_role(ROLE_MERCHANT) and user.shop_id == shop_id:
        return True
    if user.has_role(ROLE_ADMIN):
        shop = await db.get(Shop, shop_id)
        return shop is not None and shop.town_id == user.town_id
    return False


@router.get("/{shop_id}", response_model=ShopOut)
async def get_shop(
    shop_id: str,
    lang: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    shop = await db.get(Shop, shop_id)
    if not shop:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Shop not found")
    # A resident gets the public card; the admin and the shop, all of it.
    public = True
    if user.has_role("admin"):
        assert_town_scope(user, shop.town_id)
        public = False
    elif user.has_role("merchant"):
        assert_shop_scope(user, shop.id)
        public = False
    elif shop.status != "active":
        # Waiting for validation, rejected, switched off: it does not exist.
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Shop not found")
    fallback = await _default_lang_for_shop(db, shop)
    return await _shop_out(
        db, shop, lang=lang, fallback_lang=fallback, public=public
    )


@router.patch("/{shop_id}", response_model=ShopOut)
async def update_shop(
    shop_id: str,
    payload: ShopUpdate,
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    shop = await db.get(Shop, shop_id)
    if not shop:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Shop not found")
    assert_town_scope(user, shop.town_id)
    default_lang = await _default_lang_for_shop(db, shop)
    data = payload.model_dump(exclude_unset=True)
    if shop.status == SHOP_REJECTED:
        # Left as it was until it is deleted: the 30 days count from the
        # rejection, and any edit would move that date.
        raise HTTPException(status.HTTP_409_CONFLICT, detail="shop_rejected")
    if shop.status == SHOP_REVIEW and data.get("status") not in (None, SHOP_REVIEW):
        # Switching it on from here would skip the validation, its QR, its
        # owner and the emails.
        raise HTTPException(status.HTTP_409_CONFLICT, detail="shop_in_review")
    if data.get("locality_id"):
        data["locality_id"] = await _shop_locality_id(
            db, town_id=shop.town_id, locality_id=data["locality_id"]
        )
    else:
        data.pop("locality_id", None)
        # A new postal code that belongs to another town of the
        # municipality moves the shop there; any other leaves it where it is.
        moved = await locality_for_postal_code(
            db, shop.town_id, data.get("postal_code")
        )
        if moved is not None:
            data["locality_id"] = moved.id
    if "categories" in data:
        data["categories"] = await resolve_category_slugs(db, data["categories"])
    description = data.pop("description", None)
    description_i18n = data.pop("description_i18n", None)
    i18n_source_lang = data.pop("i18n_source_lang", None)
    for field, value in data.items():
        setattr(shop, field, value)
    if any(v is not None for v in (description, description_i18n, i18n_source_lang)):
        await _apply_shop_description_i18n(
            shop,
            description=description,
            description_i18n=description_i18n,
            i18n_source_lang=i18n_source_lang or shop.i18n_source_lang,
            default_lang=default_lang,
        )
    await db.commit()
    await db.refresh(shop)
    return await _shop_out(db, shop, fallback_lang=default_lang)


async def _request_for_admin(db: AsyncSession, user: User, shop_id: str) -> Shop:
    """A shop of this administrator's municipality and side, or 404/403."""
    shop = await db.get(Shop, shop_id)
    if not shop or shop.is_fake != user.is_fake:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Shop not found")
    assert_town_scope(user, shop.town_id)
    return shop


@router.get("/{shop_id}/review", response_model=ShopReviewOut)
async def get_shop_review(
    shop_id: str,
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """What the machine checked on a request, for whoever has to decide."""
    shop = await _request_for_admin(db, user, shop_id)
    checks = await review_checks(db, shop)
    return ShopReviewOut(status=shop.status, **checks.__dict__)


@router.post("/{shop_id}/approve", response_model=ShopOut)
async def approve_shop_request(
    shop_id: str,
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Approve a request: the shop goes live, gets its QR and its owner, and
    whoever invited it is paid. Only the municipality's administrator."""
    shop = await _request_for_admin(db, user, shop_id)
    try:
        await approve_shop(db, shop)
    except ReviewRefused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=exc.code) from exc
    await db.commit()
    await db.refresh(shop)
    town = await db.get(Town, shop.town_id)
    default_lang = (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG
    await _review_email(APPROVED, shop, town, to=shop.contact_email, lang=default_lang)
    return await _shop_out(db, shop, fallback_lang=default_lang)


@router.post("/{shop_id}/reject", response_model=ShopOut)
async def reject_shop_request(
    shop_id: str,
    payload: ShopRejectIn,
    user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Reject a request, saying why. The reason goes in the email to the
    shop and on its screen; the request is deleted 30 days later."""
    shop = await _request_for_admin(db, user, shop_id)
    try:
        await reject_shop(db, shop, payload.reason)
    except ReviewRefused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=exc.code) from exc
    await db.commit()
    await db.refresh(shop)
    town = await db.get(Town, shop.town_id)
    default_lang = (town.default_lang if town else DEFAULT_LANG) or DEFAULT_LANG
    await _review_email(
        REJECTED,
        shop,
        town,
        to=shop.contact_email,
        lang=default_lang,
        reason=payload.reason.strip(),
    )
    return await _shop_out(db, shop, fallback_lang=default_lang)
