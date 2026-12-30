"""Generate one JPEG with OpenAI. Never raises.

Used for offer images and for catalog reward images that have none.
The visual style lives in ``IMAGE_STYLE``: changing that constant is
enough to change every generated picture.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
from datetime import date

import httpx
from PIL import Image

from app.config import get_settings

logger = logging.getLogger(__name__)

IMAGE_STYLE = (
    "Realistic editorial photograph, close-up of the product or service itself, "
    "inside a small local shop in a Catalan town, natural daylight, warm tones, "
    "shallow depth of field. Not an illustration, not an icon, not flat vector "
    "art, no plain coloured background."
)

IMAGE_NO_TEXT = (
    "No text, no letters, no numbers, no prices, no logos, no watermarks, "
    "no signs or posters. No identifiable real people."
)

# Same rates and fallback as events-query (gpt-image-2.6, 13-12-2026).
_USD_PER_M_TEXT = 5.0
_USD_PER_M_IMAGE_IN = 8.0
_USD_PER_M_OUTPUT = 30.0
_FALLBACK_USD = {
    "low": (0.005, 0.006),
    "medium": (0.011, 0.015),
    "high": (0.036, 0.052),
}

_TIMEOUT_S = 120.0
_day: date | None = None
_count = 0


def reset_daily_counter() -> None:
    global _day, _count
    _day = None
    _count = 0


def fallback_cost_usd() -> float:
    settings = get_settings()
    square, other = _FALLBACK_USD.get(
        settings.image_gen_quality, _FALLBACK_USD["low"]
    )
    return square if settings.image_gen_size == "1024x1024" else other


def _usage_int(obj, *path) -> int | None:
    cur = obj
    for key in path:
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            cur = getattr(cur, key, None)
    if cur is None:
        return None
    try:
        return int(cur)
    except (TypeError, ValueError):
        return None


def cost_usd(usage) -> float | None:
    if usage is None:
        return None
    text = _usage_int(usage, "input_tokens_details", "text_tokens")
    image = _usage_int(usage, "input_tokens_details", "image_tokens")
    output = _usage_int(usage, "output_tokens")
    if text is None and image is None and output is None:
        return None
    return (
        (text or 0) * _USD_PER_M_TEXT
        + (image or 0) * _USD_PER_M_IMAGE_IN
        + (output or 0) * _USD_PER_M_OUTPUT
    ) / 1_000_000


def offer_prompt(
    *,
    offer_type: str,
    title: str,
    detail: str,
    category: str,
) -> str:
    parts = [IMAGE_STYLE, f"Offer type: {offer_type}."]
    if title:
        parts.append(f"Title: {title}.")
    if detail:
        parts.append(f"Detail: {detail}.")
    if category:
        parts.append(f"Shop category: {category}.")
    parts.append(IMAGE_NO_TEXT)
    return " ".join(parts)


def reward_prompt(*, name: str, description: str) -> str:
    parts = [IMAGE_STYLE]
    if name:
        parts.append(f"Prize: {name}.")
    if description:
        parts.append(f"Detail: {description}.")
    parts.append(IMAGE_NO_TEXT)
    return " ".join(parts)


def english_or_source(
    i18n: dict | None, plain: str | None, source_lang: str | None
) -> str:
    if isinstance(i18n, dict):
        english = i18n.get("en")
        if isinstance(english, str) and english.strip():
            return english.strip()
        source = i18n.get(source_lang or "")
        if isinstance(source, str) and source.strip():
            return source.strip()
    return (plain or "").strip()


def to_jpeg(content: bytes, max_bytes: int) -> bytes:
    img = Image.open(io.BytesIO(content))
    img.load()
    if img.mode != "RGB":
        img = img.convert("RGB")
    max_side = 2400
    out = b""
    for quality in (85, 75, 65, 55, 45):
        width, height = img.size
        scale = min(1.0, max_side / max(width, height))
        work = (
            img.resize(
                (max(1, int(width * scale)), max(1, int(height * scale))),
                Image.Resampling.LANCZOS,
            )
            if scale < 1
            else img
        )
        buf = io.BytesIO()
        work.save(buf, format="JPEG", quality=quality, optimize=True)
        out = buf.getvalue()
        if len(out) <= max_bytes:
            return out
        max_side = int(max_side * 0.75)
    if out and len(out) <= max_bytes:
        return out
    raise ValueError(f"image still too large after JPEG ({len(out)} bytes)")


def _under_daily_cap() -> bool:
    global _day, _count
    today = date.today()
    if _day != today:
        _day = today
        _count = 0
    settings = get_settings()
    return _count < settings.image_gen_max_per_day


def _note_generated() -> None:
    global _count
    _count += 1


def can_generate(*, count_toward_cap: bool) -> str | None:
    """None if a call is allowed; otherwise the reason it is skipped."""
    settings = get_settings()
    if not settings.image_gen_enabled:
        return "IMAGE_GEN_ENABLED is off"
    if not (settings.openai_api_key or "").strip():
        return "OPENAI_API_KEY missing"
    if count_toward_cap and not _under_daily_cap():
        return "daily image generation cap reached"
    return None


async def generate_jpeg(
    prompt: str, *, count_toward_cap: bool = True
) -> tuple[bytes, float] | None:
    """Return ``(jpeg_bytes, cost_usd)`` or ``None``. Never raises."""
    reason = can_generate(count_toward_cap=count_toward_cap)
    if reason:
        logger.info("Image generation skipped: %s", reason)
        return None
    settings = get_settings()
    api_key = settings.openai_api_key.strip()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            resp = await client.post(
                "https://api.openai.com/v1/images/generations",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.image_gen_model,
                    "prompt": prompt,
                    "size": settings.image_gen_size,
                    "quality": settings.image_gen_quality,
                    "n": 1,
                },
            )
            resp.raise_for_status()
            body = resp.json()
        rows = body.get("data") or []
        b64 = rows[0].get("b64_json") if rows else None
        if not b64:
            logger.warning("Image generation: response without b64_json")
            return None
        raw = base64.b64decode(b64)
        jpeg = await asyncio.to_thread(
            to_jpeg, raw, settings.image_gen_max_bytes
        )
        usage = body.get("usage")
        cost = cost_usd(usage)
        if cost is None:
            logger.warning(
                "Image generation: response without usage; using fallback rate"
            )
            cost = fallback_cost_usd()
        if count_toward_cap:
            _note_generated()
        return jpeg, cost
    except Exception as exc:
        logger.warning(
            "Image generation failed (%s)", type(exc).__name__
        )
        return None
