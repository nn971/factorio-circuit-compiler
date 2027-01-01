"""Regression coverage for lane isolation of wildcard scalar select mux arms."""

import pytest

from factorio_circuit import Circuit, compile_circuit
from factorio_circuit.simulate.compare import assert_same_stream


def _sampled_select() -> Circuit:
    """A select whose sampled arms alias the compare operand nets at the same phase.

    ``sample()`` advances the logical phase without creating a new net.  Both arms therefore
    remain usable by an ``each`` decider mux while their nets are already coalesced into the
    compare inputs; the mux must not read the other signal's lane into the selected output.
    """

    circuit = Circuit("sampled_scalar_select")
    left = circuit.input("left")
    right = circuit.input("right")
    circuit.step(1)
    later_left = left.sample()
    later_right = right.sample()
    circuit.output("value", (left <= right).select(later_left, later_right))
    return circuit


@pytest.mark.parametrize("optimize", [False, True])
def test_select_arms_do_not_sum_coalesced_compare_lanes(optimize: bool) -> None:
    result = compile_circuit(_sampled_select(), optimize=optimize)

    assert_same_stream(
        result.semantic_ir,
        result.physical_circuit,
        [
            {"left": 3, "right": 5},
            {"left": 5, "right": 3},
            {"left": 7, "right": 7},
            {"left": 0, "right": 0},
            {"left": -2, "right": 4},
        ],
    )
