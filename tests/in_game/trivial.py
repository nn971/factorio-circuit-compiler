"""Minimal fixture used to validate scenario discovery and failure handling."""

from __future__ import annotations

from factorio_circuit.blueprint.verify import compiler_prototype_specs, verify_blueprint_structure
from factorio_circuit.devices._blueprint import encode_blueprint
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.fixture import BLUEPRINT_VERSION, Fixture


def trivial_fixture(
    *,
    engine_version: str,
    run_id: str,
    record_rows: int = 3,
    deadline_ticks: int = 100,
) -> Fixture:
    blueprint = {
        "item": "blueprint",
        "label": "scenario discovery trivial fixture",
        "version": BLUEPRINT_VERSION,
        "entities": [
            {
                "entity_number": 1,
                "name": "constant-combinator",
                "position": {"x": 0.5, "y": 0.5},
                "player_description": (
                    "[FCC #1 | marker] INPUT trivial — scenario discovery fixture"
                ),
            }
        ],
        "wires": [],
    }
    encoded = encode_blueprint(blueprint)
    verify_blueprint_structure(encoded, prototype_specs=compiler_prototype_specs())
    return make_fixture(
        case="scenario_discovery",
        run_id=run_id,
        engine_version=engine_version,
        blueprint=encoded,
        ports=(),
        driven_ports=(),
        schedule=(),
        record_rows=record_rows,
        deadline_ticks=deadline_ticks,
    )
