"""Validity-aware Level lowering for synchronous settling regions.

The semantic Level IR is clocked by logical occurrences, while Factorio combinators evaluate every
physical tick. A state value held between two clock boundaries therefore does not need to be copied
through identity combinators merely because a consumer is scheduled later in the same interval.

This module implements that fact as a local proof carried by each realized value. A validity window
``[start, end)`` means that the physical net is guaranteed to represent the same logical token for
every tick in that interval. Constants have an unbounded window, state reads are valid for one full
clock period, and raw external Level samples are conservatively valid only at their sampling tick.
Combinational operations intersect the windows of their operands after normal phase selection.

``delay_to`` may therefore reuse a net directly when the requested phase is already inside its
validity window. If the proof is absent, or the token has expired, lowering falls back to the exact
one-tick delay chain used previously. This makes the optimization correctness-preserving for
arbitrary Level circuits while eliminating phase padding inside the common synchronous feedback-cut
case. Intentional temporal delays such as periodic-clock startup are forced through the exact path.

Level outputs are treated as semantic observation boundaries. Their default HOLD contract is free
when the realized value is already certified for a complete occurrence interval; otherwise a compact
periodic capture/feedback cell holds the coherent output while the next occurrence settles.
"""

from __future__ import annotations

from dataclasses import dataclass

from factorio_circuit.analysis.latency import FACTORIO_LATENCY
from factorio_circuit.analysis.state_timing import ClockDomainTiming, StateTimingPlan
from factorio_circuit.ir.abstract_physical import (
    Connector,
    DeciderCombinator,
    DeciderCondition,
    Endpoint,
)
from factorio_circuit.ir.output import OutputMaterializationPolicy, output_materializations
from factorio_circuit.ir.physical import SignalId
from factorio_circuit.ir.semantic import (
    BinaryOp,
    CircuitModule,
    Compare,
    Constant,
    Flow,
    FlowInput,
    FlowInputSample,
    FlowVectorInput,
    FlowVectorInputSample,
    Input,
    InputSample,
    Select,
    Value,
    VectorBinaryOp,
    VectorConstant,
    VectorFilter,
    VectorInput,
    VectorInputSample,
    VectorScalarFilter,
    VectorScalarOp,
    VectorSelect,
    VectorSignal,
    VectorTotal,
    VectorValue,
)
from factorio_circuit.ir.state import VectorRegisterRead
from factorio_circuit.lowering.ir_to_abstract_physical import RealizedValue, RealizedVector
from factorio_circuit.lowering.open_vector import VectorLowerer
from factorio_circuit.target.factorio.signals import SIGNAL_EVERYTHING


@dataclass(frozen=True, slots=True)
class ValidityWindow:
    """Ticks on which one physical representation is the same logical Level token."""

    start: int
    end: int | None

    def __post_init__(self) -> None:
        if self.end is not None and self.end <= self.start:
            raise ValueError("finite validity window must be nonempty")

    @property
    def span(self) -> int | None:
        return None if self.end is None else self.end - self.start

    def contains(self, phase: int) -> bool:
        return phase >= self.start and (self.end is None or phase < self.end)

    def from_phase(self, phase: int) -> ValidityWindow:
        if not self.contains(phase):
            raise ValueError("phase lies outside validity window")
        return ValidityWindow(phase, self.end)

    def shift(self, ticks: int) -> ValidityWindow:
        if ticks < 0:
            raise ValueError("validity windows cannot be shifted backwards")
        return ValidityWindow(
            self.start + ticks,
            None if self.end is None else self.end + ticks,
        )

    def intersect(self, other: ValidityWindow) -> ValidityWindow | None:
        start = max(self.start, other.start)
        if self.end is None:
            end = other.end
        elif other.end is None:
            end = self.end
        else:
            end = min(self.end, other.end)
        if end is not None and end <= start:
            return None
        return ValidityWindow(start, end)


def _end_from_span(start: int, span: int | None) -> int | None:
    return None if span is None else start + span


