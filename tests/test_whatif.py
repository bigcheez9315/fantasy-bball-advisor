import datetime as dt

import pytest

from fantasy import matchup as M
from fantasy.players import Player
from fantasy.schedule import Schedule
from fantasy.whatif import Scenario, build, parse_scenario


def _p(pid, name, pos, team="AAA", slot="BN", status="", value=0.0):
    p = Player(pid=pid, name=name, positions=pos, team=team, status=status,
               selected_position=slot, source="roster")
    p.blended_value = value
    return p


def test_parse_scenario_splits_verbs_and_names():
    sc = parse_scenario("drop Alex Sarr, Jeremiah Fears; activate Zach LaVine; add Devin Vassell")
    assert sc.drop == ["Alex Sarr", "Jeremiah Fears"]
    assert sc.activate == ["Zach LaVine"]
    assert sc.add == ["Devin Vassell"]
    with pytest.raises(SystemExit):
        parse_scenario("bench Alex Sarr")


def test_healthy_player_in_il_slot_is_not_active():
    parked = _p(1, "Healthy On IL", ["SG"], slot="IL")
    hurt = _p(2, "Hurt On IL", ["SG"], slot="IL", status="O")
    normal = _p(3, "Normal", ["SG"])
    assert M.parked_on_il(parked) and not M.parked_on_il(hurt)
    assert M.active([parked, hurt, normal]) == [hurt, normal]


def test_build_activates_drops_and_checks_roster_math():
    roster = [
        _p(1, "Zach LaVine", ["SG"], slot="IL", value=1.0),
        _p(2, "Lauri Markkanen", ["SF"], slot="IL", value=0.5),
        _p(3, "Alex Sarr", ["C"], value=-3.0),
    ]
    one = build(roster, parse_scenario("activate Zach LaVine; drop Alex Sarr"), {})
    assert [p.name for p in one.dropped] == ["Alex Sarr"]
    assert next(p for p in one.roster if p.name == "Zach LaVine").selected_position == "BN"
    assert roster[0].selected_position == "IL"  # original untouched
    assert one.value_in == 1.0 and one.value_out == -3.0
    # Markkanen still parked healthy on IL -> Yahoo blocks the drop.
    assert any("blocks adds/drops" in w for w in one.warnings)

    short = build(roster, parse_scenario("activate Zach LaVine, Lauri Markkanen; drop Alex Sarr"), {})
    assert any("1 more drop" in w for w in short.warnings)

    with pytest.raises(SystemExit):
        build(roster, parse_scenario("activate Alex Sarr"), {})


def test_projection_counts_empty_slots():
    day = dt.date(2026, 12, 14)
    sched = Schedule(by_date={day.isoformat(): {"AAA"}})
    players = [_p(1, "Only Center", ["C"])]
    proj = M.project({}, players, ["C", "C", "PG"], [day], sched)
    assert proj.starts == 1
    assert proj.empty == {"C": 1, "PG": 1}


def test_unknown_scenario_player_is_an_error():
    with pytest.raises(SystemExit):
        build([_p(1, "Alex Sarr", ["C"])], Scenario("x", drop=["Nobody"]), {})
