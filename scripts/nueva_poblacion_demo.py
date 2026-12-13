"""Register a municipality so the demo can show its name for 45 days.

Usage (from repo root):

    python -m scripts.nueva_poblacion_demo --name "Blanes" --postal-code 17300
    python -m scripts.nueva_poblacion_demo --name "Blanes" --postal-code 17300 --apply

Chains add_town, the header illustration and the pilot's points. It does
not create shops. Without --apply it only shows what it would do. With
--target railway it writes to UAT, so it only runs when the user asks to
publish.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import date, timedelta
from pathlib import Path

from scripts._target import TARGETS, guard_write, point_at
from scripts.add_town import register_town
from scripts.seed_town_art import seed_art_for_town

DEMO_DAYS = 45
SHOP_WARNING = (
    "No des de alta comercios en esta población mientras sea de demostración"
)
REGISTRY = (
    Path(__file__).resolve().parents[2]
    / "Docs"
    / "marketing"
    / "piloto"
    / "demo"
    / "poblaciones-de-demo.md"
)
REGISTRY_HEADER = """# Poblaciones de demostración (45 días)

Registro manual. El apagado aún no es automático.

| Población | CP | Alta | Fin |
| --- | --- | --- | --- |
"""


def registry_line(name: str, postal_code: str, start: date) -> str:
    end = start + timedelta(days=DEMO_DAYS)
    return f"| {name} | {postal_code} | {start.isoformat()} | {end.isoformat()} |"


def append_registry(
    path: Path, name: str, postal_code: str, start: date, *, apply: bool
) -> str:
    line = registry_line(name, postal_code, start)
    if not apply:
        return f"  registry: would add {line}"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else REGISTRY_HEADER
    if line in text.splitlines():
        return f"  registry: already listed ({name} {postal_code})"
    if not text.endswith("\n"):
        text += "\n"
    path.write_text(text + line + "\n", encoding="utf-8")
    return f"  registry: added {name} until {(start + timedelta(days=DEMO_DAYS)).isoformat()}"


async def setup_demo_population(
    db,
    name: str,
    postal_codes: list[str],
    *,
    apply: bool,
    registry_path: Path | None = None,
    today: date | None = None,
) -> list[str]:
    """Town, art, pilot points. Repeatable. Missing art is not an error."""
    from app.services.pilot_points import set_pilot_points

    start = today or date.today()
    entity = f"Ajuntament de {name}"
    town, lines = await register_town(
        db, name, postal_codes, entity, apply=apply, commit=False
    )
    if town is None and apply is False:
        lines.append(f"  {SHOP_WARNING}")
        lines.append(registry_line(name, postal_codes[0], start))
        return lines
    if town is None:
        lines.append("  stopped: the town was not created")
        return lines

    lines.append(await seed_art_for_town(db, town, apply=apply))
    report = await set_pilot_points(db, town, apply=apply)
    if report.changes:
        lines.append(
            f"  {town.name}: {len(report.changes)} pilot point changes"
            + ("" if apply else " (dry-run)")
        )
    else:
        lines.append(f"  {town.name}: pilot points already in place")
    lines.append(f"  {SHOP_WARNING}")
    lines.append(
        append_registry(
            registry_path or REGISTRY,
            name,
            postal_codes[0],
            start,
            apply=apply,
        )
    )
    return lines


async def _run(args: argparse.Namespace) -> int:
    from app.db import SessionLocal

    codes = [c.strip() for c in args.postal_code]
    async with SessionLocal() as db:
        lines = await setup_demo_population(
            db, args.name.strip(), codes, apply=args.apply
        )
        if args.apply:
            await db.commit()
        else:
            await db.rollback()
    for line in lines:
        print(line)
    return 0


async def main(args: argparse.Namespace) -> int:
    from app.db import engine

    try:
        return await _run(args)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--postal-code", required=True, action="append")
    parser.add_argument("--target", choices=TARGETS, default="local")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default=None)
    parsed = parser.parse_args()
    print(f"Database: {point_at(parsed.target)}")
    guard_write(parsed.target, apply=parsed.apply, confirm=parsed.confirm)
    raise SystemExit(asyncio.run(main(parsed)))
