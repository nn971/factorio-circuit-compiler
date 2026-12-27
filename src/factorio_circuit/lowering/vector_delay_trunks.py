"""Shared exact-delay trunks for production Level vector lowering.

Validity-aware Level alignment removes phase padding when a logical Level token is already certified
at a later physical phase. When exact transport is still required, multiple consumers of the same
vector should nevertheless share one delay prefix, just as scalar exact transport reuses its private
prefix cache.
"""

from __future__ import annotations

from factorio_circuit.analysis.latency import FACTORIO_LATENCY
from factorio_circuit.analysis.state_timing import StateTimingPlan
from factorio_circuit.ir.abstract_physical import (
    ArithmeticCombinator,
    Connector,
    DeciderCombinator,
    Endpoint,
    Operand,
)
from factorio_circuit.ir.semantic import CircuitModule
from factorio_circuit.lowering.ir_to_abstract_physical import RealizedVector
from factorio_circuit.lowering.level_alignment import LevelAlignmentLowerer
from factorio_circuit.target.factorio.signals import SIGNAL_EVERYTHING


class SharedVectorDelayLowerer(LevelAlignmentLowerer):
    """Level lowerer with memoized prefixes for exact vector transport."""

    def __init__(
        self,
        module: CircuitModule,
        *,
        enable_packing: bool,
        state_timing: StateTimingPlan | None = None,
    ) -> None:
        super().__init__(
            module,
            enable_packing=enable_packing,
            state_timing=state_timing,
        )
        self.vector_delay_cache: dict[tuple[int, int], RealizedVector] = {}

    def exact_delay_vector_to(
        self,
        value: RealizedVector,
        target_phase: int,
    ) -> RealizedVector:
        """Transport one exact vector token while sharing every already-built prefix."""

        if value.phase > target_phase:
            raise ValueError("cannot delay vector backwards in time")
        if value.phase == target_phase:
            return value

        window = self._vector_window(value)
        result = self._exact_vector_delay_to(value, target_phase)
        if window is not None:
            self._remember_vector(
                result,
                self._window_after_exact_alignment(window, value.phase, target_phase),
            )
        return result

    def _exact_vector_delay_to(
        self,
        value: RealizedVector,
        target_phase: int,
    ) -> RealizedVector:
        """Emit exact vector transport, sharing only prefixes of the same physical token."""

        current = value
        latency = FACTORIO_LATENCY.operation_latency("vector_binary", "delay")
        while current.phase < target_phase:
            next_phase = current.phase + latency
            key = (current.net, next_phase)
            cached = self.vector_delay_cache.get(key)
            if cached is not None:
                current = cached
                continue

            source = self.net_builders[current.net]
            entity = ArithmeticCombinator(
                id=self._take_entity_id(),
                operation="+",
                left=Operand(each=True, nets=(current.net,)),
                right=Operand(constant=0),
                output_each=True,
                description="vector phase alignment delay",
            )
            self.circuit.entities.append(entity)
            self._attach(current.net, Endpoint(entity.id, Connector.INPUT))
            output_net = self._new_net(
                source.signals,
                Endpoint(entity.id, Connector.OUTPUT),
                label="vector phase alignment delay",
                fixed_signals=source.fixed_signals,
                carries_dynamic_vector=source.carries_dynamic_vector,
            )
            current = RealizedVector(output_net, next_phase)
            self.vector_delay_cache[key] = current
        return current

    def compact_periodic_writes(self) -> None:
        """Replace private delay tails after all consumers, including outputs, are known.

        If a gate consumes data at T + kP, capture its prefix at T - h + kP.
        A one-tick decider and feedback preserve that value through T - h + (k+1)P,
        inclusive. Only the existing startup-guarded write gate may see this net.
        """
        if not self._periodic_writes:
            return
        parents = {out.net: src for (src, _), out in self.vector_delay_cache.items()}
        removed: set[int] = set()
        for register, source in self._periodic_writes:
            timing = self.state_timing.for_register(register)
            # Walk backward only over single-consumer identity delays. Leave an
            # isolated prefix output to keep the clock off upstream data wires.
            tail: list[int] = []
            net = source.net
            while net in parents and len(tail) <= timing.period:
                endpoints = self.net_builders[net].endpoints
                if (
                    len(endpoints) != 2
                    or endpoints[0].connector != Connector.OUTPUT
                    or endpoints[1].connector != Connector.INPUT
                ):
                    break
                tail.append(net)
                net = parents[net]
            if len(tail) < 4:
                continue
            prefix = tail.pop()
            phase = timing.transition_input_phase - len(tail)
            if phase < 0:
                continue
            clock, clock_net = self._clock_condition(register, phase + 1, equal=True)
            # Reuse the terminal net so its gate, signal metadata and isolation
            # constraints are unchanged. All internal delay nets are private.
            memory = self.net_builders[source.net]
            memory.label = "periodic vector snapshot"
            for index, output in enumerate(tail):
                builder = self.net_builders[output]
                producer = builder.endpoints[0]
                removed.add(producer.entity)
                if index == 0:
                    builder.endpoints.remove(producer)
                else:
                    del self.net_builders[output]
            prefix_net = self.net_builders[prefix]
            prefix_net.endpoints.pop()  # Disconnect the first replaced delay.
            for data, comparator, action in (
                (prefix, "==", "capture"),
                (source.net, "!=", "retain"),
            ):
                entity = DeciderCombinator(
                    id=self._take_entity_id(),
                    comparator=comparator,
                    left=clock.left,
                    right=clock.right,
                    output_signal=SIGNAL_EVERYTHING,
                    output_copy_count_from_input=True,
                    copy_count_nets=(data,),
                    description=f"periodic vector snapshot: {action}",
                )
                self.circuit.entities.append(entity)
                self._attach(data, Endpoint(entity.id, Connector.INPUT))
                self._attach(clock_net, Endpoint(entity.id, Connector.INPUT))
                self._attach(source.net, Endpoint(entity.id, Connector.OUTPUT))
                self._add_net_conflict(data, clock_net, "snapshot data/clock isolation")
        if removed:
            self.vector_delay_cache.clear()
            self._periodic_writes.clear()
            self.circuit.entities = [e for e in self.circuit.entities if e.id not in removed]


__all__ = ["SharedVectorDelayLowerer"]
