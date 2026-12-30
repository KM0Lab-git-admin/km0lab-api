"""SQLAlchemy models — KM0 LAB domain (English naming).

users / otp_codes (MVP) + towns, shops, promotions, point_actions,
rewards, points_transactions, qr_scans, redemptions.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import LONGBLOB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


# ── Identity ──────────────────────────────────────────────────────────


class Town(Base):
    __tablename__ = "towns"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    entity_name: Mapped[str] = mapped_column(String(160), default="")
    entity_type: Mapped[str] = mapped_column(
        String(20), default="city_council"
    )  # city_council | private
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    manager_name: Mapped[str] = mapped_column(String(120), default="")
    logo_url: Mapped[str | None] = mapped_column(String(512), default=None)
    # BO config · Configuració
    points_per_euro: Mapped[int] = mapped_column(Integer, default=200)
    default_visit_points: Mapped[int] = mapped_column(Integer, default=10)
    default_lang: Mapped[str] = mapped_column(String(5), default="ca")  # ca|es|en
    expiry_months: Mapped[int | None] = mapped_column(Integer, default=None)
    # Accounts the municipality admits (a pilot is for a limited group).
    # None = no limit. See app/services/capacity.py.
    max_residents: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    postal_codes: Mapped[list[TownPostalCode]] = relationship(
        "TownPostalCode", back_populates="town", cascade="all, delete-orphan"
    )
    media: Mapped[list["TownMedia"]] = relationship(
        "TownMedia",
        back_populates="town",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    localities: Mapped[list["Locality"]] = relationship(
        "Locality", back_populates="town", cascade="all, delete-orphan"
    )


class Locality(Base):
    """A town (població) inside a municipality.

    ``towns`` is the managed scope — the client: one admin, one set of point
    rules, actions and rewards, shared by all its localities. A locality is
    what a resident calls "my town": it has the name they see, its postal
    codes and its illustration. Shops belong to one.

    A municipality that is a single town has exactly one locality with its
    own name. Two localities never share a postal code.
    """

    __tablename__ = "localities"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    town: Mapped["Town"] = relationship("Town", back_populates="localities")
    postal_codes: Mapped[list["TownPostalCode"]] = relationship(
        "TownPostalCode", back_populates="locality"
    )


class LocalityMedia(Base):
    """Binary assets of a locality (its illustration, kind ``art``)."""

    __tablename__ = "locality_media"
    __table_args__ = (
        UniqueConstraint("locality_id", "kind", name="uq_locality_media_kind"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    locality_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("localities.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))  # art
    content_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(LONGBLOB(), "mysql"),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class TownMedia(Base):
    """Binary brand assets for a town (logo)."""

    __tablename__ = "town_media"
    __table_args__ = (
        UniqueConstraint("town_id", "kind", name="uq_town_media_kind"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))  # logo
    content_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(LONGBLOB(), "mysql"),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    town: Mapped["Town"] = relationship("Town", back_populates="media")


class TownPostalCode(Base):
    """Postal codes belonging to a town (N per town; each CP is unique)."""

    __tablename__ = "town_postal_codes"

    postal_code: Mapped[str] = mapped_column(String(10), primary_key=True)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id", ondelete="CASCADE"), index=True
    )
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    # The town (locality) this postal code belongs to. Null only for rows
    # created before localities existed and not yet repaired.
    locality_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("localities.id", ondelete="SET NULL"),
        default=None,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )

    town: Mapped[Town] = relationship("Town", back_populates="postal_codes")
    locality: Mapped["Locality | None"] = relationship(
        "Locality", back_populates="postal_codes", lazy="selectin"
    )


class User(Base):
    """Identity keyed by email. Town membership via postal_code → town_postal_codes.

    Multi-role: resident±merchant or resident±admin (never admin+merchant).
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    first_name: Mapped[str | None] = mapped_column(String(80), default=None)
    last_name: Mapped[str | None] = mapped_column(String(120), default=None)
    lang: Mapped[str] = mapped_column(String(5), default="ca")  # ca | es | en
    # FK to town_postal_codes — source of town membership / name.
    postal_code: Mapped[str | None] = mapped_column(
        String(10),
        ForeignKey("town_postal_codes.postal_code"),
        default=None,
        index=True,
    )
    # Cached balance; source of truth is points_transactions.
    points: Mapped[int] = mapped_column(Integer, default=0)
    # Multi-role flags (admin XOR merchant enforced in app.roles).
    is_resident: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    is_merchant: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    shop_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("shops.id"), default=None, index=True
    )
    phone: Mapped[str | None] = mapped_column(String(40), default=None)
    birth_date: Mapped[date | None] = mapped_column(Date, default=None)
    contact_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    # When the person accepted the pilot terms, and which version (proof of
    # consent). None on accounts older than the terms.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    terms_version: Mapped[str | None] = mapped_column(String(16), default=None)
    # Adding one closes every session of the account, on every device
    # (app/services/sessions.py).
    session_epoch: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    postal_ref: Mapped[TownPostalCode | None] = relationship(
        "TownPostalCode", lazy="selectin"
    )

    @property
    def name(self) -> str | None:
        """Display name: first_name + last_name."""
        parts = [p for p in (self.first_name, self.last_name) if p]
        return " ".join(parts) or None

    @property
    def town_id(self) -> str | None:
        return self.postal_ref.town_id if self.postal_ref else None

    @property
    def town_name(self) -> str | None:
        """What the resident calls "my town": the locality, not the scope."""
        if self.postal_ref is None:
            return None
        locality = self.postal_ref.locality
        if locality is not None:
            return locality.name
        town = self.postal_ref.town
        return town.name if town is not None else None

    @property
    def municipality_name(self) -> str | None:
        """The managed scope (what an administrator administers)."""
        if self.postal_ref is None:
            return None
        town = self.postal_ref.town
        return town.name if town is not None else None

    @property
    def roles(self) -> list[str]:
        from app.roles import roles_from_flags

        return roles_from_flags(
            is_resident=self.is_resident,
            is_merchant=self.is_merchant,
            is_admin=self.is_admin,
        )

    def has_role(self, role: str) -> bool:
        return role in self.roles

    def set_roles(self, roles: list[str]) -> None:
        from app.roles import flags_from_roles

        flags = flags_from_roles(roles)
        self.is_resident = flags["is_resident"]
        self.is_merchant = flags["is_merchant"]
        self.is_admin = flags["is_admin"]


