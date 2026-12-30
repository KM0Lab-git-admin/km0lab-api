"""Offer images are generated after the response, never on the request."""

from __future__ import annotations

import io

import pytest
from PIL import Image
from sqlalchemy import event, select

from app.config import get_settings
from app.models import Promotion, PromotionMedia, Shop, User
from app.roles import flags_from_roles
from app.security import create_access_token
from app.services.image_gen import IMAGE_STYLE, generate_jpeg, offer_prompt, to_jpeg
from app.services.promotion_images import generate_promotion_image, prompt_for
from app.services.promotion_media import upsert_promotion_media
from tests._municipalities import API, malgrat, single_town

pytestmark = pytest.mark.asyncio

SHOP_NAME = "Forn Secret Del Prompt"


def _jpeg(width: int = 32, height: int = 24, color=(180, 90, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _png_large() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (2400, 1800), (20, 80, 140)).save(buf, format="PNG")
    return buf.getvalue()


async def _merchant(
    db, town, postal: str, *, fake: bool = False, tag: str = "img"
) -> tuple[Shop, dict]:
    shop = Shop(
        town_id=town.id,
        name=SHOP_NAME,
        contact_email=f"forn-{tag}@test.cat",
        status="active",
        categories=["bakery"],
        postal_code=postal,
        is_fake=fake,
    )
    db.add(shop)
    await db.flush()
    user = User(
        email=f"merchant-{tag}@test.cat",
        slug=f"merchant-{tag}",
        postal_code=postal,
        points=0,
        shop_id=shop.id,
        is_fake=fake,
        **flags_from_roles(["merchant", "resident"]),
    )
    db.add(user)
    await db.commit()
    token = create_access_token(
        user.id,
        roles=["merchant", "resident"],
        town_id=town.id,
        shop_id=shop.id,
    )
    return shop, {"Authorization": f"Bearer {token}"}


def _enable_gen(monkeypatch, fake):
    settings = get_settings()
    monkeypatch.setattr(settings, "image_gen_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", "test-key-not-real")
    monkeypatch.setattr(
        "app.services.promotion_images.generate_jpeg", fake
    )
    monkeypatch.setattr("app.services.missing_images.generate_jpeg", fake)
    monkeypatch.setattr("app.services.image_gen.generate_jpeg", fake)


async def test_create_offer_succeeds_when_generator_fails(
    client, db_session, monkeypatch
):
    town = await malgrat(db_session)
    _shop, headers = await _merchant(db_session, town, "08380")

    async def boom(prompt, **_kwargs):
        raise RuntimeError("generator down")

    _enable_gen(monkeypatch, boom)
    r = await client.post(
        f"{API}/promotions",
        headers=headers,
        json={"type": "gift", "title": "Pa de regal", "detail": "Una peça"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["has_image"] is False
    assert body["image_url"] is None


async def test_create_offer_succeeds_without_key(client, db_session):
    town = await malgrat(db_session)
    _shop, headers = await _merchant(db_session, town, "08380")
    r = await client.post(
        f"{API}/promotions",
        headers=headers,
        json={"type": "discount", "title": "Pa del dia", "detail": "Fornejat"},
    )
    assert r.status_code == 201, r.text
    listed = await client.get(f"{API}/promotions", headers=headers)
    assert listed.status_code == 200
    assert listed.json()[0]["has_image"] is False


async def test_simulated_generator_stores_jpeg(client, db_session, monkeypatch):
    town = await malgrat(db_session)
    _shop, headers = await _merchant(db_session, town, "08380")
    jpeg = _jpeg()

    async def fake(prompt, **_kwargs):
        return jpeg, 0.01

    _enable_gen(monkeypatch, fake)
    r = await client.post(
        f"{API}/promotions",
        headers=headers,
        json={"type": "gift", "title": "Coca de regal", "detail": "Dissabte"},
    )
    assert r.status_code == 201, r.text
    promo_id = r.json()["id"]
    listed = await client.get(f"{API}/promotions", headers=headers)
    row = listed.json()[0]
    assert row["has_image"] is True
    assert row["image_url"].startswith(f"/api/v1/promotions/{promo_id}/media")
    media = await client.get(f"{API}/promotions/{promo_id}/media")
    assert media.status_code == 200
    assert media.headers["content-type"].startswith("image/jpeg")
    assert media.content[:3] == b"\xff\xd8\xff"
    head = await client.head(f"{API}/promotions/{promo_id}/media")
    assert head.status_code == 200


async def test_save_without_text_change_does_not_generate(
    client, db_session, monkeypatch
):
    town = await malgrat(db_session)
    shop, headers = await _merchant(db_session, town, "08380")
    calls: list[str] = []
    jpeg = _jpeg()

    async def fake(prompt, **_kwargs):
        calls.append(prompt)
        return jpeg, 0.01

    _enable_gen(monkeypatch, fake)
    created = await client.post(
        f"{API}/promotions",
        headers=headers,
        json={
            "type": "gift",
            "title": "Pa de regal",
            "detail": "Una peça",
            "label": "Regal",
            "value": "1",
        },
    )
    promo_id = created.json()["id"]
    assert len(calls) == 1
    same = await client.patch(
        f"{API}/promotions/{promo_id}",
        headers=headers,
        json={
            "type": "gift",
            "title": "Pa de regal",
            "detail": "Una peça",
            "label": "Regal",
            "value": "1",
            "active": True,
        },
    )
    assert same.status_code == 200, same.text
    off = await client.patch(
        f"{API}/promotions/{promo_id}",
        headers=headers,
        json={"active": False},
    )
    assert off.status_code == 200
    on = await client.patch(
        f"{API}/promotions/{promo_id}",
        headers=headers,
        json={"active": True},
    )
    assert on.status_code == 200
    assert len(calls) == 1
    media = await client.get(f"{API}/promotions/{promo_id}/media")
    assert media.status_code == 200


async def test_changing_title_drops_old_image_and_generates_again(
    client, db_session, monkeypatch
):
    town = await malgrat(db_session)
    _shop, headers = await _merchant(db_session, town, "08380")
    calls: list[str] = []

    async def fake(prompt, **_kwargs):
        calls.append(prompt)
        return _jpeg(color=(10 * len(calls), 40, 80)), 0.01

    _enable_gen(monkeypatch, fake)
    created = await client.post(
        f"{API}/promotions",
        headers=headers,
        json={"type": "gift", "title": "Pa de regal", "detail": "Una peça"},
    )
    promo_id = created.json()["id"]
    first = await client.get(f"{API}/promotions/{promo_id}/media")
    changed = await client.patch(
        f"{API}/promotions/{promo_id}",
        headers=headers,
        json={"title": "Coca de regal"},
    )
    assert changed.status_code == 200, changed.text
    assert len(calls) == 2
    second = await client.get(f"{API}/promotions/{promo_id}/media")
    assert second.status_code == 200
    assert second.content != first.content


async def test_stale_generation_is_not_saved(db_session, monkeypatch):
    town = await malgrat(db_session)
    shop, _headers = await _merchant(db_session, town, "08380")
    promo = Promotion(
        shop_id=shop.id,
        type="gift",
        label="Regal",
        title="Pa de regal",
        detail="Una peça",
        is_fake=False,
    )
    db_session.add(promo)
    await db_session.commit()

    async def fake(prompt, **_kwargs):
        promo_row = await db_session.get(Promotion, promo.id)
        promo_row.title = "Títol canviat"
        await db_session.commit()
        return _jpeg(), 0.01

    _enable_gen(monkeypatch, fake)
    monkeypatch.setattr("app.db.SessionLocal", lambda: db_session)
    # generate_promotion_image opens its own sessions; use the test factory.
    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr("app.db.SessionLocal", maker)
    await generate_promotion_image(promo.id)
    stored = (
        await db_session.execute(
            select(PromotionMedia).where(
                PromotionMedia.promotion_id == promo.id
            )
        )
    ).scalar_one_or_none()
    assert stored is None


async def test_qa_cap_and_switch_skip_generation(
    client, db_session, monkeypatch
):
    town = await single_town(db_session, "[QA] QA KM0", "99999")
    _shop, headers = await _merchant(
        db_session, town, "99999", fake=True, tag="qa"
    )
    calls: list[str] = []

    async def fake(prompt, **_kwargs):
        calls.append(prompt)
        return _jpeg(), 0.01

    _enable_gen(monkeypatch, fake)
    r = await client.post(
        f"{API}/promotions",
        headers=headers,
        json={"type": "gift", "title": "[QA] oferta", "detail": "prova"},
    )
    assert r.status_code == 201, r.text
    assert calls == []

    town2 = await malgrat(db_session)
    _shop2, headers2 = await _merchant(db_session, town2, "08380", tag="real")
    settings = get_settings()
    monkeypatch.setattr(
        "app.services.promotion_images.generate_jpeg", generate_jpeg
    )
    monkeypatch.setattr(settings, "image_gen_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", "test-key-not-real")
    monkeypatch.setattr(settings, "image_gen_max_per_day", 0)
    r = await client.post(
        f"{API}/promotions",
        headers=headers2,
        json={"type": "gift", "title": "Altra oferta", "detail": "text"},
    )
    assert r.status_code == 201, r.text
    listed = await client.get(f"{API}/promotions", headers=headers2)
    assert listed.json()[0]["has_image"] is False
    monkeypatch.setattr(settings, "image_gen_enabled", False)
    monkeypatch.setattr(settings, "image_gen_max_per_day", 50)
    r = await client.post(
        f"{API}/promotions",
        headers=headers2,
        json={"type": "gift", "title": "Tercera oferta", "detail": "text"},
    )
    assert r.status_code == 201, r.text
    listed = await client.get(f"{API}/promotions", headers=headers2)
    assert all(row["has_image"] is False for row in listed.json())


async def test_prompt_has_title_and_category_not_shop_or_label(
    db_session,
):
    town = await malgrat(db_session)
    shop, _headers = await _merchant(db_session, town, "08380")
    promo = Promotion(
        shop_id=shop.id,
        type="discount",
        label="−50%",
        title="Pa de pagès",
        detail="Fornejat cada matí",
        title_i18n={"ca": "Pa de pagès", "en": "Country bread"},
        detail_i18n={"ca": "Fornejat cada matí", "en": "Baked every morning"},
        i18n_source_lang="ca",
        value="50",
    )
    prompt = prompt_for(promo, shop)
    assert "Country bread" in prompt
    assert "bakery" in prompt
    assert SHOP_NAME not in prompt
    assert "−50%" not in prompt
    assert IMAGE_STYLE in prompt
    built = offer_prompt(
        offer_type="discount",
        title="Country bread",
        detail="Baked every morning",
        category="bakery",
    )
    assert "Country bread" in built
    assert SHOP_NAME not in built


async def test_large_image_becomes_jpeg_under_cap():
    jpeg = to_jpeg(_png_large(), 40_000)
    assert jpeg[:3] == b"\xff\xd8\xff"
    assert len(jpeg) <= 40_000


async def test_listing_does_not_read_image_bytes(
    client, db_session, engine
):
    town = await malgrat(db_session)
    shop, headers = await _merchant(db_session, town, "08380")
    promo = Promotion(
        shop_id=shop.id,
        type="gift",
        label="Regal",
        title="Pa de regal",
        detail="Una peça",
        active=True,
        is_fake=False,
    )
    db_session.add(promo)
    await db_session.flush()
    await upsert_promotion_media(
        db_session, promotion_id=promo.id, data=_jpeg()
    )
    await db_session.commit()

    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        public = await client.get(
            f"{API}/promotions/public",
            params={"postal_code": "08380"},
        )
        listed = await client.get(f"{API}/promotions", headers=headers)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    assert public.status_code == 200, public.text
    assert public.json()[0]["has_image"] is True
    assert listed.json()[0]["has_image"] is True
    media_selects = [
        sql for sql in statements if "promotion_media" in sql.lower()
    ]
    assert media_selects
    for sql in media_selects:
        lowered = sql.lower()
        assert "promotion_media.data" not in lowered
        assert " data" not in lowered.split("from")[0]

