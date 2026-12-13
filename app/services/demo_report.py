"""How many people try the demonstration, with no names in the output."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.demo import is_demo_player
from app.models import DemoProgress, QrScan, Shop, Town, User
from app.services.demo_catalog import DEMO_SCORING_SHOPS
from app.services.demo_progress import SCANS_REQUIRED, WHO

MISSING_TOWN = "sin dato"


def week_monday(when: datetime | date | None) -> date:
    """Monday of the week that contains ``when`` (Monday to Sunday)."""
    day = when.date() if isinstance(when, datetime) else when
    if day is None:
        day = date.today()
    return day - timedelta(days=day.weekday())


def _empty_who() -> dict[str, int]:
    return {option: 0 for option in WHO}


@dataclass
class ReportRow:
    week: date | None
    town: str
    created: int = 0
    scans: int = 0
    friend: int = 0
    shop: int = 0
    survey: int = 0
    completed: int = 0
    who: dict[str, int] = field(default_factory=_empty_who)

    def add(self, other: "ReportRow") -> None:
        self.created += other.created
        self.scans += other.scans
        self.friend += other.friend
        self.shop += other.shop
        self.survey += other.survey
        self.completed += other.completed
        for option in WHO:
            self.who[option] = self.who.get(option, 0) + other.who.get(option, 0)

    def line(self) -> str:
        head = "total" if self.week is None else f"{self.week.isoformat()} · {self.town}"
        who = " · ".join(f"{option} {self.who.get(option, 0)}" for option in WHO)
        return (
            f"  {head}: created {self.created} · 3 scans {self.scans} · "
            f"friend {self.friend} · shop {self.shop} · survey {self.survey} · "
            f"completed {self.completed} · {who}"
        )


@dataclass
class DemoReport:
    rows: list[ReportRow] = field(default_factory=list)
    total: ReportRow = field(default_factory=lambda: ReportRow(week=None, town=""))

    def lines(self) -> list[str]:
        return [row.line() for row in self.rows] + [self.total.line()]


async def build_demo_report(db: AsyncSession) -> DemoReport:
    """Counts demo players by week of signup and chosen municipality."""
    candidates = (
        (
            await db.execute(
                select(User).where(
                    User.is_fake.is_(True), User.postal_code == "00000"
                )
            )
        )
        .scalars()
        .all()
    )
    players = [user for user in candidates if is_demo_player(user)]
    if not players:
        return DemoReport()

    ids = [user.id for user in players]
    progress_rows = (
        (
            await db.execute(
                select(DemoProgress).where(DemoProgress.user_id.in_(ids))
            )
        )
        .scalars()
        .all()
    )
    progress = {row.user_id: row for row in progress_rows}

    town_ids = {row.demo_town_id for row in progress_rows if row.demo_town_id}
    towns = {}
    if town_ids:
        towns = {
            town.id: town.name
            for town in (
                await db.execute(select(Town).where(Town.id.in_(town_ids)))
            )
            .scalars()
            .all()
        }

    scoring_ids = list(
        (
            await db.execute(
                select(Shop.id).where(
                    Shop.is_fake.is_(True), Shop.name.in_(DEMO_SCORING_SHOPS)
                )
            )
        )
        .scalars()
        .all()
    )
    scanned: dict[str, set[str]] = defaultdict(set)
    if scoring_ids:
        for user_id, shop_id in (
            await db.execute(
                select(QrScan.user_id, QrScan.shop_id).where(
                    QrScan.user_id.in_(ids), QrScan.shop_id.in_(scoring_ids)
                )
            )
        ).all():
            scanned[user_id].add(shop_id)

    buckets: dict[tuple[date, str], ReportRow] = {}
    for user in players:
        row = progress.get(user.id)
        town = MISSING_TOWN
        if row is not None and row.demo_town_id:
            town = towns.get(row.demo_town_id, MISSING_TOWN)
        week = week_monday(user.created_at)
        key = (week, town)
        bucket = buckets.get(key)
        if bucket is None:
            bucket = ReportRow(week=week, town=town, who=_empty_who())
            buckets[key] = bucket
        bucket.created += 1
        if len(scanned[user.id]) >= SCANS_REQUIRED:
            bucket.scans += 1
        if row is not None and row.shared_friend_at is not None:
            bucket.friend += 1
        if row is not None and row.shared_shop_at is not None:
            bucket.shop += 1
        if row is not None and row.survey_at is not None:
            bucket.survey += 1
            who = (row.survey_answers or {}).get("who")
            if who in bucket.who:
                bucket.who[who] += 1
        if row is not None and row.completed_at is not None:
            bucket.completed += 1

    ordered = sorted(buckets.values(), key=lambda r: (r.week or date.min, r.town))
    total = ReportRow(week=None, town="", who=_empty_who())
    for row in ordered:
        total.add(row)
    return DemoReport(rows=ordered, total=total)