class OtpCode(Base):
    """One-time email OTP. Stores hash only, never plaintext."""

    __tablename__ = "otp_codes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    consumed: Mapped[int] = mapped_column(Integer, default=0)  # 0 | 1
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Last-click invitation code bound when the OTP was requested.
    invite_code: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class UserIdentity(Base):
    """One way a person gets into their account (``app/services/identities.py``).

    ``provider`` is ``email_code`` (the code sent by email), ``google``,
    ``facebook`` or ``apple``; ``subject`` is who the person is there (the
    email in lower case, or the provider's stable id). The identity the
    account was born with has ``is_first``.
    """

    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint(
            "provider", "subject", name="uq_user_identity_provider_subject"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(255))
    # The email that door handed over, if any (Apple's may be a hidden one).
    email: Mapped[str | None] = mapped_column(String(255), default=None)
    is_first: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)


# ── Shops & promotions ────────────────────────────────────────────────


class ShopCategory(Base):
    """Catalog of shop categories. Labels live in label_i18n (ca/es/en).

    `emoji` is the representative icon for the category (managed in API/BO).
    Legacy front/BO i18n keys (shopCategories.{slug}) remain as fallback
    when label_i18n is null.
    """

    __tablename__ = "shop_categories"

    slug: Mapped[str] = mapped_column(String(40), primary_key=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    emoji: Mapped[str | None] = mapped_column(String(16), default=None)
    label_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    i18n_source_lang: Mapped[str] = mapped_column(String(5), default="ca")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class Shop(Base):
    __tablename__ = "shops"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(160))
    emoji: Mapped[str | None] = mapped_column(String(16), default=None)
    # Legacy URL fields; prefer shop_media BLOBs. Kept for migration compat.
    logo_url: Mapped[str | None] = mapped_column(String(512), default=None)
    hero_url: Mapped[str | None] = mapped_column(String(512), default=None)
    # List of shop_categories.slug (not translated labels).
    categories: Mapped[list] = mapped_column(JSON, default=list)
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    tax_id: Mapped[str | None] = mapped_column(String(32), default=None)
    visit_points: Mapped[int] = mapped_column(Integer, default=10)
    address: Mapped[str | None] = mapped_column(String(255), default=None)
    postal_code: Mapped[str | None] = mapped_column(String(10), default=None)
    phone: Mapped[str | None] = mapped_column(String(40), default=None)
    website: Mapped[str | None] = mapped_column(String(255), default=None)
    description: Mapped[str | None] = mapped_column(Text, default=None)
    description_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    i18n_source_lang: Mapped[str] = mapped_column(String(5), default="ca")
    # Weekly schedule JSON — see app.schemas.opening_hours.OpeningHours
    # {"monday": {"closed": false, "opens": "07:00", "closes": "20:00"}, ...}
    opening_hours: Mapped[dict | None] = mapped_column(JSON, default=None)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", index=True
    )  # active | pending | inactive | review | rejected
    # Why its request to join was rejected, as the administrator wrote it.
    review_note: Mapped[str | None] = mapped_column(String(500), default=None)
    qr_code: Mapped[str | None] = mapped_column(
        String(64), unique=True, default=None, index=True
    )
    # A shop is in one town of the municipality (the catalog is shared).
    locality_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("localities.id", ondelete="SET NULL"),
        default=None,
        index=True,
    )
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    locality: Mapped["Locality | None"] = relationship(
        "Locality", lazy="selectin"
    )
    media: Mapped[list["ShopMedia"]] = relationship(
        "ShopMedia", back_populates="shop", cascade="all, delete-orphan"
    )


