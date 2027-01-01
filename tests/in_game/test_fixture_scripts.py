"""Pure-Python contracts for guarded round scripts and fixture serialization."""

from __future__ import annotations

from dataclasses import replace

import pytest

from factorio_circuit.devices._blueprint import encode_blueprint
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.fixture import (
    BLUEPRINT_VERSION,
    Fixture,
    PortBinding,
    SignalRef,
    lua_string_module,
    validate_fixture,
)

RUN_ID = "round-script-unit"
CASE = "round-script-unit"
ENGINE_VERSION = "2.1.28"


def _fixture(**overrides: object) -> Fixture:
    blueprint = {
        "item": "blueprint",
        "label": "round script unit",
        "version": BLUEPRINT_VERSION,
        "entities": [
            {
                "entity_number": 1,
                "name": "constant-combinator",
                "position": {"x": 0.5, "y": 0.5},
                "player_description": "round script unit entity",
            }
        ],
        "wires": [],
    }
    signal = SignalRef("virtual", "signal-A")
    ports = (
        PortBinding("request", "input", 1, 1, "red", signal),
        PortBinding("offer", "input", 1, 1, "red", None),
        PortBinding("valid", "input", 1, 1, "red", signal),
        PortBinding("accepted", "output", 1, 1, "red", signal),
        PortBinding("available", "output", 1, 1, "red", signal),
    )
    defaults: dict[str, object] = {
        "case": CASE,
        "run_id": RUN_ID,
        "engine_version": ENGINE_VERSION,
        "blueprint": encode_blueprint(blueprint),
        "ports": ports,
        "driven_ports": (),
        "schedule": (),
        "record_rows": 500,
        "deadline_ticks": 1000,
        "rounds": (({"recipe:copper-cable:normal": 1},),),
        "early_finish": True,
        "round_settle_ticks": 4,
        "worker_count": 2,
    }
    defaults.update(overrides)
    return make_fixture(**defaults)  # type: ignore[arg-type]


def test_round_script_fixture_round_trips_and_serializes() -> None:
    fixture = _fixture()
    validate_fixture(fixture)
    restored = Fixture.from_json(fixture.to_json())
    assert restored == fixture
    assert restored.rounds == (({"recipe:copper-cable:normal": 1},),)
    assert restored.early_finish is True
    assert restored.round_settle_ticks == 4
    assert restored.worker_count == 2
    assert restored.round_slot_reuse is False
    module = lua_string_module(fixture)
    assert '"rounds"' in module
    assert '"round_settle_ticks":4' in module
    assert '"worker_count":2' in module


@pytest.mark.parametrize(
    "rounds",
    [
        (({"recipe:copper-cable:normal": 0},),),
        (({"recipe:copper-cable:normal": -1},),),
        (({"not-a-signal-key": 1},),),
    ],
)
def test_round_script_rejects_invalid_offer_counts(rounds) -> None:
    with pytest.raises(ValueError):
        validate_fixture(_fixture(rounds=rounds))


def test_round_script_rejects_missing_worker_or_missing_ports() -> None:
    with pytest.raises(ValueError, match="worker_count"):
        validate_fixture(_fixture(worker_count=0))
    with pytest.raises(ValueError, match="worker_count"):
        validate_fixture(
            _fixture(rounds=(({"recipe:copper-cable:normal": 1},) * 3,), worker_count=2)
        )
    fixture = _fixture()
    without_request = replace(
        fixture, ports=tuple(port for port in fixture.ports if port.name != "request")
    )
    with pytest.raises(ValueError, match="request"):
        validate_fixture(without_request)
    with pytest.raises(ValueError, match="round scripts drive"):
        validate_fixture(_fixture(driven_ports=("valid",)))


def test_early_finish_requires_a_round_script() -> None:
    with pytest.raises(ValueError, match="early_finish"):
        validate_fixture(_fixture(rounds=(), early_finish=True))


def test_round_slot_reuse_allows_more_offers_than_workers() -> None:
    rounds = (({"recipe:copper-cable:normal": 1},) * 3,)
    with pytest.raises(ValueError, match="more offers than worker_count"):
        validate_fixture(_fixture(rounds=rounds, worker_count=2))
    fixture = _fixture(rounds=rounds, worker_count=2, round_slot_reuse=True)
    validate_fixture(fixture)
    restored = Fixture.from_json(fixture.to_json())
    assert restored == fixture
    assert restored.round_slot_reuse is True
    assert fixture.to_json()["round_slot_reuse"] is True
    with pytest.raises(ValueError, match="round_slot_reuse"):
        validate_fixture(_fixture(rounds=(), round_slot_reuse=True, early_finish=False))


def test_sparse_hold_schedule_round_trips() -> None:
    fixture = _fixture(
        rounds=(),
        early_finish=False,
        driven_ports=("request",),
        schedule=({"request": 1}, {}),
        sparse_schedule=True,
        hold_schedule=True,
    )
    validate_fixture(fixture)
    restored = Fixture.from_json(fixture.to_json())
    assert restored.sparse_schedule is True
    assert restored.hold_schedule is True
    assert restored.schedule == ({"request": 1}, {})


def test_sparse_schedule_rejects_undriven_ports() -> None:
    fixture = _fixture(
        rounds=(),
        early_finish=False,
        driven_ports=("request",),
        schedule=({"accepted": 1},),
        sparse_schedule=True,
    )
    with pytest.raises(ValueError, match="non-driven ports"):
        validate_fixture(fixture)


def test_stop_after_tick_requires_stop_port_and_round_trips() -> None:
    fixture = _fixture(
        rounds=(),
        early_finish=True,
        stop_port="accepted",
        stop_ticks=2,
        stop_after_tick=10,
    )
    validate_fixture(fixture)
    restored = Fixture.from_json(fixture.to_json())
    assert restored.stop_port == "accepted"
    assert restored.stop_ticks == 2
    assert restored.stop_after_tick == 10
    with pytest.raises(ValueError, match="stop_after_tick requires a stop_port"):
        validate_fixture(
            _fixture(
                rounds=(),
                early_finish=False,
                stop_after_tick=10,
            )
        )


def test_final_only_probe_round_trips() -> None:
    fixture = _fixture(
        rounds=(),
        early_finish=False,
        probes=(
            {
                "name": "final_machine",
                "entity": 1,
                "fields": ["recipe", "products_finished"],
                "inventories": ["crafter_input"],
                "final_only": True,
            },
        ),
    )
    validate_fixture(fixture)
    restored = Fixture.from_json(fixture.to_json())
    assert restored.probes[0].final_only is True
    assert restored.probes[0].inventories == ("crafter_input",)
