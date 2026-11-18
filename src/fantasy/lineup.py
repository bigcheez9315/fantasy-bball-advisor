"""Daily lineup optimization: fill the startable slots with the best eligible
players who actually have a game.

This is an assignment problem (players -> slots, maximize total value), solved
exactly with the Hungarian algorithm rather than greedily, because greedy
position filling gets this wrong in exactly the cases you care about: your best
player being the only one who can fill C, so slotting him at Util strands the
slot.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from scipy.optimize import linear_sum_assignment

from .players import Player
from .schedule import Schedule

ALL_POSITIONS = {"PG", "SG", "SF", "PF", "C", "G", "F"}
# A slot accepts a player if the player lists the slot, or lists any of these.
SLOT_GROUPS: dict[str, set[str]] = {
    "G": {"PG", "SG", "G"},
    "F": {"SF", "PF", "F"},
    "Util": ALL_POSITIONS,
    "UTIL": ALL_POSITIONS,
}

INELIGIBLE = 1e6


def eligible(player: Player, slot: str) -> bool:
    if slot in {"Util", "UTIL"}:
        return True
    if slot in player.positions:
        return True
    return bool(SLOT_GROUPS.get(slot, set()) & set(player.positions))


@dataclass
class LineupPlan:
    date: dt.date
    starters: list[tuple[str, Player]] = field(default_factory=list)
    bench: list[Player] = field(default_factory=list)
    inactive: list[Player] = field(default_factory=list)  # no game today
    unfilled: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def total_value(self) -> float:
        return sum(p.blended_value for _, p in self.starters)

    def starter_ids(self) -> set[int]:
        return {p.pid for _, p in self.starters}


def _candidates(
    players: list[Player], date: dt.date, schedule: Schedule, include_questionable: bool
) -> tuple[list[Player], list[Player], list[Player]]:
    """Split the roster into playable, no-game, and ruled-out groups."""
    playable: list[Player] = []
    no_game: list[Player] = []
    ruled_out: list[Player] = []
    for player in players:
        if player.is_out:
            ruled_out.append(player)
        elif player.is_questionable and not include_questionable:
            ruled_out.append(player)
        elif not schedule.plays_on(player.team, date):
            no_game.append(player)
        else:
            playable.append(player)
    return playable, no_game, ruled_out


def optimize(
    players: list[Player],
    slots: list[str],
    date: dt.date | None = None,
    schedule: Schedule | None = None,
    include_questionable: bool = True,
    value: Callable[[Player], float] | None = None,
) -> LineupPlan:
    """Best legal assignment of players to startable slots for one date.

    `value` defaults to season-long blended value; pass a matchup-weighted
    one to set the lineup for the categories still in play this week.
    """
    value = value or (lambda p: p.blended_value)
    date = date or dt.date.today()
    schedule = schedule or Schedule(available=False)
    plan = LineupPlan(date=date)

    if not schedule.available:
        plan.notes.append(
            "NBA schedule unavailable - every healthy player treated as playing."
        )

    playable, no_game, ruled_out = _candidates(
        players, date, schedule, include_questionable
    )
    plan.inactive = sorted(no_game, key=lambda p: -p.blended_value)
    if not slots:
        plan.notes.append("No startable slots found in league settings.")
        return plan
    if not playable:
        plan.unfilled = list(slots)
        plan.notes.append("Nobody on the roster is both healthy and playing today.")
        plan.bench = sorted(ruled_out, key=lambda p: -p.blended_value)
        return plan

    # Shift values positive so that leaving a slot empty is never "cheaper"
    # than filling it with a below-average player.
    offset = min((value(p) for p in playable), default=0.0)
    cost = np.full((len(playable), len(slots)), INELIGIBLE, dtype=float)
    for i, player in enumerate(playable):
        for j, slot in enumerate(slots):
            if eligible(player, slot):
                cost[i, j] = -(value(player) - offset + 1.0)

    rows, cols = linear_sum_assignment(cost)
    assigned: set[int] = set()
    for i, j in zip(rows, cols):
        if cost[i, j] >= INELIGIBLE / 2:
            continue  # forced pairing of an ineligible player; not a real start
        plan.starters.append((slots[j], playable[i]))
        assigned.add(i)

    plan.starters.sort(key=lambda pair: (slots.index(pair[0]), -pair[1].blended_value))

    # A slot name can appear several times (two Util, three G), so subtract
    # filled slots one at a time rather than comparing sets.
    remaining = list(slots)
    for slot, _ in plan.starters:
        if slot in remaining:
            remaining.remove(slot)
    plan.unfilled = remaining

    plan.bench = sorted(
        [p for i, p in enumerate(playable) if i not in assigned] + ruled_out,
        key=lambda p: -p.blended_value,
    )

    for _, player in plan.starters:
        if player.is_questionable:
            plan.notes.append(f"{player.name} is {player.status} - confirm before lock.")
    return plan


@dataclass
class Fit:
    """What a player adds to a given roster, day by day.

    `starts` counts games he'd be in the lineup; `added_days` are the ones
    where that's a start you otherwise wouldn't have had (an open slot).
    On the rest he only replaces someone, so the gain is the gap between
    them, not a whole extra game.
    """

    starts: int = 0
    games: int = 0
    benched_days: list[dt.date] = field(default_factory=list)
    added_days: list[dt.date] = field(default_factory=list)
    displaced: dict[dt.date, str] = field(default_factory=dict)

    @property
    def added(self) -> int:
        return len(self.added_days)

    @property
    def ratio(self) -> float:
        """Share of his games that add a start: the real schedule fit."""
        return self.added / self.games if self.games else 0.0

    def describe(self) -> str:
        if not self.games:
            return "no games in the window"
        text = f"adds a start in {self.added} of his {self.games} games"
        if self.added_days:
            text += " (" + ", ".join(f"{d:%a}" for d in self.added_days) + ")"
        if self.displaced:
            swaps = ", ".join(f"{d:%a} over {name}" for d, name in self.displaced.items())
            text += f"; otherwise just replaces someone: {swaps}"
        if self.benched_days:
            days = ", ".join(f"{d:%a}" for d in self.benched_days)
            text += f"; benched {days} (lineup/position full)"
        return text


def lineup_fit(
    player: Player,
    roster: list[Player],
    slots: list[str],
    schedule: Schedule,
    days: list[dt.date],
) -> Fit:
    """Day-by-day: does this player add a start on `roster`, or just bump
    someone who'd have started anyway?

    Games on days your slots for his positions are already full are worth only
    the upgrade over whoever he replaces, which is often nothing.
    """
    fit = Fit()
    if not schedule.available:
        return fit
    without = [p for p in roster if p.pid != player.pid]
    for day in days:
        if not schedule.plays_on(player.team, day) or player.is_out:
            continue
        fit.games += 1
        plan = optimize(roster, slots, date=day, schedule=schedule)
        if player.pid not in plan.starter_ids():
            fit.benched_days.append(day)
            continue
        fit.starts += 1
        base = optimize(without, slots, date=day, schedule=schedule)
        if len(plan.starters) > len(base.starters):
            fit.added_days.append(day)
        else:
            bumped = base.starter_ids() - plan.starter_ids()
            names = [p.name for _, p in base.starters if p.pid in bumped]
            fit.displaced[day] = names[0] if names else "someone"
    return fit


def fillable_slots(players: list[Player], slots: list[str]) -> int:
    """How many slots this player set can cover, ignoring value and schedule.

    Used to catch a swap that would leave you unable to field a legal lineup
    (dropping your only center, say).
    """
    if not players or not slots:
        return 0
    cost = np.full((len(players), len(slots)), INELIGIBLE, dtype=float)
    for i, player in enumerate(players):
        for j, slot in enumerate(slots):
            if eligible(player, slot):
                cost[i, j] = -1.0
    rows, cols = linear_sum_assignment(cost)
    return sum(1 for i, j in zip(rows, cols) if cost[i, j] < INELIGIBLE / 2)