class ShopMedia(Base):
    """Binary logo/hero assets for a shop (stored in MySQL LONGBLOB)."""

    __tablename__ = "shop_media"
    __table_args__ = (
        UniqueConstraint("shop_id", "kind", name="uq_shop_media_kind"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    shop_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("shops.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # logo | hero
    content_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(LONGBLOB(), "mysql"),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    shop: Mapped["Shop"] = relationship("Shop", back_populates="media")


class Promotion(Base):
    __tablename__ = "promotions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    shop_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("shops.id"), index=True
    )
    type: Mapped[str] = mapped_column(
        String(30)
    )  # discount | two_for_one | gift | special_price
    label: Mapped[str] = mapped_column(String(80), default="")
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[str | None] = mapped_column(String(80), default=None)
    min_purchase: Mapped[str | None] = mapped_column(String(80), default=None)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    conditions: Mapped[str | None] = mapped_column(Text, default=None)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    label_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    title_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    detail_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    conditions_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    i18n_source_lang: Mapped[str] = mapped_column(String(5), default="ca")
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class PromotionMedia(Base):
    """Binary image for one promotion (MySQL LONGBLOB)."""

    __tablename__ = "promotion_media"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    promotion_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("promotions.id", ondelete="CASCADE"),
        unique=True,
        index=True,
    )
    content_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(LONGBLOB(), "mysql"),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


# ── Point actions & rewards ───────────────────────────────────────────


class PointAction(Base):
    __tablename__ = "point_actions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    type: Mapped[str] = mapped_column(
        String(30)
    )  # signup | birthday | qr_scan | first_scan | web_visit | web_signup | event | custom | invite_person | invite_business
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    points: Mapped[int] = mapped_column(Integer, default=0)
    per_user_limit: Mapped[int | None] = mapped_column(Integer, default=None)
    # Friends rewarded for someone who was invited (ring 1) or invited by
    # someone who was invited (ring 2+). Null means "use per_user_limit",
    # so a panel save that only knows the first number leaves these alone.
    per_user_limit_ring1: Mapped[int | None] = mapped_column(Integer, default=None)
    per_user_limit_ring2: Mapped[int | None] = mapped_column(Integer, default=None)
    total_limit: Mapped[int | None] = mapped_column(Integer, default=None)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    conditions: Mapped[str | None] = mapped_column(Text, default=None)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Featured on the residents app home ("Cómo ganar puntos hoy").
    visible_home: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # Trilingual labels for custom actions; fixed types use the catalog.
    name_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    description_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    conditions_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    i18n_source_lang: Mapped[str] = mapped_column(String(5), default="ca")
    url: Mapped[str | None] = mapped_column(String(512), default=None)
    event_id: Mapped[str | None] = mapped_column(String(64), default=None)
    # Days until the same user can earn points again from the same shop QR.
    cooldown_days: Mapped[int | None] = mapped_column(Integer, default=None)
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class Reward(Base):
    __tablename__ = "rewards"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    image_url: Mapped[str | None] = mapped_column(String(512), default=None)
    type: Mapped[str] = mapped_column(
        String(30)
    )  # RewardType: discount | balance | product | service | merchandise | experience
    points_required: Mapped[int] = mapped_column(Integer)
    value: Mapped[str | None] = mapped_column(String(80), default=None)
    stock: Mapped[int | None] = mapped_column(Integer, default=None)  # None = unlimited
    valid_from: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    conditions: Mapped[str | None] = mapped_column(Text, default=None)
    name_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    description_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    conditions_i18n: Mapped[dict | None] = mapped_column(JSON, default=None)
    i18n_source_lang: Mapped[str] = mapped_column(String(5), default="ca")
    status: Mapped[str] = mapped_column(
        String(20), default="active", index=True
    )  # active | inactive | sold_out
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # The catalog reward this row is a copy of (its id in the Demo KM0
    # partition). Null on the catalog itself and on rewards that predate
    # the link. No foreign key: retiring a catalog reward must not take
    # the municipalities' copies (and their redemptions) with it.
    catalog_id: Mapped[str | None] = mapped_column(
        String(32), default=None, index=True
    )
    # Only the demonstration sees and redeems this reward.
    demo_only: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    shops: Mapped[list[RewardShop]] = relationship(
        "RewardShop", cascade="all, delete-orphan", lazy="selectin"
    )
    media: Mapped[RewardMedia | None] = relationship(
        "RewardMedia",
        back_populates="reward",
        cascade="all, delete-orphan",
        uselist=False,
        lazy="selectin",
    )


