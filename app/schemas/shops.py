from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from app.schemas.opening_hours import OpeningHours


class ShopOut(BaseModel):
    # Town of the municipality the shop is in (null on legacy rows).
    locality_id: str | None = None
    id: str
    town_id: str
    town_name: str | None = None
    name: str
    emoji: str | None
    # Absolute API paths when BLOB media exists; else legacy URL or null.
    logo_url: str | None
    hero_url: str | None
    has_logo: bool = False
    has_hero: bool = False
    categories: list[str]
    contact_email: str
    tax_id: str | None = None
    visit_points: int
    address: str | None
    postal_code: str | None
    phone: str | None
    website: str | None
    description: str | None
    description_i18n: dict | None = None
    i18n_source_lang: str = "ca"
    opening_hours: OpeningHours | None
    status: str
    # Why its request was rejected. Null in the public card.
    review_note: str | None = None
    # The scan code. Null in every read that is not the shop's own or
    # its admin's, except the demonstration town: those shops that score
    # already have a QR, and the app has to open it.
    qr_code: str | None
    scan_url: str | None = None
    # Whether the shop has a QR, for readers that do not get the code.
    has_qr: bool = False
    is_fake: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ShopCreate(BaseModel):
    name: str = Field(max_length=160)
    emoji: str | None = None
    categories: list[str] = Field(default_factory=list)
    contact_email: EmailStr
    tax_id: str | None = Field(default=None, max_length=32)
    visit_points: int | None = Field(default=None, ge=0)
    address: str | None = None
    postal_code: str | None = None
    # Town of the municipality the shop is in. Optional: with one town it
    # is that one; with several it is taken from ``postal_code`` when that
    # code belongs to one of them. Otherwise the answer is 422
    # ``locality_required``.
    locality_id: str | None = None
    phone: str | None = None
    website: str | None = None
    description: str | None = None
    description_i18n: dict | None = None
    i18n_source_lang: str | None = Field(default=None, pattern="^(ca|es|en)$")
    opening_hours: OpeningHours | None = None


class ShopUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    emoji: str | None = None
    categories: list[str] | None = None
    contact_email: EmailStr | None = None
    visit_points: int | None = Field(default=None, ge=0)
    address: str | None = None
    postal_code: str | None = None
    locality_id: str | None = None
    phone: str | None = None
    website: str | None = None
    description: str | None = None
    description_i18n: dict | None = None
    i18n_source_lang: str | None = Field(default=None, pattern="^(ca|es|en)$")
    status: str | None = Field(default=None, pattern="^(active|pending|inactive)$")
    opening_hours: OpeningHours | None = None


class ShopProfileUpdate(BaseModel):
    """Merchant profile / listing card (fitxa). Logo/hero via media upload."""

    name: str | None = Field(default=None, max_length=160)
    categories: list[str] | None = None
    description: str | None = None
    description_i18n: dict | None = None
    i18n_source_lang: str | None = Field(default=None, pattern="^(ca|es|en)$")
    address: str | None = None
    postal_code: str | None = None
    phone: str | None = None
    website: str | None = None
    opening_hours: OpeningHours | None = None


class ShopMediaOut(BaseModel):
    shop_id: str
    kind: str
    content_type: str
    byte_size: int
    url: str


class ShopResidentOut(ShopOut):
    """Shop card for the resident app, with this user's scan state."""

    scanned: bool = False
    last_scanned_at: datetime | None = None
    available_at: str | None = None  # ISO date when QR can award again
    scan_available: bool = True


class QrOut(BaseModel):
    shop_id: str
    qr_code: str
    scan_url: str
    png_url: str
    visit_points: int
    total_scans: int = 0
    points_awarded: int = 0


class ShopRejectIn(BaseModel):
    # Written by the administrator; it goes to the shop as it is.
    reason: str = Field(min_length=3, max_length=500)


class ShopReviewOut(BaseModel):
    """What the machine checked on a shop's request to join."""

    status: str
    tax_id_valid: bool
    postal_code_in_town: bool
    email_verified: bool
    same_tax_id: list[str] = []
    similar_names: list[str] = []
    invited_by: str | None = None
    invite_points: int = 0
