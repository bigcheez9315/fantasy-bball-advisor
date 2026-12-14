"""What-if: project a matchup week under different roster moves.

Each scenario is a set of drops, adds and IL activations. For each one the
week is projected day by day (best lineup every day, real NBA schedule) and
scored against the *opponent's* projected week, so the output is category win
chances, not just your own totals. It also counts unfilled lineup slots -- the
cost a pure value ranking misses (e.g. dropping your third center when your
other two never play the same day) -- and shows long-term value in vs out.

Scenario syntax: "drop Alex Sarr, Jeremiah Fears; activate Zach LaVine; add Devin Vassell"
"""
from __future__ import annotations

import copy
import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from rich.table import Table

from . import matchup as M
from .players import Player
from .report import console

VERBS = ("drop", "add", "activate")


@dataclass
class Scenario:
    label: str
    drop: list[str] = field(default_factory=list)
    add: list[str] = field(default_factory=list)
    activate: list[str] = field(default_factory=list)


def parse_scenario(text: str) -> Scenario:
    """'drop A, B; add C; activate D' -> Scenario. Verbs may repeat."""
    sc = Scenario(label=text.strip())
    for part in filter(None, (s.strip() for s in text.split(";"))):
        verb, _, rest = part.partition(" ")
        verb = verb.casefold()
        if verb not in VERBS:
            raise SystemExit(f"Bad scenario part {part!r}: start it with one of {', '.join(VERBS)}.")
        names = [n.strip() for n in rest.split(",") if n.strip()]
        if not names:
            raise SystemExit(f"Bad scenario part {part!r}: no player names.")
        getattr(sc, verb).extend(names)
    return sc


@dataclass
class Built:
    roster: list[Player]  # everyone still on the team, IL slots included
    added: list[Player]
    activated: list[Player]
    dropped: list[Player]
    warnings: list[str] = field(default_factory=list)

    @property
    def value_in(self) -> float:
        return sum(p.blended_value for p in self.added + self.activated)

    @property
    def value_out(self) -> float:
        return sum(p.blended_value for p in self.dropped)


def _find(players: list[Player], name: str) -> Player:
    key = name.casefold()
    hits = [p for p in players if p.name.casefold() == key] or [
        p for p in players if key in p.name.casefold()
    ]
    if len(hits) != 1:
        names = ", ".join(p.name for p in hits) or "nobody"
        raise SystemExit(f"{name!r} matches {names} on your roster; be more specific.")
    return hits[0]


def build(my_players: list[Player], sc: Scenario, new_players: dict[str, Player]) -> Built:
    """Apply a scenario to your roster. `new_players` maps add-names to Players."""
    dropped = [_find(my_players, n) for n in sc.drop]
    gone = {p.pid for p in dropped}
    activated = []
    for name in sc.activate:
        p = _find(my_players, name)
        if p.selected_position not in M.IL_SLOTS:
            raise SystemExit(f"{p.name} isn't in an IL slot; nothing to activate.")
        activated.append(p)
    moved = {p.pid for p in activated}
    roster = []
    for p in my_players:
        if p.pid in gone:
            continue
        if p.pid in moved:
            p = copy.copy(p)
            p.selected_position = "BN"
        roster.append(p)
    added = [new_players[n.casefold()] for n in sc.add]
    roster += added

    out = Built(roster, added, activated, dropped)
    # Roster spots: IL slots don't count. Activations and adds each need one.
    need = len(added) + len(activated) - len(dropped)
    if need > 0:
        out.warnings.append(f"needs {need} more drop(s) to fit the roster")
    elif need < 0:
        out.warnings.append(f"leaves {-need} open roster spot(s)")
    parked = [p.name for p in roster if M.parked_on_il(p)]
    if parked and (sc.add or sc.drop):
        out.warnings.append(
            f"Yahoo blocks adds/drops while {', '.join(parked)} sits healthy on IL"
        )
    return out


@dataclass
class Outcome:
    scenario: Scenario
    built: Built
    proj: M.Projection
    rows: list[M.CatOutlook]

    @property
    def expected_wins(self) -> float:
        return M.expected_wins(self.rows)


