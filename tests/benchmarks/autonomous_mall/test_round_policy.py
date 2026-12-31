"""Round-based anonymous admission policy tests (no Factorio engine required)."""

from __future__ import annotations

from benchmarks.autonomous_mall.production import observation_is_quiescent


def test_two_plus_two_overshoot_is_not_settled_by_aggregate_completions() -> None:
    # Two workers each accepted two gear crafts. One worker finished three and the other one:
    # four anonymous completions have arrived, D - F is zero, yet the second worker still owes
    # one craft. The observer must not treat the round as settled.
    aggregate_completions = 4
    accepted = 4
    assert aggregate_completions - accepted == 0
    assert not observation_is_quiescent(
        available=1,
        worker_count=2,
        accepted=0,
        finished_valid=0,
        stock_stable=True,
        robots_available=10,
        robots_total=10,
    )
    # Only after the second worker is actually ready again (and receipt/report/robot state is
    # quiescent) may another round begin.
    assert observation_is_quiescent(
        available=2,
        worker_count=2,
        accepted=0,
        finished_valid=0,
        stock_stable=True,
        robots_available=10,
        robots_total=10,
    )


def test_round_closure_requires_every_quiescence_condition() -> None:
    good = dict(
        available=2,
        worker_count=2,
        accepted=0,
        finished_valid=0,
        stock_stable=True,
        robots_available=10,
        robots_total=10,
    )
    assert observation_is_quiescent(**good)
    for field, value in (
        ("available", 1),
        ("accepted", 1),
        ("finished_valid", 1),
        ("stock_stable", False),
        ("robots_available", 9),
        ("robots_total", 0),
        ("robots_available", 0),
    ):
        broken = dict(good)
        broken[field] = value
        assert not observation_is_quiescent(**broken), (field, value)
