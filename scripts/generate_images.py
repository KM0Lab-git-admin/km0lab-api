"""Generate missing offer images and catalog reward images.

Usage (from repo root):

    python -m scripts.generate_images --target local --only offers --limit 20
    python -m scripts.generate_images --target local --apply

Without --apply it lists what it would generate and does not call OpenAI.
--target railway is UAT. Production needs --confirm with the database name.
"""

from __future__ import annotations

import argparse
import asyncio

from scripts._target import TARGETS, guard_write, point_at


async def _run(args: argparse.Namespace) -> int:
    from app.db import SessionLocal
    from app.services.missing_images import generate_missing

    async with SessionLocal() as db:
        report = await generate_missing(
            db,
            only=args.only,
            limit=args.limit,
            apply=args.apply,
        )
        if args.apply:
            await db.commit()
        else:
            await db.rollback()
    for line in report.lines():
        print(f"  {line}")
    if not args.apply:
        print("  Nothing written: run again with --apply.")
    return 0


async def main(args: argparse.Namespace) -> int:
    from app.db import engine

    try:
        return await _run(args)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS, default="local")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default=None)
    parser.add_argument(
        "--only", choices=("offers", "rewards", "all"), default="all"
    )
    parser.add_argument("--limit", type=int, default=20)
    parsed = parser.parse_args()
    print(f"Database: {point_at(parsed.target)}")
    guard_write(parsed.target, apply=parsed.apply, confirm=parsed.confirm)
    raise SystemExit(asyncio.run(main(parsed)))