class RewardMedia(Base):
    """Binary catalog image for a reward (MySQL LONGBLOB)."""

    __tablename__ = "reward_media"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    reward_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("rewards.id", ondelete="CASCADE"),
        unique=True,
        index=True,
    )
    content_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(LONGBLOB(), "mysql"),
        nullable=False,
    )
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    reward: Mapped["Reward"] = relationship("Reward", back_populates="media")


class RewardShop(Base):
    """Join table. Empty set for a reward means available at all shops."""

    __tablename__ = "reward_shops"
    __table_args__ = (
        UniqueConstraint("reward_id", "shop_id", name="uq_reward_shop"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    reward_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("rewards.id", ondelete="CASCADE"), index=True
    )
    shop_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("shops.id", ondelete="CASCADE"), index=True
    )


# ── Ledger, QR, redemptions ───────────────────────────────────────────


class PointsTransaction(Base):
    __tablename__ = "points_transactions"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "type", "ref_id", name="uq_points_tx_user_type_ref"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id"), index=True
    )
    town_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("towns.id"), default=None, index=True
    )
    type: Mapped[str] = mapped_column(String(30))
    # welcome | birthday | action | scan | redemption | refund | adjustment
    # invite_person | invite_business | demo_share_friend | demo_share_shop
    # demo_survey
    points: Mapped[int] = mapped_column(Integer)  # +/-
    ref_id: Mapped[str | None] = mapped_column(String(32), default=None, index=True)
    description: Mapped[str | None] = mapped_column(String(255), default=None)
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )


