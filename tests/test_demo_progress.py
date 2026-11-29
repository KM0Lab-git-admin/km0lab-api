"""The five demonstration steps, and a real account staying out of them."""

from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import get_settings
from app.demo import DEMO_RESIDENT_EMAIL
from app.models import InvitationConversion, InvitationLink, QrScan, Shop, User
from app.security import create_access_token
from app.services.demo_catalog import DEMO_SCORING_SHOPS, load_demo_shops
from app.services.demo_progress import progress_view
from app.services.invitations import grant_conversion_reward
from app.services.points import apply_points
from app.services.tidy_demo import TidyReport
from app.services.towns import ensure_demo_town
from tests._municipalities import single_town

pytestmark = pytest.mark.asyncio

_ANSWERS = {
    "who": "Tinc un comerç",
    "municipality": "Malgrat de Mar",
    "rating": 4,
    "liked": ["Els premis"],
    "would_use": "Potser",
    "comment": "Curta i clara.",
}


def _headers(user: User) -> dict[str, str]:
    token = create_access_token(user.id, roles=["resident"])
    return {"Authorization": f"Bearer {token}"}


async def _player(db, demo, email="veina@example.com") -> User:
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
    return user


async def test_five_steps_complete_once_and_a_real_account_is_refused(
    db_session, client
):
    demo = await ensure_demo_town(db_session)
    await load_demo_shops(db_session, demo, apply=True, report=TidyReport())
    player = await _player(db_session, demo)
    await apply_points(
        db_session,
        user=player,
        points=50,
        type="welcome",
        town_id=demo.id,
        ref_id=player.id,
        description="Registre",
    )
    shops = list(
        (
            await db_session.execute(
                select(Shop).where(Shop.name.in_(DEMO_SCORING_SHOPS))
            )
        ).scalars().all()
    )
    assert len(shops) == 3
    for shop in shops:
        db_session.add(
            QrScan(
                user_id=player.id,
                shop_id=shop.id,
                points=100,
                scan_date=date.today(),
                is_fake=True,
            )
        )
        await apply_points(
            db_session,
            user=player,
            points=100,
            type="scan",
            town_id=demo.id,
            ref_id=shop.id,
            description=shop.name,
        )
    real_town = await single_town(db_session, "Tordera", "08490")
    real = User(
        email="real@tordera.cat",
        slug="real-tordera",
        postal_code="08490",
        points=0,
        is_fake=False,
        is_resident=True,
    )
    fixed = await _player(db_session, demo, DEMO_RESIDENT_EMAIL)
    db_session.add(real)
    await db_session.commit()

    headers = _headers(player)
    friend = await client.post(
        "/api/v1/demo/share", json={"kind": "friend"}, headers=headers
    )
    shop = await client.post(
        "/api/v1/demo/share", json={"kind": "shop"}, headers=headers
    )
    survey = await client.post(
        "/api/v1/demo/survey",
        json={"answers": _ANSWERS, "contact_ok": True},
        headers=headers,
    )
    assert friend.status_code == 200 and friend.json()["awarded"] is True
    assert shop.status_code == 200 and shop.json()["awarded"] is True
    body = survey.json()
    assert survey.status_code == 200 and body["awarded"] is True
    assert body["completed"] is True
    assert body["scans"] == 3
    assert body["points"] == 50 + 100 * 3 + 50 + 50 + 200
    assert [step["done"] for step in body["steps"]] == [True, True, True, True, True]

    again = await client.post(
        "/api/v1/demo/share", json={"kind": "friend"}, headers=headers
    )
    assert again.status_code == 200
    assert again.json()["awarded"] is False
    assert again.json()["points"] == body["points"]

    edited = {**_ANSWERS, "comment": "Una mica més."}
    resent = await client.post(
        "/api/v1/demo/survey",
        json={"answers": edited, "contact_ok": False},
        headers=headers,
    )
    assert resent.status_code == 200 and resent.json()["awarded"] is False
    assert resent.json()["points"] == body["points"]

    weird = await client.post(
        "/api/v1/demo/survey",
        json={"answers": {**_ANSWERS, "extra": "no"}, "contact_ok": False},
        headers=headers,
    )
    assert weird.status_code == 422

    for path, method, payload in (
        ("/api/v1/demo/progress", "get", None),
        ("/api/v1/demo/share", "post", {"kind": "friend"}),
        ("/api/v1/demo/survey", "post", {"answers": _ANSWERS}),
        ("/api/v1/demo/progress", "patch", {"demo_town_id": demo.id}),
    ):
        kwargs = {"headers": _headers(real)}
        if payload is not None:
            kwargs["json"] = payload
        response = await getattr(client, method)(path, **kwargs)
        assert response.status_code == 403 and response.json()["detail"] == "not_demo"
        kwargs["headers"] = _headers(fixed)
        fixed_response = await getattr(client, method)(path, **kwargs)
        assert fixed_response.status_code == 403

    chosen = await client.patch(
        "/api/v1/demo/progress",
        json={"demo_town_id": real_town.id},
        headers=headers,
    )
    assert chosen.status_code == 200
    assert chosen.json()["demo_town_id"] == real_town.id
    missing = await client.patch(
        "/api/v1/demo/progress",
        json={"demo_town_id": "no-such-town"},
        headers=headers,
    )
    assert missing.status_code == 404


async def test_a_real_invite_still_pays_the_inviter(db_session):
    town = await single_town(db_session, "Pineda", "08397")
    inviter = User(
        email="invita@pineda.cat",
        slug="invita-pineda",
        postal_code="08397",
        points=0,
        is_fake=False,
        is_resident=True,
    )
    friend = User(
        email="amic@pineda.cat",
        slug="amic-pineda",
        postal_code="08397",
        points=0,
        is_fake=False,
        is_resident=True,
    )
    db_session.add_all([inviter, friend])
    await db_session.flush()
    link = InvitationLink(
        public_code="PINEDA1",
        inviter_user_id=inviter.id,
        kind="person",
        town_id=town.id,
        status="active",
    )
    db_session.add(link)
    await db_session.flush()
    conversion = InvitationConversion(
        link_id=link.id,
        kind="person",
        invitee_user_id=friend.id,
        town_id=town.id,
        status="pending_reward",
        reward_points=get_settings().invite_person_points,
    )
    db_session.add(conversion)
    await db_session.flush()
    await grant_conversion_reward(db_session, conversion)
    await db_session.commit()
    assert inviter.points == get_settings().invite_person_points
    assert get_settings().invite_person_points == 100
    view = await progress_view(db_session, inviter)
    assert view["completed"] is False


async def test_survey_keeps_a_phone_only_when_contact_is_allowed():
    from app.services.demo_progress import parse_survey

    clean = parse_survey({**_ANSWERS, "phone": " 600000000 "}, contact_ok=True)
    assert clean["phone"] == "600000000"
    neighbour = {**_ANSWERS, "who": "Un veí o veïna", "phone": "600000000"}
    with pytest.raises(HTTPException):
        parse_survey(neighbour, contact_ok=True)
