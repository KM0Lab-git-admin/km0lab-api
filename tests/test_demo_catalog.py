"""The ten demonstration businesses, and the public scan address."""

import pytest
from sqlalchemy import func, select

from app.api.shops import _shop_out
from app.demo import DEMO_TOWN_SLUG
from app.models import Promotion, Shop, Town
from app.services.demo_catalog import (
    DEMO_SCORING_SHOPS,
    OfferCsvError,
    _OFFERS,
    load_demo_shops,
    parse_opening_hours,
    read_catalog,
    read_offers,
)
from app.services.shop_qr import build_scan_url
from app.services.tidy_demo import TidyReport, tidy_demo
from app.services.towns import ensure_demo_town
from tests._municipalities import single_town

def test_opening_hours_cover_a_split_day_and_a_closed_one():
    hours = parse_opening_hours("Dl-Ds 8:00-14:00; Dv 17:00-20:00")
    assert hours is not None
    assert hours["monday"]["opens"] == "08:00"
    assert hours["monday"]["opens_2"] is None
    assert hours["friday"]["opens_2"] == "17:00"
    assert hours["sunday"]["closed"] is True
    assert parse_opening_hours("no es un horario") is None


@pytest.mark.asyncio
async def test_preview_writes_nothing_and_apply_is_quiet_the_second_time(db_session):
    demo = await ensure_demo_town(db_session)
    real = await single_town(db_session, "Tordera", "08490")
    real_shop = Shop(
        town_id=real.id,
        name="Forn Can Riera",
        status="active",
        is_fake=False,
        contact_email="real@tordera.cat",
    )
    old = Shop(
        town_id=demo.id,
        name="[DEMO] Fleca del Port",
        status="active",
        is_fake=True,
        contact_email="",
        qr_code="VIEJO-DEMO",
    )
    db_session.add_all([real_shop, old])
    await db_session.commit()
    real_id, old_id = real_shop.id, old.id

    preview = TidyReport()
    await load_demo_shops(db_session, demo, apply=False, report=preview)
    await db_session.rollback()
    assert any("crear negocio" in line for line in preview.changes)
    assert await db_session.scalar(select(func.count()).select_from(Shop)) == 2

    demo = await ensure_demo_town(db_session)
    done = TidyReport()
    await load_demo_shops(db_session, demo, apply=True, report=done)
    await db_session.commit()
    active = list(
        (
            await db_session.execute(
                select(Shop).where(Shop.town_id == demo.id, Shop.status == "active")
            )
        ).scalars().all()
    )
    assert {shop.name for shop in active} == {row["nombre"] for row in read_catalog()}
    assert all(shop.is_fake for shop in active)
    scoring = [shop for shop in active if shop.name in DEMO_SCORING_SHOPS]
    quiet = [shop for shop in active if shop.name not in DEMO_SCORING_SHOPS]
    assert len(scoring) == 3
    assert all(shop.qr_code for shop in scoring)
    assert all(shop.qr_code is None for shop in quiet)
    offers = read_offers({shop.name for shop in active})
    assert offers is not None
    by_shop = {shop.name: shop for shop in active}
    for shop in active:
        wanted = [offer for offer in offers if offer["comercio"] == shop.name]
        stored = list(
            (
                await db_session.execute(
                    select(Promotion).where(
                        Promotion.shop_id == shop.id, Promotion.active.is_(True)
                    )
                )
            ).scalars().all()
        )
        assert len(stored) == len(wanted)
        for offer in wanted:
            promo = next(row for row in stored if row.title == offer["titulo_ca"])
            assert promo.type == offer["tipo"]
            assert promo.label_i18n == {
                "ca": offer["etiqueta_ca"],
                "es": offer["etiqueta_es"],
                "en": offer["etiqueta_en"],
            }
            assert promo.title_i18n["es"] == offer["titulo_es"]
            assert promo.detail_i18n["en"] == offer["texto_en"]
    assert by_shop
    assert (
        await db_session.scalar(select(Shop.status).where(Shop.id == old_id))
        == "inactive"
    )
    assert (
        await db_session.scalar(select(Shop.qr_code).where(Shop.id == old_id))
        == "VIEJO-DEMO"
    )
    untouched = await db_session.get(Shop, real_id)
    assert untouched.status == "active" and untouched.is_fake is False
    assert any(line.startswith("tabla:") for line in done.notes)

    again = TidyReport()
    await load_demo_shops(db_session, demo, apply=True, report=again)
    assert again.changes == []


