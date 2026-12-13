"""The demonstration report counts people, not names."""

from datetime import datetime, timedelta

import pytest

from app.demo import DEMO_RESIDENT_EMAIL
from app.models import DemoProgress, QrScan, Shop, User
from app.services.demo_catalog import DEMO_SCORING_SHOPS
from app.services.demo_progress import WHO
from app.services.demo_report import MISSING_TOWN, build_demo_report, week_monday
from app.services.towns import ensure_demo_town
from tests._municipalities import malgrat, single_town

pytestmark = pytest.mark.asyncio

_MONDAY = datetime(2026, 12, 7, 10, 0, 0)
_NEXT = _MONDAY + timedelta(days=7)


async def _player(db, *, email: str, when: datetime, postal="00000", fake=True) -> User:
    user = User(
        email=email,
        slug=email.split("@")[0].replace("+", "-").replace(".", "-"),
        postal_code=postal,
        points=0,
        is_fake=fake,
        is_resident=True,
        created_at=when,
    )
    db.add(user)
    await db.flush()
    return user


async def _shops(db, town_id: str) -> list[Shop]:
    shops = []
    for name in DEMO_SCORING_SHOPS:
        shop = Shop(
            town_id=town_id,
            name=name,
            contact_email=f"{name.split()[0].lower()}@test.cat",
            status="active",
            is_fake=True,
        )
        db.add(shop)
        shops.append(shop)
    await db.flush()
    return shops


def _scan(user_id: str, shop_id: str) -> QrScan:
    return QrScan(
        user_id=user_id,
        shop_id=shop_id,
        points=100,
        scan_date=_MONDAY.date(),
        is_fake=True,
    )


async def test_the_report_groups_by_week_and_chosen_town(db_session):
    demo = await ensure_demo_town(db_session)
    town = await malgrat(db_session)
    shops = await _shops(db_session, demo.id)

    anna = await _player(db_session, email="anna-informe@test.cat", when=_MONDAY)
    db_session.add(
        DemoProgress(
            user_id=anna.id,
            demo_town_id=town.id,
            shared_friend_at=_MONDAY,
            shared_shop_at=_MONDAY,
            survey_at=_MONDAY,
            survey_answers={
                "who": "Tinc un comerç",
                "municipality": "no debe salir",
                "comment": "tampoco",
            },
            completed_at=_MONDAY,
        )
    )
    for shop in shops:
        db_session.add(_scan(anna.id, shop.id))

    pol = await _player(db_session, email="pol-informe@test.cat", when=_MONDAY)
    db_session.add(DemoProgress(user_id=pol.id, demo_town_id=town.id))
    db_session.add(_scan(pol.id, shops[0].id))
    db_session.add(_scan(pol.id, shops[1].id))

    nou = await _player(db_session, email="nou-informe@test.cat", when=_NEXT)
    db_session.add(
        DemoProgress(
            user_id=nou.id,
            survey_at=_NEXT,
            survey_answers={"who": "Un veí o veïna"},
        )
    )

    await _player(
        db_session, email=DEMO_RESIDENT_EMAIL, when=_MONDAY, postal="00000"
    )
    await _player(
        db_session, email="qa+informe@km0lab.com", when=_MONDAY, postal="00000"
    )
    await _player(
        db_session,
        email="real-informe@test.cat",
        when=_MONDAY,
        postal="08380",
        fake=False,
    )
    other = await single_town(db_session, "Tordera", "08490")
    _ = other
    await db_session.commit()

    report = await build_demo_report(db_session)
    text = "\n".join(report.lines())
    assert "@" not in text
    assert "no debe salir" not in text
    assert "anna-informe" not in text
    assert DEMO_RESIDENT_EMAIL not in text

    first = next(row for row in report.rows if row.week == week_monday(_MONDAY))
    assert first.town == "Malgrat de Mar"
    assert first.created == 2
    assert first.scans == 1
    assert first.friend == 1
    assert first.shop == 1
    assert first.survey == 1
    assert first.completed == 1
    assert first.who["Tinc un comerç"] == 1
    assert first.who["Un veí o veïna"] == 0
    assert sum(first.who.values()) == 1
    assert set(first.who) == set(WHO)

    second = next(
        row for row in report.rows if row.week == week_monday(_MONDAY) + timedelta(days=7)
    )
    assert second.town == MISSING_TOWN
    assert second.created == 1
    assert second.survey == 1
    assert second.who["Un veí o veïna"] == 1
    assert second.scans == 0

    assert report.total.created == 3
    assert report.total.scans == 1
    assert report.total.completed == 1
    assert report.total.who["Tinc un comerç"] == 1
    assert report.total.who["Un veí o veïna"] == 1
    assert report.lines()[-1].startswith("  total:")
    assert len(report.rows) == 2


async def test_an_empty_database_prints_a_zero_total(db_session):
    report = await build_demo_report(db_session)
    assert report.rows == []
    assert report.total.created == 0
    assert report.lines() == [
        "  total: created 0 · 3 scans 0 · friend 0 · shop 0 · survey 0 · "
        "completed 0 · Un veí o veïna 0 · Tinc un comerç 0 · "
        "Treballo a un ajuntament 0 · Soc d'una associació de comerciants 0 · "
        "Una altra cosa 0"
    ]
