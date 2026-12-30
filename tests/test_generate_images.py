"""The missing-images script lists first and never overwrites a picture."""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import Promotion, PromotionMedia, Reward, RewardMedia, Shop, User
from app.roles import flags_from_roles
from app.services.missing_images import generate_missing
from tests._municipalities import malgrat, single_town

pytestmark = pytest.mark.asyncio


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), (180, 90, 40)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def _shop(db, town, postal: str) -> Shop:
    shop = Shop(
        town_id=town.id,
        name="Forn del script",
        contact_email="forn-script@test.cat",
        status="active",
        categories=["bakery"],
        postal_code=postal,
        is_fake=False,
    )
    db.add(shop)
    await db.flush()
    db.add(
        User(
            email="merchant-script@test.cat",
            slug="merchant-script",
            postal_code=postal,
            points=0,
            shop_id=shop.id,
            **flags_from_roles(["merchant", "resident"]),
        )
    )
    await db.commit()
    return shop


async def test_script_dry_run_limit_and_rewards(db_session, monkeypatch):
    town = await malgrat(db_session)
    shop = await _shop(db_session, town, "08380")
    for i in range(3):
        db_session.add(
            Promotion(
                shop_id=shop.id,
                type="gift",
                label="Regal",
                title=f"Oferta {i}",
                detail="text",
                active=True,
                is_fake=False,
            )
        )
    demo = await single_town(db_session, "Demo KM0", "00000")
    jpeg = _jpeg()
    with_image = Reward(
        town_id=demo.id,
        name="[DEMO] Amb foto",
        description="ja en té",
        type="discount",
        points_required=10,
        status="active",
        is_fake=True,
    )
    without = Reward(
        town_id=demo.id,
        name="[DEMO] Sense foto",
        description="cal generar",
        type="discount",
        points_required=10,
        status="active",
        is_fake=True,
    )
    real = Reward(
        town_id=town.id,
        name="Premi real",
        description="municipi",
        type="discount",
        points_required=10,
        status="active",
        is_fake=False,
    )
    db_session.add_all([with_image, without, real])
    await db_session.flush()
    db_session.add(
        RewardMedia(
            reward_id=with_image.id,
            content_type="image/jpeg",
            data=jpeg,
            byte_size=len(jpeg),
        )
    )
    await db_session.commit()

    called = {"n": 0}

    async def fake(prompt, **_kwargs):
        called["n"] += 1
        return jpeg, 0.01

    monkeypatch.setattr("app.services.missing_images.generate_jpeg", fake)

    dry = await generate_missing(
        db_session, only="all", limit=2, apply=False
    )
    assert called["n"] == 0
    assert dry.skipped_limit >= 1
    assert len(dry.listed) == 2
    media = (
        await db_session.execute(select(PromotionMedia))
    ).scalars().all()
    assert media == []

    applied = await generate_missing(
        db_session, only="rewards", limit=20, apply=True
    )
    assert applied.generated == 1
    rows = (
        await db_session.execute(select(RewardMedia))
    ).scalars().all()
    by_reward = {row.reward_id: row for row in rows}
    assert with_image.id in by_reward
    assert without.id in by_reward
    assert real.id not in by_reward
    assert by_reward[with_image.id].data == jpeg


@pytest.mark.filterwarnings(
    "ignore:The test .* is marked with '@pytest.mark.asyncio'"
)
def test_importing_generate_images_does_not_load_the_database():
    root = Path(__file__).resolve().parents[1]
    code = (
        "import scripts.generate_images\n"
        "import sys\n"
        "assert 'app.config' not in sys.modules\n"
        "assert 'app.db' not in sys.modules\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