@pytest.mark.asyncio
async def test_public_card_reveals_only_the_demo_qr(db_session):
    demo = await ensure_demo_town(db_session)
    report = TidyReport()
    await load_demo_shops(db_session, demo, apply=True, report=report)
    await db_session.commit()
    scoring = (
        await db_session.execute(
            select(Shop).where(Shop.town_id == demo.id, Shop.name == DEMO_SCORING_SHOPS[0])
        )
    ).scalar_one()
    quiet = (
        await db_session.execute(
            select(Shop).where(Shop.town_id == demo.id, Shop.name == "Carnisseria Vidal")
        )
    ).scalar_one()
    other = Town(
        name="Blanes",
        slug="blanes-qr",
        entity_name="Ajuntament",
        entity_type="municipality",
        contact_email="a@blanes.cat",
        manager_name="A",
        default_visit_points=10,
    )
    db_session.add(other)
    await db_session.flush()
    real = Shop(
        town_id=other.id,
        name="Forn de veritat",
        status="active",
        is_fake=False,
        contact_email="forn@blanes.cat",
        qr_code="REAL-QR",
    )
    db_session.add(real)
    await db_session.commit()

    shown = await _shop_out(db_session, scoring, public=True)
    hidden = await _shop_out(db_session, quiet, public=True)
    private = await _shop_out(db_session, real, public=True)
    assert shown.qr_code == scoring.qr_code
    assert shown.scan_url == build_scan_url(scoring.qr_code)
    assert hidden.qr_code is None and hidden.scan_url is None
    assert private.qr_code is None and private.scan_url is None
    assert (await db_session.get(Town, demo.id)).slug == DEMO_TOWN_SLUG


@pytest.mark.asyncio
async def test_tidy_still_leaves_a_real_shop_alone(db_session):
    await ensure_demo_town(db_session)
    real = await single_town(db_session, "Pineda", "08397")
    shop = Shop(
        town_id=real.id,
        name="Forn Can Riera",
        status="active",
        is_fake=False,
        contact_email="forn@pineda.cat",
    )
    db_session.add(shop)
    await db_session.commit()
    shop_id = shop.id
    await tidy_demo(db_session, apply=True)
    await db_session.commit()
    kept = await db_session.get(Shop, shop_id)
    assert kept is not None and kept.status == "active" and kept.qr_code is None


def _offer_file(path, rows: list[str]) -> None:
    header = (
        "comercio,tipo,etiqueta_ca,etiqueta_es,etiqueta_en,"
        "titulo_ca,titulo_es,titulo_en,texto_ca,texto_es,texto_en\n"
    )
    path.write_text(header + "".join(rows), encoding="utf-8")


