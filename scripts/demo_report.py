"""How many people try the demonstration, week by week.

Usage (from repo root):

    python -m scripts.demo_report
    python -m scripts.demo_report --target railway

Read only. Counts demo accounts (the same definition as the five steps)
by week of signup and by the municipality they chose. It never prints a
name, an email or an address. Shirt requests are not in this report.

With --target railway it only reads UAT.
"""

from __future__ import annotations

import argparse
import asyncio

from scripts._target import TARGETS, point_at


async def _run() -> int:
    from app.db import SessionLocal
    from app.services.demo_report import build_demo_report

    async with SessionLocal() as db:
        report = await build_demo_report(db)
        await db.rollback()
    for line in report.lines():
        print(line)
    return 0


async def main() -> int:
    from app.db import engine

    try:
        return await _run()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS, default="local")
    parsed = parser.parse_args()
    print(f"Database: {point_at(parsed.target)}")
    raise SystemExit(asyncio.run(main()))