def target_week(client: Any, today: dt.date, which: str) -> tuple[M.Matchup, list[dt.date], bool]:
    """(matchup, days to project, is_future). 'auto' = this week unless it ends today."""
    key = client.my_team_key()
    current = M.parse_matchup(client.matchup_raw(), key)
    if current is None:
        raise SystemExit("No matchup this week (bye or offseason).")
    if which == "current" or (which == "auto" and today < current.end):
        return current, M.remaining_days(current, today), False
    nxt = M.parse_matchup(client.matchup_raw(week=current.week + 1), key)
    if nxt is None:
        raise SystemExit("No matchup next week.")
    days = [nxt.start + dt.timedelta(days=i) for i in range((nxt.end - nxt.start).days + 1)]
    return nxt, days, True


def run(client: Any, analysis: Any, texts: list[str], which: str = "auto") -> tuple[M.Matchup, M.Projection, list[Outcome]]:
    from .compare import collect

    scenarios = [Scenario("no change")] + [parse_scenario(t) for t in texts]
    matchup, days, future = target_week(client, analysis.date, which)
    if not days:
        raise SystemExit("No days left to project in that week.")
    me_now = {} if future else matchup.me.totals
    opp_now = {} if future else matchup.opp.totals

    opp_players = M.team_players(client, analysis, matchup.opp.team_key)
    opp_proj = M.project(opp_now, M.active(opp_players), analysis.slots, days, analysis.schedule)

    add_names = list(dict.fromkeys(n for sc in scenarios for n in sc.add))
    new = {}
    for p in (c.player for c in collect(client, analysis, add_names, days=0)) if add_names else []:
        new[p.name.casefold()] = p
    for n in add_names:  # map the typed name onto the resolved player
        if n.casefold() not in new:
            match = [p for k, p in new.items() if n.casefold() in k]
            if not match:
                raise SystemExit(f"Couldn't find {n!r} to add.")
            new[n.casefold()] = match[0]

    outcomes = []
    for sc in scenarios:
        built = build(analysis.my_players, sc, new)
        proj = M.project(me_now, M.active(built.roster), analysis.slots, days, analysis.schedule)
        rows = M.outlook(analysis.cats, me_now, opp_now, proj, opp_proj)
        outcomes.append(Outcome(sc, built, proj, rows))
    return matchup, opp_proj, outcomes


def _cell(row: M.CatOutlook) -> str:
    if row.cat in M.PCT_PARTS:
        return f"{row.me_proj:.3f} ({row.p_win:.0%})"
    return f"{row.me_proj:.0f} ({row.p_win:.0%})"


def print_whatif(matchup: M.Matchup, opp_proj: M.Projection, outcomes: list[Outcome]) -> None:
    punted = M.punt_cats()
    console.rule(
        f"What-if: week {matchup.week} vs {matchup.opp.name}  "
        f"({matchup.start:%a %m/%d} - {matchup.end:%a %m/%d})"
    )
    table = Table(title="Projected week (your total, chance to win the category)", title_justify="left")
    table.add_column("")
    table.add_column("Opp", justify="right")
    for i, o in enumerate(outcomes):
        table.add_column(f"[{i}]", justify="right")
    for k, row in enumerate(outcomes[0].rows):
        cat = row.cat + (" (punt)" if row.cat in punted else "")
        opp = f"{row.opp_proj:.3f}" if row.cat in M.PCT_PARTS else f"{row.opp_proj:.0f}"
        table.add_row(cat, opp, *(_cell(o.rows[k]) for o in outcomes))
    table.add_row("Expected cats won", "", *(f"{o.expected_wins:.1f}" for o in outcomes))
    table.add_row("Starts", str(opp_proj.starts), *(str(o.proj.starts) for o in outcomes))
    table.add_row(
        "Empty slots", "",
        *(", ".join(f"{s}x{n}" for s, n in sorted(o.proj.empty.items())) or "-" for o in outcomes),
    )
    table.add_row(
        "Value in / out", "",
        *(f"{o.built.value_in:+.1f} / {o.built.value_out:+.1f}" for o in outcomes),
    )
    console.print(table)
    for i, o in enumerate(outcomes):
        line = f"  [{i}] {o.scenario.label}"
        if o.built.warnings:
            line += f"   [yellow]! {'; '.join(o.built.warnings)}[/yellow]"
        console.print(line)
    console.print(
        "\nValue in/out = long-term blended value of players gained vs given up "
        "(season-level, not this week). Empty slots = lineup slots with nobody "
        "eligible playing that day, summed over the week."
    )