class SettlingVectorLowerer(VectorLowerer):
    """Production Level lowerer that reuses already-valid values instead of padding phases."""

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
        self._scalar_validity: dict[tuple[int, object, int], ValidityWindow] = {}
        self._vector_validity: dict[tuple[int, int], ValidityWindow] = {}
        self._force_exact_alignment = False

    @staticmethod
    def _scalar_key(value: RealizedValue) -> tuple[int, object, int]:
        return (value.net, value.signal, value.phase)

    @staticmethod
    def _vector_key(value: RealizedVector) -> tuple[int, int]:
        return (value.net, value.phase)

    def _remember_scalar(self, value: RealizedValue, window: ValidityWindow) -> None:
        key = self._scalar_key(value)
        existing = self._scalar_validity.get(key)
        if existing is None:
            self._scalar_validity[key] = window
            return
        overlap = existing.intersect(window)
        if overlap is None:
            # The same physical lane/phase reached through two semantic aliases is useful only for
            # ticks proved by both aliases. No common tick means we must stop using persistence
            # information for this key rather than make an unsafe choice later.
            self._scalar_validity.pop(key, None)
        else:
            self._scalar_validity[key] = overlap

    def _remember_vector(self, value: RealizedVector, window: ValidityWindow) -> None:
        key = self._vector_key(value)
        existing = self._vector_validity.get(key)
        if existing is None:
            self._vector_validity[key] = window
            return
        overlap = existing.intersect(window)
        if overlap is None:
            self._vector_validity.pop(key, None)
        else:
            self._vector_validity[key] = overlap

    def _scalar_window(self, value: RealizedValue) -> ValidityWindow | None:
        return self._scalar_validity.get(self._scalar_key(value))

    def _vector_window(self, value: RealizedVector) -> ValidityWindow | None:
        return self._vector_validity.get(self._vector_key(value))

    @staticmethod
    def _point_window(phase: int) -> ValidityWindow:
        return ValidityWindow(phase, phase + 1)

    def _window_after_exact_alignment(
        self,
        window: ValidityWindow,
        source_phase: int,
        target_phase: int,
    ) -> ValidityWindow:
        """Window produced by the legacy exact delay from ``source_phase`` to ``target_phase``."""

        if target_phase < source_phase:
            raise ValueError("cannot align a value backwards")
        shifted = window.shift(target_phase - source_phase)
        if not shifted.contains(target_phase):  # pragma: no cover - start invariant
            raise AssertionError("exact delay failed to transport the certified source tick")
        return shifted.from_phase(target_phase)

    def _aligned_scalar_window(self, value: RealizedValue, target_phase: int) -> ValidityWindow:
        window = self._scalar_window(value)
        if window is None:
            return self._point_window(target_phase)
        if window.contains(target_phase):
            return window.from_phase(target_phase)
        return self._window_after_exact_alignment(window, value.phase, target_phase)

    def _aligned_vector_window(self, value: RealizedVector, target_phase: int) -> ValidityWindow:
        window = self._vector_window(value)
        if window is None:
            return self._point_window(target_phase)
        if window.contains(target_phase):
            return window.from_phase(target_phase)
        return self._window_after_exact_alignment(window, value.phase, target_phase)

    @staticmethod
    def _combined_span(windows: tuple[ValidityWindow, ...]) -> int | None:
        if not windows:
            return None
        finite = [window.span for window in windows if window.span is not None]
        return None if not finite else min(finite)

    def _scalar_child(self, value: object) -> RealizedValue | None:
        if isinstance(value, Constant):
            return None
        result = self.memo.get(id(value))
        return result if isinstance(result, RealizedValue) else None

    def _vector_child(self, value: object) -> RealizedVector | None:
        if isinstance(value, VectorConstant):
            return None
        result = self.vector_memo.get(id(value))
        return result if isinstance(result, RealizedVector) else None

    def _scalar_operation_window(
        self,
        result: RealizedValue,
        children: tuple[object, ...],
        *,
        target_phase: int | None = None,
    ) -> ValidityWindow:
        realized = tuple(
            child for item in children if (child := self._scalar_child(item)) is not None
        )
        target = (
            max((child.phase for child in realized), default=0)
            if target_phase is None
            else target_phase
        )
        windows = tuple(self._aligned_scalar_window(child, target) for child in realized)
        span = self._combined_span(windows)
        return ValidityWindow(result.phase, _end_from_span(result.phase, span))

    def _record_scalar_semantics(self, semantic: Value, result: RealizedValue) -> None:
        if isinstance(semantic, Constant):
            window = ValidityWindow(result.phase, None)
        elif isinstance(semantic, (Input, FlowInput, InputSample, FlowInputSample)):
            window = self._point_window(result.phase)
        elif isinstance(semantic, VectorSignal):
            source = self.vector_memo.get(id(semantic.vector))
            source_window = (
                self._vector_window(source) if isinstance(source, RealizedVector) else None
            )
            if source_window is None or not source_window.contains(result.phase):
                window = self._point_window(result.phase)
            else:
                window = source_window.from_phase(result.phase)
        elif isinstance(semantic, VectorTotal):
            source = self._vector_child(semantic.vector)
            if source is None:
                window = (
                    ValidityWindow(result.phase, None)
                    if isinstance(semantic.vector, VectorConstant)
                    else self._point_window(result.phase)
                )
            else:
                target = result.phase - FACTORIO_LATENCY.operation_latency("vector_total", "+")
                span = self._combined_span((self._aligned_vector_window(source, target),))
                window = ValidityWindow(result.phase, _end_from_span(result.phase, span))
        elif isinstance(semantic, BinaryOp):
            target = result.phase - FACTORIO_LATENCY.operation_latency("scalar_binary", semantic.op)
            window = self._scalar_operation_window(
                result,
                (semantic.left, semantic.right),
                target_phase=target,
            )
        elif isinstance(semantic, Compare):
            target = result.phase - FACTORIO_LATENCY.operation_latency("compare", semantic.op)
            window = self._scalar_operation_window(
                result,
                (semantic.left, semantic.right),
                target_phase=target,
            )
        elif isinstance(semantic, Select):
            # Generic select lowering may be a one-stage mux or a three-stage arithmetic fallback.
            # Both align semantic children at their maximum pre-select phase. Packed direct-compare
            # selects can skip the materialized condition; using the later semantic condition phase
            # is conservative for validity and never enables an otherwise-unproved reuse.
            window = self._scalar_operation_window(
                result,
                (semantic.condition, semantic.when_true, semantic.when_false),
            )
        else:
            window = self._point_window(result.phase)
        self._remember_scalar(result, window)

    def _record_vector_semantics(self, semantic: VectorValue, result: RealizedVector) -> None:
        if isinstance(semantic, VectorConstant):
            window = ValidityWindow(result.phase, None)
        elif isinstance(
            semantic,
            (VectorInput, FlowVectorInput, VectorInputSample, FlowVectorInputSample),
        ):
            window = self._point_window(result.phase)
        elif isinstance(semantic, VectorRegisterRead):
            timing = self.state_timing.for_read(semantic)
            register_timing = self.state_timing.for_register(semantic.register)
            window = ValidityWindow(
                timing.physical_phase,
                timing.physical_phase + register_timing.period,
            )
        elif isinstance(semantic, VectorBinaryOp):
            left = self._vector_child(semantic.left)
            right = self._vector_child(semantic.right)
            realized = tuple(item for item in (left, right) if item is not None)
            target = result.phase - FACTORIO_LATENCY.operation_latency("vector_binary", semantic.op)
            vector_windows = tuple(self._aligned_vector_window(item, target) for item in realized)
            span = self._combined_span(vector_windows)
            window = ValidityWindow(result.phase, _end_from_span(result.phase, span))
        elif isinstance(semantic, VectorScalarOp):
            vector = self._vector_child(semantic.vector)
            scalar = self._scalar_child(semantic.scalar)
            target = result.phase - FACTORIO_LATENCY.operation_latency("vector_scalar", semantic.op)
            operand_windows: list[ValidityWindow] = []
            if vector is not None:
                operand_windows.append(self._aligned_vector_window(vector, target))
            if scalar is not None:
                operand_windows.append(self._aligned_scalar_window(scalar, target))
            span = self._combined_span(tuple(operand_windows))
            window = ValidityWindow(result.phase, _end_from_span(result.phase, span))
        elif isinstance(semantic, VectorScalarFilter):
            vector = self._vector_child(semantic.vector)
            scalar = self._scalar_child(semantic.scalar)
            target = result.phase - FACTORIO_LATENCY.operation_latency("vector_filter", semantic.op)
            filter_windows: list[ValidityWindow] = []
            if vector is not None:
                filter_windows.append(self._aligned_vector_window(vector, target))
            elif isinstance(semantic.vector, VectorConstant):
                filter_windows.append(ValidityWindow(target, None))
            if scalar is not None:
                filter_windows.append(self._aligned_scalar_window(scalar, target))
            span = self._combined_span(tuple(filter_windows))
            window = ValidityWindow(result.phase, _end_from_span(result.phase, span))
        elif isinstance(semantic, (VectorFilter, VectorSelect)):
            source = self._vector_child(semantic.vector)
            source_window = self._vector_window(source) if source is not None else None
            if source_window is None:
                if isinstance(semantic.vector, VectorConstant):
                    window = ValidityWindow(result.phase, None)
                else:
                    window = self._point_window(result.phase)
            else:
                window = ValidityWindow(
                    result.phase,
                    _end_from_span(result.phase, source_window.span),
                )
        else:
            window = self._point_window(result.phase)
        self._remember_vector(result, window)

    def _create_input_markers(self) -> None:
        super()._create_input_markers()
        for source in self.module.inputs:
            scalar_value = self.memo.get(id(source))
            if isinstance(scalar_value, RealizedValue):
                self._remember_scalar(scalar_value, self._point_window(scalar_value.phase))
        for vector_source in self.module.vector_inputs:
            vector_value = self.vector_memo.get(id(vector_source))
            if isinstance(vector_value, RealizedVector):
                self._remember_vector(vector_value, self._point_window(vector_value.phase))

    def _reserve_state_outputs(self) -> None:
        super()._reserve_state_outputs()
        for register in self.module.state_registers:
            value = self.state_outputs.get(register.name)
            if value is None:
                continue
            timing = self.state_timing.for_register(register)
            self._remember_vector(
                value,
                ValidityWindow(value.phase, value.phase + timing.period),
            )

    def realize(self, value: Value) -> RealizedValue:
        result = super().realize(value)
        self._record_scalar_semantics(value, result)
        return result

    def realize_vector(self, value: VectorValue) -> RealizedVector:
        result = super().realize_vector(value)
        self._record_vector_semantics(value, result)
        return result

    def _emit_binary_from_operands(
        self,
        operation: str,
        left: RealizedValue | int,
        right: RealizedValue | int,
        *,
        description: str | None = None,
    ) -> RealizedValue:
        target = max(
            (item.phase for item in (left, right) if isinstance(item, RealizedValue)),
            default=0,
        )
        windows: list[ValidityWindow] = []
        if isinstance(left, RealizedValue):
            windows.append(self._aligned_scalar_window(left, target))
        if isinstance(right, RealizedValue):
            windows.append(self._aligned_scalar_window(right, target))

        result = super()._emit_binary_from_operands(
            operation,
            left,
            right,
            description=description,
        )
        span = self._combined_span(tuple(windows))
        self._remember_scalar(
            result,
            ValidityWindow(result.phase, _end_from_span(result.phase, span)),
        )
        return result

    def delay_to(self, value: RealizedValue, target_phase: int) -> RealizedValue:
        if value.phase > target_phase:
            raise ValueError("cannot delay backwards in time")
        if value.phase == target_phase:
            return value

        window = self._scalar_window(value)
        if not self._force_exact_alignment and window is not None and window.contains(target_phase):
            result = RealizedValue(
                signal=value.signal,
                net=value.net,
                phase=target_phase,
                clean_single_lane=value.clean_single_lane,
            )
            self._remember_scalar(result, window.from_phase(target_phase))
            return result

        result = super().delay_to(value, target_phase)
        if window is not None:
            self._remember_scalar(
                result,
                self._window_after_exact_alignment(window, value.phase, target_phase),
            )
        return result

    def delay_vector_to(self, value: RealizedVector, target_phase: int) -> RealizedVector:
        if value.phase > target_phase:
            raise ValueError("cannot delay vector backwards in time")
        if value.phase == target_phase:
            return value

        window = self._vector_window(value)
        if not self._force_exact_alignment and window is not None and window.contains(target_phase):
            result = RealizedVector(value.net, target_phase)
            self._remember_vector(result, window.from_phase(target_phase))
            return result

        result = super().delay_vector_to(value, target_phase)
        if window is not None:
            self._remember_vector(
                result,
                self._window_after_exact_alignment(window, value.phase, target_phase),
            )
        return result

    def _startup_ready(self, target_phase: int) -> RealizedValue:
        """Preserve startup as a real temporal delay rather than a Level-validity reuse."""

        previous = self._force_exact_alignment
        self._force_exact_alignment = True
        try:
            return super()._startup_ready(target_phase)
        finally:
            self._force_exact_alignment = previous

    def _output_domain(self, semantic: object) -> ClockDomainTiming | None:
        flow = getattr(semantic, "flow", None)
        if not isinstance(flow, Flow):
            return None
        matches = tuple(
            domain for domain in self.state_timing.domains if domain.clock_id == flow.clock.clock_id
        )
        if len(matches) > 1:  # pragma: no cover - StateTimingPlan invariant
            raise AssertionError("one structural clock mapped to multiple physical domains")
        return matches[0] if matches else None

    def _naturally_holds(
        self,
        realized: RealizedValue | RealizedVector,
        period: int,
    ) -> bool:
        window = (
            self._scalar_window(realized)
            if isinstance(realized, RealizedValue)
            else self._vector_window(realized)
        )
        if window is None or not window.contains(realized.phase):
            return False
        return window.end is None or window.end >= realized.phase + period

    def _periodic_hold_controls(
        self,
        domain: ClockDomainTiming,
        payload_phase: int,
    ) -> tuple[DeciderCondition, DeciderCondition, RealizedValue, int]:
        """Return equal/not-equal clock tests and startup-ready level at the payload input tick."""

        if not domain.registers:
            raise ValueError("periodic output HOLD requires a state-backed clock domain")
        representative = domain.registers[0]
        output_phase = payload_phase + FACTORIO_LATENCY.state_transition_latency("capture")
        clock_equal, clock_net = self._clock_condition(
            representative,
            output_phase,
            equal=True,
        )
        clock_not_equal, _ = self._clock_condition(
            representative,
            output_phase,
            equal=False,
        )
        ready = self._startup_ready(output_phase)
        return clock_equal, clock_not_equal, ready, clock_net

    def _hold_scalar_output(
        self,
        payload: RealizedValue,
        domain: ClockDomainTiming,
    ) -> RealizedValue:
        clock_equal, clock_not_equal, ready, clock_net = self._periodic_hold_controls(
            domain,
            payload.phase,
        )
        ready_true = self._boolean_condition(ready, nonzero=True)

        update = DeciderCombinator(
            id=self._take_entity_id(),
            comparator=clock_equal.comparator,
            left=clock_equal.left,
            right=clock_equal.right,
            output_signal=payload.signal,
            output_copy_count_from_input=True,
            copy_count_nets=(payload.net,),
            additional_conditions=(ready_true,),
            description="Level HOLD: capture scalar output at logical boundary",
        )
        self.circuit.entities.append(update)
        update_input = Endpoint(update.id, Connector.INPUT)
        for net in dict.fromkeys((payload.net, clock_net, ready.net)):
            self._attach(net, update_input)
        self._add_net_conflict(
            payload.net,
            clock_net,
            "Level HOLD scalar payload and clock must use separate wire networks",
        )
        self._add_net_conflict(
            payload.net,
            ready.net,
            "Level HOLD scalar payload and startup guard must use separate wire networks",
        )

        if isinstance(payload.signal, int):
            signals: tuple[int, ...] = (payload.signal,)
            fixed_signals: tuple[SignalId, ...] = ()
        else:
            signals = ()
            fixed_signals = (payload.signal,)
        memory_net = self._new_net(
            signals,
            Endpoint(update.id, Connector.OUTPUT),
            label="Level HOLD scalar output memory",
            fixed_signals=fixed_signals,
        )

        feedback = DeciderCombinator(
            id=self._take_entity_id(),
            comparator=ready_true.comparator,
            left=ready_true.left,
            right=ready_true.right,
            output_signal=payload.signal,
            output_copy_count_from_input=True,
            copy_count_nets=(memory_net,),
            additional_conditions=(clock_not_equal,),
            description="Level HOLD: retain scalar output between logical boundaries",
        )
        self.circuit.entities.append(feedback)
        feedback_input = Endpoint(feedback.id, Connector.INPUT)
        for net in dict.fromkeys((memory_net, clock_net, ready.net)):
            self._attach(net, feedback_input)
        self._attach(memory_net, Endpoint(feedback.id, Connector.OUTPUT))
        self._add_net_conflict(
            memory_net,
            clock_net,
            "Level HOLD scalar memory and clock must use separate wire networks",
        )
        self._add_net_conflict(
            memory_net,
            ready.net,
            "Level HOLD scalar memory and startup guard must use separate wire networks",
        )

        result = RealizedValue(
            payload.signal,
            memory_net,
            payload.phase + FACTORIO_LATENCY.state_transition_latency("capture"),
            payload.clean_single_lane,
        )
        self._remember_scalar(
            result,
            ValidityWindow(result.phase, result.phase + domain.period),
        )
        return result

    def _hold_vector_output(
        self,
        payload: RealizedVector,
        domain: ClockDomainTiming,
    ) -> RealizedVector:
        clock_equal, clock_not_equal, ready, clock_net = self._periodic_hold_controls(
            domain,
            payload.phase,
        )
        ready_true = self._boolean_condition(ready, nonzero=True)
        source = self.net_builders[payload.net]

        update = DeciderCombinator(
            id=self._take_entity_id(),
            comparator=clock_equal.comparator,
            left=clock_equal.left,
            right=clock_equal.right,
            output_signal=SIGNAL_EVERYTHING,
            output_copy_count_from_input=True,
            copy_count_nets=(payload.net,),
            additional_conditions=(ready_true,),
            description="Level HOLD: capture vector output at logical boundary",
        )
        self.circuit.entities.append(update)
        update_input = Endpoint(update.id, Connector.INPUT)
        for net in dict.fromkeys((payload.net, clock_net, ready.net)):
            self._attach(net, update_input)
        self._add_net_conflict(
            payload.net,
            clock_net,
            "Level HOLD vector payload and clock must use separate wire networks",
        )
        self._add_net_conflict(
            payload.net,
            ready.net,
            "Level HOLD vector payload and startup guard must use separate wire networks",
        )

        memory_net = self._new_net(
            source.signals,
            Endpoint(update.id, Connector.OUTPUT),
            label="Level HOLD vector output memory",
            fixed_signals=source.fixed_signals,
            carries_dynamic_vector=source.carries_dynamic_vector,
        )
        feedback = DeciderCombinator(
            id=self._take_entity_id(),
            comparator=ready_true.comparator,
            left=ready_true.left,
            right=ready_true.right,
            output_signal=SIGNAL_EVERYTHING,
            output_copy_count_from_input=True,
            copy_count_nets=(memory_net,),
            additional_conditions=(clock_not_equal,),
            description="Level HOLD: retain vector output between logical boundaries",
        )
        self.circuit.entities.append(feedback)
        feedback_input = Endpoint(feedback.id, Connector.INPUT)
        for net in dict.fromkeys((memory_net, clock_net, ready.net)):
            self._attach(net, feedback_input)
        self._attach(memory_net, Endpoint(feedback.id, Connector.OUTPUT))
        self._add_net_conflict(
            memory_net,
            clock_net,
            "Level HOLD vector memory and clock must use separate wire networks",
        )
        self._add_net_conflict(
            memory_net,
            ready.net,
            "Level HOLD vector memory and startup guard must use separate wire networks",
        )

        result = RealizedVector(
            memory_net,
            payload.phase + FACTORIO_LATENCY.state_transition_latency("capture"),
        )
        self._remember_vector(
            result,
            ValidityWindow(result.phase, result.phase + domain.period),
        )
        return result

    def _create_output_markers(
        self,
        outputs: list[RealizedValue | RealizedVector],
    ) -> None:
        contracts = output_materializations(self.module.output)
        materialized: list[RealizedValue | RealizedVector] = []
        for semantic, realized, contract in zip(
            self.module.output.values,
            outputs,
            contracts,
            strict=True,
        ):
            domain = self._output_domain(semantic)
            if (
                contract.policy is OutputMaterializationPolicy.HOLD
                and domain is not None
                and domain.period > 1
                and not self._naturally_holds(realized, domain.period)
            ):
                realized = (
                    self._hold_scalar_output(realized, domain)
                    if isinstance(realized, RealizedValue)
                    else self._hold_vector_output(realized, domain)
                )
            materialized.append(realized)
        super()._create_output_markers(materialized)
