"""The ten demonstration businesses, loaded by the tidy script.

Recognised by exact name inside Demo KM0. A second pass updates texts
and the promotion and does not create another row. Real shops
(``is_fake=False``) are never read.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.shop_categories import DEFAULT_SHOP_CATEGORY_EMOJIS
from app.models import Promotion, Shop, ShopMedia, Town
from app.schemas.opening_hours import OpeningHours
from app.services.shop_qr import build_scan_url, ensure_shop_qr

# The three that award points when scanned. The other seven are visible
# and have no QR, so they cannot be scanned.
DEMO_SCORING_SHOPS: tuple[str, ...] = (
    "Forn Can Riera",
    "Fruiteria Sol",
    "Cafè de la Plaça",
)

_MEDIA = Path(__file__).resolve().parents[2] / "scripts" / "seed_media"
_CSV = _MEDIA / "comercios-demo.csv"
_LOGOS = _MEDIA / "demo-shops"

_DAY_CODE = {
    "dl": "monday",
    "dt": "tuesday",
    "dc": "wednesday",
    "dj": "thursday",
    "dv": "friday",
    "ds": "saturday",
    "dg": "sunday",
}
_DAY_ORDER = ("dl", "dt", "dc", "dj", "dv", "ds", "dg")


def shop_slug(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")


def parse_opening_hours(text: str) -> dict | None:
    """Catalan weekday ranges (``Dl-Ds 7:00-14:00 i 17:00-20:00``) or None."""
    slots: dict[str, list[tuple[str, str]]] = {day: [] for day in _DAY_CODE.values()}
    for part in text.split(";"):
        part = part.strip()
        if not part:
            continue
        matched = re.match(r"^([A-Za-z]{2})(?:-([A-Za-z]{2}))?\s+(.+)$", part)
        if matched is None:
            return None
        start = matched.group(1).lower()
        end = (matched.group(2) or matched.group(1)).lower()
        if start not in _DAY_CODE or end not in _DAY_CODE:
            return None
        first, last = _DAY_ORDER.index(start), _DAY_ORDER.index(end)
        if last < first:
            return None
        ranges: list[tuple[str, str]] = []
        for piece in re.split(r"\s+i\s+", matched.group(3).strip()):
            times = re.match(r"^(\d{1,2}:\d{2})-(\d{1,2}:\d{2})$", piece.strip())
            if times is None:
                return None
            ranges.append((_hhmm(times.group(1)), _hhmm(times.group(2))))
        for code in _DAY_ORDER[first : last + 1]:
            slots[_DAY_CODE[code]].extend(ranges)
    payload: dict[str, dict] = {}
    for day, ranges in slots.items():
        if not ranges:
            payload[day] = {"closed": True}
        elif len(ranges) > 2:
            return None
        else:
            payload[day] = {
                "closed": False,
                "opens": ranges[0][0],
                "closes": ranges[0][1],
                "opens_2": ranges[1][0] if len(ranges) == 2 else None,
                "closes_2": ranges[1][1] if len(ranges) == 2 else None,
            }
    try:
        OpeningHours.model_validate(payload)
    except ValueError:
        return None
    return payload


def _hhmm(value: str) -> str:
    hour, minute = value.split(":")
    return f"{int(hour):02d}:{minute}"


def read_catalog() -> list[dict[str, str]]:
    if not _CSV.is_file():
        return []
    with _CSV.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


async def load_demo_shops(db: AsyncSession, demo: Town, *, apply: bool, report) -> None:
    rows = read_catalog()
    if not rows:
        report.notes.append(f"No está el CSV de los 10 negocios ({_CSV.name}).")
        return
    names = [row["nombre"].strip() for row in rows]
    existing = {
        shop.name: shop
        for shop in (
            await db.execute(
                select(Shop).where(Shop.town_id == demo.id, Shop.is_fake.is_(True))
            )
        ).scalars().all()
        if shop.name in names
    }
    for row in rows:
        await _upsert_shop(db, demo, row, existing.get(row["nombre"].strip()), apply, report)
    await _hide_the_rest(db, demo.id, set(names), apply, report)
    await _print_table(db, demo.id, names, report)
    report.notes.append("Logotipos: se cargan los ficheros que hay en demo-shops.")


async def _upsert_shop(
    db: AsyncSession,
    demo: Town,
    row: dict[str, str],
    shop: Shop | None,
    apply: bool,
    report,
) -> None:
    name = row["nombre"].strip()
    hours = parse_opening_hours(row["horario"].strip())
    description_ca = row["descripcion_ca"].strip()
    description_es = row["descripcion_es"].strip()
    if hours is None:
        note = f" Horari: {row['horario'].strip()}"
        description_ca += note
        description_es += note
        report.notes.append(f"horario no convertible, va en la descripción: {name}")
    scoring = name in DEMO_SCORING_SHOPS
    wanted = {
        "categories": [row["categoria"].strip()],
        "emoji": DEFAULT_SHOP_CATEGORY_EMOJIS.get(row["categoria"].strip()),
        "address": row["direccion"].strip(),
        "phone": row["telefono"].strip(),
        "description": description_ca,
        "description_i18n": {"ca": description_ca, "es": description_es},
        "opening_hours": hours,
        "status": "active",
        "visit_points": 100,
        "postal_code": "00000",
    }
    if shop is None:
        report.changes.append(f"crear negocio de demo: {name}")
        if not apply:
            return
        shop = Shop(
            town_id=demo.id,
            name=name,
            is_fake=True,
            i18n_source_lang="ca",
            contact_email="",
            **wanted,
        )
        db.add(shop)
        await db.flush()
    else:
        dirty = any(getattr(shop, key) != value for key, value in wanted.items())
        if dirty or shop.i18n_source_lang != "ca":
            report.changes.append(f"actualizar negocio de demo: {name}")
            if apply:
                _apply_fields(shop, wanted)
        else:
            report.unchanged.append(f"negocio de demo: {name}")
        if not apply:
            return
    await _upsert_promo(db, shop, row, apply, report)
    await _sync_qr(db, shop, scoring, apply, report)
    await _sync_logo(db, shop, apply, report)


def _apply_fields(shop: Shop, wanted: dict) -> bool:
    dirty = False
    for key, value in wanted.items():
        if getattr(shop, key) != value:
            setattr(shop, key, value)
            dirty = True
    if shop.i18n_source_lang != "ca":
        shop.i18n_source_lang = "ca"
        dirty = True
    return dirty


async def _upsert_promo(
    db: AsyncSession, shop: Shop, row: dict[str, str], apply: bool, report
) -> None:
    title_ca = row["promo_titulo_ca"].strip()
    title_es = row["promo_titulo_es"].strip()
    text_ca = row["promo_texto_ca"].strip()
    text_es = row["promo_texto_es"].strip()
    promos = list(
        (
            await db.execute(select(Promotion).where(Promotion.shop_id == shop.id))
        ).scalars().all()
    )
    primary = promos[0] if promos else None
    same = (
        primary is not None
        and primary.active
        and primary.title == title_ca
        and primary.detail == text_ca
        and primary.title_i18n == {"ca": title_ca, "es": title_es}
        and primary.detail_i18n == {"ca": text_ca, "es": text_es}
        and all(not extra.active for extra in promos[1:])
    )
    if same:
        report.unchanged.append(f"promoción de {shop.name}")
        return
    report.changes.append(f"promoción de {shop.name}")
    if not apply:
        return
    if primary is None:
        primary = Promotion(
            shop_id=shop.id,
            type="special_price",
            title=title_ca,
            detail=text_ca,
            label=title_ca,
            active=True,
            is_fake=True,
            i18n_source_lang="ca",
            title_i18n={"ca": title_ca, "es": title_es},
            detail_i18n={"ca": text_ca, "es": text_es},
            label_i18n={"ca": title_ca, "es": title_es},
        )
        db.add(primary)
    else:
        primary.type = "special_price"
        primary.title = title_ca
        primary.detail = text_ca
        primary.label = title_ca
        primary.active = True
        primary.is_fake = True
        primary.i18n_source_lang = "ca"
        primary.title_i18n = {"ca": title_ca, "es": title_es}
        primary.detail_i18n = {"ca": text_ca, "es": text_es}
        primary.label_i18n = {"ca": title_ca, "es": title_es}
    for extra in promos[1:]:
        extra.active = False
    await db.flush()


async def _sync_qr(
    db: AsyncSession, shop: Shop, scoring: bool, apply: bool, report
) -> None:
    if scoring:
        if shop.qr_code:
            report.unchanged.append(f"QR de {shop.name}")
            return
        report.changes.append(f"QR de {shop.name}")
        if apply:
            await ensure_shop_qr(db, shop)
        return
    if shop.qr_code is None:
        report.unchanged.append(f"sin QR: {shop.name}")
        return
    report.changes.append(f"quitar QR de {shop.name}")
    if not apply:
        return
    await db.execute(
        delete(ShopMedia).where(ShopMedia.shop_id == shop.id, ShopMedia.kind == "qr")
    )
    shop.qr_code = None
    await db.flush()


async def _sync_logo(db: AsyncSession, shop: Shop, apply: bool, report) -> None:
    path = _LOGOS / f"{shop_slug(shop.name)}.webp"
    if not path.is_file():
        report.notes.append(f"Logotipos: sin fichero para {shop.name}")
        return
    data = path.read_bytes()
    row = (
        await db.execute(
            select(ShopMedia).where(
                ShopMedia.shop_id == shop.id, ShopMedia.kind == "logo"
            )
        )
    ).scalar_one_or_none()
    if row is not None and row.data == data:
        report.unchanged.append(f"logotipo de {shop.name}")
        return
    report.changes.append(f"Logotipos: {shop.name}")
    if not apply:
        return
    if row is None:
        db.add(
            ShopMedia(
                shop_id=shop.id,
                kind="logo",
                content_type="image/webp",
                data=data,
                byte_size=len(data),
            )
        )
    else:
        row.content_type = "image/webp"
        row.data = data
        row.byte_size = len(data)
    await db.flush()


async def _hide_the_rest(
    db: AsyncSession, town_id: str, names: set[str], apply: bool, report
) -> None:
    shops = list(
        (
            await db.execute(
                select(Shop).where(Shop.town_id == town_id, Shop.is_fake.is_(True))
            )
        ).scalars().all()
    )
    for shop in shops:
        if shop.name in names:
            continue
        if shop.status == "inactive":
            report.unchanged.append(f"fuera de los 10, ya oculto: {shop.name}")
            continue
        report.changes.append(f"ocultar comercio que no es de los 10: {shop.name}")
        if apply:
            shop.status = "inactive"


async def _print_table(
    db: AsyncSession, town_id: str, names: list[str], report
) -> None:
    shops = {
        shop.name: shop
        for shop in (
            await db.execute(
                select(Shop).where(
                    Shop.town_id == town_id,
                    Shop.is_fake.is_(True),
                    Shop.name.in_(names),
                )
            )
        ).scalars().all()
    }
    report.notes.append("tabla: nombre | categoría | puntúa | dirección de escaneo")
    for name in names:
        shop = shops.get(name)
        category = (shop.categories or ["?"])[0] if shop is not None else "?"
        scores = name in DEMO_SCORING_SHOPS
        url = ""
        if scores and shop is not None and shop.qr_code:
            url = build_scan_url(shop.qr_code)
        elif scores:
            url = "(al aplicar)"
        report.notes.append(f"tabla: {name} | {category} | {scores} | {url}")
