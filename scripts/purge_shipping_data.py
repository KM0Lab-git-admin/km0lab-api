"""Wipe posted addresses on redemptions delivered more than 90 days ago.

Usage (from repo root):

    python -m scripts.purge_shipping_data
    python -m scripts.purge_shipping_data --apply
    python -m scripts.purge_shipping_data --target railway --apply

Legal: keep the address only while it is needed to send the prize.

Without --apply it only shows what it would do. With --target railway it
writes to UAT, so it only runs when the user asks to publish.
"""

from __future__ import annotations

import argparse
import asyncio

from scripts._target import TARGETS, guard_write, point_at


async def _run(args: argparse.Namespace) -> int:
    from app.db import SessionLocal
    from app.services.demo_prize import purge_shipping_data

    async with SessionLocal() as db:
        report = await purge_shipping_data(db, apply=args.apply)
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
    parsed = parser.parse_args()
    print(f"Database: {point_at(parsed.target)}")
    guard_write(parsed.target, apply=parsed.apply, confirm=parsed.confirm)
    raise SystemExit(asyncio.run(main(parsed)))
