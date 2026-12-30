"""The ten demonstration businesses, loaded by the tidy script.

Recognised by exact name inside Demo KM0. A second pass updates texts
and the offers and does not create another row. Real shops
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
from app.services.promotion_media import delete_promotion_media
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
_OFFERS = _MEDIA / "ofertas-demo.csv"
_LOGOS = _MEDIA / "demo-shops"

_OFFER_TYPES = frozenset({"discount", "two_for_one", "gift", "special_price"})
_OFFER_COLUMNS = (
    "comercio",
    "tipo",
    "etiqueta_ca",
    "etiqueta_es",
    "etiqueta_en",
    "titulo_ca",
    "titulo_es",
    "titulo_en",
    "texto_ca",
    "texto_es",
    "texto_en",
)


class OfferCsvError(ValueError):
    """The offers file cannot be loaded. The message names the row."""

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


def read_offers(shop_names: set[str]) -> list[dict[str, str]] | None:
    """Offers of the ten shops, or None when the file is missing or empty.

    Validates the whole file before the caller writes anything. ``None``
    means the loader must leave every promotion untouched.
    """
    if not _OFFERS.is_file():
        return None
    with _OFFERS.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    if not rows:
        return None
    seen: set[tuple[str, str]] = set()
    cleaned: list[dict[str, str]] = []
    for index, raw in enumerate(rows, start=2):
        row = {key: (raw.get(key) or "").strip() for key in _OFFER_COLUMNS}
        if any(not row[key] for key in _OFFER_COLUMNS):
            raise OfferCsvError(f"fila {index}: hay una celda vacía")
        if row["comercio"] not in shop_names:
            raise OfferCsvError(
                f"fila {index}: el comercio no es uno de los 10 ({row['comercio']})"
            )
        if row["tipo"] not in _OFFER_TYPES:
            raise OfferCsvError(f"fila {index}: tipo desconocido ({row['tipo']})")
        for lang in ("ca", "es", "en"):
            if len(row[f"etiqueta_{lang}"]) > 80:
                raise OfferCsvError(f"fila {index}: la etiqueta no cabe")
            if len(row[f"titulo_{lang}"]) > 200:
                raise OfferCsvError(f"fila {index}: el título no cabe")
        key = (row["comercio"], row["titulo_ca"])
        if key in seen:
            raise OfferCsvError(
                f"fila {index}: se repite el título en {row['comercio']}"
            )
        seen.add(key)
        cleaned.append(row)
    return cleaned


async def load_demo_shops(db: AsyncSession, demo: Town, *, apply: bool, report) -> None:
    rows = read_catalog()
    if not rows:
        report.notes.append(f"No está el CSV de los 10 negocios ({_CSV.name}).")
        return
    names = [row["nombre"].strip() for row in rows]
    offers = read_offers(set(names))
    if offers is None:
        report.notes.append(
            f"No está el CSV de ofertas ({_OFFERS.name}) o está vacío: no se tocan las ofertas."
        )
    by_shop: dict[str, list[dict[str, str]]] = {name: [] for name in names}
    if offers is not None:
        for offer in offers:
            by_shop[offer["comercio"]].append(offer)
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
        name = row["nombre"].strip()
        shop_offers = None if offers is None else by_shop[name]
        await _upsert_shop(
            db, demo, row, existing.get(name), apply, report, shop_offers
        )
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
    offers: list[dict[str, str]] | None,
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
            if offers is not None:
                report.changes.append(
                    f"crear {len(offers)} oferta(s) de {name}"
                )
                for offer in offers:
                    report.changes.append(
                        f"crear oferta de {name}: {offer['titulo_ca']}"
                    )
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
    if offers is not None:
        await _upsert_promo(db, shop, offers, apply, report)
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


def _offer_wanted(offer: dict[str, str]) -> dict:
    label = offer["etiqueta_ca"]
    title = offer["titulo_ca"]
    detail = offer["texto_ca"]
    return {
        "type": offer["tipo"],
        "label": label,
        "title": title,
        "detail": detail,
        "label_i18n": {
            "ca": label,
            "es": offer["etiqueta_es"],
            "en": offer["etiqueta_en"],
        },
        "title_i18n": {
            "ca": title,
            "es": offer["titulo_es"],
            "en": offer["titulo_en"],
        },
        "detail_i18n": {
            "ca": detail,
            "es": offer["texto_es"],
            "en": offer["texto_en"],
        },
        "i18n_source_lang": "ca",
        "is_fake": True,
        "active": True,
    }


def _offer_matches(promo: Promotion, wanted: dict) -> bool:
    return all(getattr(promo, key) == value for key, value in wanted.items())


async def _upsert_promo(
    db: AsyncSession,
    shop: Shop,
    offers: list[dict[str, str]],
    apply: bool,
    report,
) -> None:
    promos = list(
        (
            await db.execute(
                select(Promotion)
                .where(Promotion.shop_id == shop.id)
                .order_by(Promotion.id)
            )
        ).scalars().all()
    )
    by_title: dict[str, list[Promotion]] = {}
    for promo in promos:
        by_title.setdefault(promo.title, []).append(promo)

    dirty = False
    for offer in offers:
        title = offer["titulo_ca"]
        wanted = _offer_wanted(offer)
        matches = by_title.get(title, [])
        primary = matches[0] if matches else None
        for extra in matches[1:]:
            if extra.active:
                report.changes.append(f"apagar oferta de {shop.name}: {extra.title}")
                dirty = True
                if apply:
                    extra.active = False
        if primary is None:
            report.changes.append(f"crear oferta de {shop.name}: {title}")
            dirty = True
            if apply:
                db.add(Promotion(shop_id=shop.id, **wanted))
            continue
        if not _offer_matches(primary, wanted):
            report.changes.append(f"actualizar oferta de {shop.name}: {title}")
            dirty = True
            if apply:
                text_changed = (
                    primary.type != wanted["type"]
                    or primary.title != wanted["title"]
                    or primary.detail != wanted["detail"]
                )
                for key, value in wanted.items():
                    setattr(primary, key, value)
                if text_changed:
                    await delete_promotion_media(db, promotion_id=primary.id)

    wanted_titles = {offer["titulo_ca"] for offer in offers}
    for promo in promos:
        if promo.title in wanted_titles or not promo.active:
            continue
        report.changes.append(f"apagar oferta de {shop.name}: {promo.title}")
        dirty = True
        if apply:
            promo.active = False

    if not dirty:
        report.unchanged.append(f"ofertas de {shop.name}")
    elif apply:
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
