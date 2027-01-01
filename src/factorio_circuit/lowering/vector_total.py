"""Lower whole-vector-to-scalar totals onto one Each-plus-zero arithmetic combinator."""

from __future__ import annotations

from typing import Any

from factorio_circuit.analysis.latency import FACTORIO_LATENCY
from factorio_circuit.ir.abstract_physical import (
    ArithmeticCombinator,
    Connector,
    Endpoint,
    Operand,
)
from factorio_circuit.ir.semantic import VectorTotal
from factorio_circuit.lowering.ir_to_abstract_physical import RealizedValue


def realize_vector_total(lowerer: Any, value: VectorTotal) -> RealizedValue:
    """Sum every present vector lane into one fresh fixed scalar signal."""

    vector = lowerer.realize_vector(value.vector)
    phase = vector.phase
    schedule = getattr(lowerer, "_operation_input_phase", None)
    if schedule is not None:
        phase = schedule(value, "vector_total", "+", phase)
    vector = lowerer.delay_vector_to(vector, phase)

    signal = lowerer._new_signal("runtime vector total")
    entity = ArithmeticCombinator(
        id=lowerer._take_entity_id(),
        operation="+",
        left=Operand(each=True, nets=(vector.net,)),
        right=Operand(constant=0),
        output_each=False,
        output_signal=signal,
        description="runtime vector total",
    )
    lowerer.circuit.entities.append(entity)
    lowerer._attach(vector.net, Endpoint(entity.id, Connector.INPUT))
    net = lowerer._new_net(
        (signal,), Endpoint(entity.id, Connector.OUTPUT), label="runtime vector total"
    )
    return RealizedValue(
        signal,
        net,
        phase + FACTORIO_LATENCY.operation_latency("vector_total", "+"),
    )
