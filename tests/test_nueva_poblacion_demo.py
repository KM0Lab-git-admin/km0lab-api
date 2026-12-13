"""A demonstration municipality is registered once, without shops."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models import Shop, Town, TownPostalCode
from scripts.nueva_poblacion_demo import (
    SHOP_WARNING,
    setup_demo_population,
)
from scripts.add_town import register_town

pytestmark = pytest.mark.asyncio

_TODAY = date(2026, 12, 13)


async def test_rehearsal_does_not_write_and_a_second_pass_does_not_duplicate(
    db_session, tmp_path
):
    registry = tmp_path / "poblaciones-de-demo.md"
    dry = await setup_demo_population(
        db_session,
        "Calella",
        ["08370"],
        apply=False,
        registry_path=registry,
        today=_TODAY,
    )
    await db_session.commit()
    assert not (
        await db_session.execute(select(Town).where(Town.name == "Calella"))
    ).scalar_one_or_none()
    assert not registry.is_file()
    assert any("Nothing written" in line for line in dry)
    assert any(SHOP_WARNING in line for line in dry)

    first = await setup_demo_population(
        db_session,
        "Calella",
        ["08370"],
        apply=True,
        registry_path=registry,
        today=_TODAY,
    )
    await db_session.commit()
    town = (
        await db_session.execute(select(Town).where(Town.name == "Calella"))
    ).scalar_one()
    assert town.slug == "calella"
    assert (
        await db_session.scalar(
            select(func.count()).select_from(TownPostalCode).where(
                TownPostalCode.postal_code == "08370"
            )
        )
    ) == 1
    shops = await db_session.scalar(
        select(func.count()).select_from(Shop).where(Shop.town_id == town.id)
    )
    assert shops == 0
    assert any("no illustration" in line for line in first)
    assert any(SHOP_WARNING in line for line in first)
    assert "| Calella | 08370 | 2026-12-13 | 2027-01-27 |" in registry.read_text(
        encoding="utf-8"
    )

    again = await setup_demo_population(
        db_session,
        "Calella",
        ["08370"],
        apply=True,
        registry_path=registry,
        today=_TODAY,
    )
    await db_session.commit()
    towns = (
        await db_session.execute(select(Town).where(Town.name == "Calella"))
    ).scalars().all()
    assert len(towns) == 1
    assert any("already exists" in line for line in again)
    assert registry.read_text(encoding="utf-8").count("| Calella |") == 1


async def test_register_town_is_the_add_town_function(db_session):
    town, lines = await register_town(
        db_session,
        "Pineda de Mar",
        ["08397"],
        "Ajuntament de Pineda de Mar",
        apply=True,
        commit=False,
    )
    await db_session.commit()
    assert town is not None
    assert town.slug == "pineda-de-mar"
    assert any("written" in line for line in lines)