@pytest.mark.asyncio
async def test_an_old_offer_is_switched_off_and_a_known_title_keeps_its_id(
    db_session,
):
    demo = await ensure_demo_town(db_session)
    await load_demo_shops(db_session, demo, apply=True, report=TidyReport())
    await db_session.commit()
    offers = read_offers({row["nombre"] for row in read_catalog()})
    assert offers
    sample = offers[0]
    shop = (
        await db_session.execute(
            select(Shop).where(Shop.town_id == demo.id, Shop.name == sample["comercio"])
        )
    ).scalar_one()
    known = (
        await db_session.execute(
            select(Promotion).where(
                Promotion.shop_id == shop.id, Promotion.title == sample["titulo_ca"]
            )
        )
    ).scalar_one()
    known_id = known.id
    other_type = "gift" if sample["tipo"] != "gift" else "discount"
    known.type = other_type
    old = Promotion(
        shop_id=shop.id,
        type="special_price",
        title="Oferta que ya no está",
        label="vieja",
        active=True,
        is_fake=True,
    )
    db_session.add(old)
    await db_session.commit()
    old_id = old.id

    preview = TidyReport()
    await load_demo_shops(db_session, demo, apply=False, report=preview)
    await db_session.rollback()
    demo = await ensure_demo_town(db_session)
    assert any(line.startswith("actualizar oferta de ") for line in preview.changes)
    assert any(line.startswith("apagar oferta de ") for line in preview.changes)
    assert (
        await db_session.scalar(select(Promotion.type).where(Promotion.id == known_id))
        == other_type
    )
    assert (
        await db_session.scalar(select(Promotion.active).where(Promotion.id == old_id))
        is True
    )

    done = TidyReport()
    await load_demo_shops(db_session, demo, apply=True, report=done)
    await db_session.commit()
    kept = await db_session.get(Promotion, known_id)
    retired = await db_session.get(Promotion, old_id)
    assert kept is not None and kept.id == known_id and kept.type == sample["tipo"]
    assert retired is not None and retired.active is False
    again = TidyReport()
    await load_demo_shops(db_session, demo, apply=True, report=again)
    assert again.changes == []


@pytest.mark.asyncio
async def test_a_bad_offers_file_writes_nothing_and_a_missing_one_leaves_them(
    db_session, monkeypatch, tmp_path
):
    demo = await ensure_demo_town(db_session)
    name = read_catalog()[0]["nombre"]
    shop = Shop(
        town_id=demo.id,
        name=name,
        status="active",
        is_fake=True,
        contact_email="",
    )
    db_session.add(shop)
    await db_session.flush()
    old = Promotion(
        shop_id=shop.id,
        type="special_price",
        title="Oferta que ya no está",
        label="vieja",
        active=True,
        is_fake=True,
    )
    db_session.add(old)
    await db_session.commit()
    old_id = old.id
    shop_count = await db_session.scalar(select(func.count()).select_from(Shop))

    name = read_catalog()[0]["nombre"]
    bad = tmp_path / "mal.csv"
    _offer_file(bad, [f"{name},regalo,a,a,a,t,t,t,x,x,x\n"])
    monkeypatch.setattr("app.services.demo_catalog._OFFERS", bad)
    with pytest.raises(OfferCsvError, match="fila 2"):
        await load_demo_shops(db_session, demo, apply=True, report=TidyReport())
    await db_session.rollback()
    demo = await ensure_demo_town(db_session)
    assert await db_session.scalar(select(func.count()).select_from(Shop)) == shop_count
    assert (
        await db_session.scalar(select(Promotion.active).where(Promotion.id == old_id))
        is True
    )

    unknown_shop = tmp_path / "ajeno.csv"
    _offer_file(
        unknown_shop,
        ["Comercio Ajeno,gift,a,a,a,Titulo,Titulo,Title,texto,texto,text\n"],
    )
    monkeypatch.setattr("app.services.demo_catalog._OFFERS", unknown_shop)
    with pytest.raises(OfferCsvError, match="fila 2"):
        await load_demo_shops(db_session, demo, apply=True, report=TidyReport())
    await db_session.rollback()
    demo = await ensure_demo_town(db_session)
    assert await db_session.scalar(select(func.count()).select_from(Shop)) == shop_count

    monkeypatch.setattr("app.services.demo_catalog._OFFERS", tmp_path / "no-esta.csv")
    report = TidyReport()
    await load_demo_shops(db_session, demo, apply=True, report=report)
    await db_session.commit()
    assert any("no se tocan las ofertas" in line for line in report.notes)
    assert (
        await db_session.scalar(select(Promotion.active).where(Promotion.id == old_id))
        is True
    )
    assert _OFFERS.name == "ofertas-demo.csv"