class DemoProgress(Base):
    """One row per demonstration account: what they have done of the five steps."""

    __tablename__ = "demo_progress"

    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    demo_town_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("towns.id", ondelete="SET NULL"), default=None
    )
    shared_friend_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    shared_shop_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    survey_answers: Mapped[dict | None] = mapped_column(JSON, default=None)
    survey_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    contact_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class QrScan(Base):
    """Successful QR visit. Cooldown per user+shop is enforced in scans.py."""

    __tablename__ = "qr_scans"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id"), index=True
    )
    shop_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("shops.id"), index=True
    )
    points: Mapped[int] = mapped_column(Integer)
    scan_date: Mapped[date] = mapped_column(Date, index=True)
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class Redemption(Base):
    __tablename__ = "redemptions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id"), index=True
    )
    reward_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("rewards.id"), index=True
    )
    flow: Mapped[str] = mapped_column(String(20))  # voucher_qr | delivery
    points_spent: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), index=True)
    # voucher_qr: 5-digit code shown to the merchant (null for delivery flow)
    code: Mapped[str | None] = mapped_column(String(5), default=None, unique=True)
    # voucher_qr fields
    amount: Mapped[str | None] = mapped_column(String(80), default=None)
    shop_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("shops.id"), default=None
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    # Account that validated the voucher: the merchant, or an admin acting
    # as the shop. Null until it is used.
    validated_by_user_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    # The voucher belonged to the account that validated it, or to the
    # account that owns the shop. Still valid; settlement reads this later.
    self_validated: Mapped[bool] = mapped_column(Boolean, default=False)
    # Set at redemption from Town.expiry_months. Null = this voucher does
    # not expire (the town has no term, or the voucher predates the column).
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    amount_applied: Mapped[str | None] = mapped_column(String(80), default=None)
    # Settlement to the shop (used vouchers only); null = pending payment.
    payment_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("shop_payments.id"), default=None, index=True
    )
    # delivery fields
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    ship_name: Mapped[str | None] = mapped_column(String(120), default=None)
    ship_address: Mapped[str | None] = mapped_column(String(255), default=None)
    ship_size: Mapped[str | None] = mapped_column(String(20), default=None)
    ship_phone: Mapped[str | None] = mapped_column(String(40), default=None)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    events: Mapped[list[RedemptionEvent]] = relationship(
        "RedemptionEvent", cascade="all, delete-orphan", lazy="selectin"
    )


class ShopPayment(Base):
    """Manual settlement from town hall to a shop for used vouchers."""

    __tablename__ = "shop_payments"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    shop_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("shops.id"), index=True
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    note: Mapped[str | None] = mapped_column(String(255), default=None)
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class VoucherAttempt(Base):
    """One try at validating a voucher by its code, hit or miss.

    Misses are what the hourly cap counts. They live in the database so a
    restart does not hand the guesses back, and so they can be reviewed.
    """

    __tablename__ = "voucher_attempts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    shop_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("shops.id", ondelete="CASCADE"), index=True
    )
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )


class RedemptionEvent(Base):
    __tablename__ = "redemption_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    redemption_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("redemptions.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(30))
    note: Mapped[str | None] = mapped_column(String(255), default=None)
    is_fake: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


# ── Invitations ───────────────────────────────────────────────────────


class InvitationLink(Base):
    """Reusable public code per inviter + kind (person | business)."""

    __tablename__ = "invitation_links"
    __table_args__ = (
        UniqueConstraint(
            "inviter_user_id", "kind", name="uq_invitation_link_user_kind"
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    public_code: Mapped[str] = mapped_column(
        String(16), unique=True, index=True
    )
    inviter_user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), index=True)  # person | business
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), default="active", index=True
    )  # active | revoked
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class InvitationEvent(Base):
    """Observable milestones. Not delivery proof and never a conversion."""

    __tablename__ = "invitation_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    link_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("invitation_links.id", ondelete="SET NULL"),
        default=None,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(40), index=True)
    channel: Mapped[str | None] = mapped_column(String(32), default=None)
    actor_user_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("users.id"), default=None, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )


class InvitationConversion(Base):
    """Completed attributed signup (citizen or business) + reward snapshot."""

    __tablename__ = "invitation_conversions"
    __table_args__ = (
        UniqueConstraint(
            "kind", "invitee_user_id", name="uq_invite_conv_kind_user"
        ),
        UniqueConstraint("shop_id", name="uq_invite_conv_shop"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    link_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("invitation_links.id"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), index=True)
    invitee_user_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("users.id"), default=None, index=True
    )
    shop_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("shops.id"), default=None, index=True
    )
    town_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("towns.id"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending_reward", index=True
    )  # pending_reward | granted | failed
    reward_points: Mapped[int] = mapped_column(Integer, default=0)
    points_tx_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("points_transactions.id"),
        default=None,
        index=True,
    )
    display_name: Mapped[str | None] = mapped_column(String(160), default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    granted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )
