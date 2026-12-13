"""The demonstration t-shirt is a prize of its own, posted, not copied."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.catalog.rewards import sync_catalog_rewards
from app.demo import DEMO_RESIDENT_EMAIL
from app.models import DemoProgress, Redemption, Reward, User
from app.security import create_access_token
from app.services.demo_prize import (
    PRIZE_NAME,
    PRIZE_POINTS,
    PRIZE_STOCK,
    prize_id,
    purge_shipping_data,
    seed_demo_prize,
)
from app.services.pilot_points import set_pilot_points
from app.services.points import apply_points
from app.services.towns import ensure_demo_town
from tests._municipalities import catalog, malgrat, single_town

pytestmark = pytest.mark.asyncio

_SHIP = {
    "ship_name": "Anna Demo",
    "ship_address": "Carrer del Mar 1, 08380 Malgrat de Mar",
    "ship_size": "M",
    "ship_phone": "600000000",
}


def _headers(user: User) -> dict[str, str]:
    token = create_access_token(user.id, roles=["resident"])
    return {"Authorization": f"Bearer {token}"}


async def _player(db, *, email="veina-samarreta@example.com", points=650) -> User:
    await ensure_demo_town(db)
    user = User(
        email=email,
        slug=email.split("@")[0].replace("+", "-"),
        postal_code="00000",
        points=0,
        is_fake=True,
        is_resident=True,
    )
    db.add(user)
    await db.flush()
    if points:
        demo = await ensure_demo_town(db)
        await apply_points(
            db,
            user=user,
            points=points,
            type="welcome",
            town_id=demo.id,
            ref_id=user.id,
            description="Saldo de prova",
        )
    return user


async def _complete(db, user: User) -> None:
    db.add(DemoProgress(user_id=user.id, completed_at=datetime.utcnow()))
    await db.flush()


async def test_demo_player_sees_the_shirt_first_and_cannot_redeem_the_rest(
    client, db_session
):
    await catalog(db_session)
    await seed_demo_prize(db_session, apply=True)
    player = await _player(db_session)
    real_town = await single_town(db_session, "Tordera", "08490")
    real = User(
        email="real-tordera-shirt@test.cat",
        slug="real-tordera-shirt",
        postal_code="08490",
        points=2000,
        is_fake=False,
        is_resident=True,
    )
    db_session.add(real)
    await db_session.commit()

    listed = await client.get("/api/v1/rewards", headers=_headers(player))
    assert listed.status_code == 200, listed.text
    rows = listed.json()
    names = [row["name"] for row in rows]
    assert names[0] == PRIZE_NAME
    shirt = rows[0]
    assert shirt["demo_only"] is True
    assert shirt["redeemable"] is True
    assert shirt["points_required"] == PRIZE_POINTS
    assert all(row["redeemable"] is False for row in rows[1:])
    assert all(row["demo_only"] is False for row in rows[1:])

    public = await client.get(
        "/api/v1/rewards/public", params={"postal_code": "00000", "demo": "true"}
    )
    assert public.status_code == 200
    assert PRIZE_NAME not in [row["name"] for row in public.json()]

    voucher = next(row for row in rows if row["type"] == "balance")
    refused = await client.post(
        "/api/v1/redemptions",
        headers=_headers(player),
        json={"reward_id": voucher["id"]},
    )
    assert refused.status_code == 403
    assert refused.json()["detail"] == "demo_only_prize"

    real_list = await client.get("/api/v1/rewards", headers=_headers(real))
    assert real_list.status_code == 200
    assert PRIZE_NAME not in [row["name"] for row in real_list.json()]
    public_real = await client.get(
        "/api/v1/rewards/public", params={"postal_code": "08490"}
    )
    assert PRIZE_NAME not in [row["name"] for row in public_real.json()]
    _ = real_town


async def test_the_shirt_needs_the_five_steps_and_an_address(client, db_session):
    await catalog(db_session)
    await seed_demo_prize(db_session, apply=True)
    player = await _player(db_session)
    await db_session.commit()
    rid = prize_id()

    early = await client.post(
        "/api/v1/redemptions",
        headers=_headers(player),
        json={"reward_id": rid, **_SHIP},
    )
    assert early.status_code == 403
    assert early.json()["detail"] == "demo_incomplete"

    await _complete(db_session, player)
    await db_session.commit()
    missing = await client.post(
        "/api/v1/redemptions",
        headers=_headers(player),
        json={"reward_id": rid, "shop_id": "ignored"},
    )
    assert missing.status_code == 422
    assert missing.json()["detail"] == "shipping_required"

    created = await client.post(
        "/api/v1/redemptions",
        headers=_headers(player),
        json={"reward_id": rid, "shop_id": "ignored", **_SHIP},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["shop_id"] is None
    assert body["ship_name"] == "Anna Demo"
    assert body["ship_size"] == "M"
    assert body["status"] == "requested"


async def test_the_eleventh_shirt_is_sold_out(client, db_session):
    await catalog(db_session)
    await seed_demo_prize(db_session, apply=True)
    reward = await db_session.get(Reward, prize_id())
    reward.stock = 1
    first = await _player(db_session, email="primera@example.com")
    second = await _player(db_session, email="onzena@example.com")
    await _complete(db_session, first)
    await _complete(db_session, second)
    await db_session.commit()

    ok = await client.post(
        "/api/v1/redemptions",
        headers=_headers(first),
        json={"reward_id": prize_id(), **_SHIP},
    )
    assert ok.status_code == 201, ok.text
    gone = await client.post(
        "/api/v1/redemptions",
        headers=_headers(second),
        json={"reward_id": prize_id(), **_SHIP},
    )
    assert gone.status_code in {400, 404}
    assert gone.json()["detail"] in {"Out of stock", "Reward not available"}


async def test_seed_and_pilot_points_leave_the_demo_prize_alone(db_session):
    demo = await catalog(db_session)
    town = await malgrat(db_session)
    await seed_demo_prize(db_session, apply=True)
    again = await seed_demo_prize(db_session, apply=True)
    assert again.created is False
    await db_session.commit()

    report = await sync_catalog_rewards(db_session, town_id=town.id)
    await db_session.commit()
    copies = (
        (
            await db_session.execute(
                select(Reward).where(Reward.town_id == town.id, Reward.demo_only.is_(True))
            )
        )
        .scalars()
        .all()
    )
    assert copies == []
    catalog_ids = {
        r.catalog_id
        for r in (
            await db_session.execute(select(Reward).where(Reward.town_id == town.id))
        )
        .scalars()
        .all()
    }
    assert prize_id() not in catalog_ids

    reward = await db_session.get(Reward, prize_id())
    await set_pilot_points(db_session, demo, apply=True)
    await db_session.commit()
    assert reward.points_required == PRIZE_POINTS
    assert reward.stock == PRIZE_STOCK


async def test_shipping_data_is_cleared_ninety_days_after_delivery(db_session):
    await catalog(db_session)
    await seed_demo_prize(db_session, apply=True)
    player = await _player(db_session)
    await _complete(db_session, player)
    row = Redemption(
        town_id=(await ensure_demo_town(db_session)).id,
        user_id=player.id,
        reward_id=prize_id(),
        flow="delivery",
        points_spent=PRIZE_POINTS,
        status="delivered",
        delivered_at=datetime.utcnow() - timedelta(days=91),
        ship_name="Anna",
        ship_address="Carrer 1",
        ship_size="M",
        ship_phone="600",
        is_fake=True,
    )
    db_session.add(row)
    await db_session.commit()

    dry = await purge_shipping_data(db_session, apply=False)
    assert dry.cleared == 1
    await db_session.refresh(row)
    assert row.ship_name == "Anna"

    done = await purge_shipping_data(db_session, apply=True)
    assert done.cleared == 1
    await db_session.commit()
    await db_session.refresh(row)
    assert row.ship_name is None
    assert row.ship_address is None


async def test_a_fixed_demo_account_does_not_see_the_shirt(client, db_session):
    await catalog(db_session)
    await seed_demo_prize(db_session, apply=True)
    fixed = await _player(db_session, email=DEMO_RESIDENT_EMAIL, points=0)
    await db_session.commit()
    listed = await client.get("/api/v1/rewards", headers=_headers(fixed))
    assert listed.status_code == 200
    assert PRIZE_NAME not in [row["name"] for row in listed.json()]
