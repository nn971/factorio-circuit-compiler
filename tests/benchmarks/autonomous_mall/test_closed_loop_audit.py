"""Independent closed-loop offer protocol and policy-window audit tests."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace

import pytest

from benchmarks.autonomous_mall.closed_loop_production import (
    ClosedLoopOffer,
    audit_closed_loop_policy,
    derive_closed_loop_offers,
)
from benchmarks.autonomous_mall.controller import build_catalogue_metadata
from benchmarks.autonomous_mall.recipe_graph import ItemRecipe, RecipeCatalog
from tools.factorio_test.fixture import PortBinding, SignalRef
from tools.factorio_test.records import TraceRow

WIDGET_KEY = "recipe:widget-maker:normal"
WIDGET_ITEM_KEY = "item:widget:normal"
ORE_ITEM_KEY = "item:ore:normal"


def _port(
    name: str,
    direction: str,
    signal: str | None = None,
) -> PortBinding:
    return PortBinding(
        name,
        direction,
        1,
        1,
        "red",
        None if signal is None else SignalRef("virtual", signal),
    )


def _observation(values: Mapping[str, int]):
    return {
        "connected": True,
        "signals": [{"key": key, "count": count} for key, count in sorted(values.items()) if count],
    }


def _scalar(value: int, signal: str = "signal-A") -> dict[str, object]:
    return _observation({f"virtual:{signal}:normal": value} if value else {})


def _recipe_map(**values: int) -> dict[str, int]:
    return {f"recipe:{name}:normal": count for name, count in values.items() if count}


def _item_map(**values: int) -> dict[str, int]:
    return {f"item:{name}:normal": count for name, count in values.items() if count}


def _metadata():
    catalog = RecipeCatalog([ItemRecipe("widget-maker", "widget", 1, {"ore": 1})])
    return build_catalogue_metadata(
        catalog,
        raw_items={"ore"},
        worker_count=1,
        max_batch_crafts=8,
    )


def _blueprint():
    return SimpleNamespace(
        worker_count=1,
        metadata=_metadata(),
        max_batch_crafts=8,
    )


def _protocol_ports() -> dict[str, PortBinding]:
    return {
        "valid": _port("valid", "output", "signal-A"),
        "request": _port("request", "output", "signal-A"),
        "offer": _port("offer", "output"),
        "accepted_0": _port("accepted_0", "output", "signal-G"),
    }


def _protocol_row(
    index: int,
    *,
    request: int = 0,
    valid: int = 0,
    offer: Mapping[str, int] | None = None,
    accepted: int = 0,
) -> TraceRow:
    return TraceRow(
        index,
        100 + index,
        {
            "outputs": {
                "valid": _scalar(valid),
                "request": _scalar(request),
                "offer": _observation(offer or {}),
                "accepted_0": _scalar(accepted, "signal-G"),
            }
        },
    )


def _one_offer_rows() -> list[TraceRow]:
    payload = {WIDGET_KEY: 3}
    return [
        _protocol_row(0, offer=payload),
        _protocol_row(1, request=1, valid=1, offer=payload),
        _protocol_row(2, request=1, valid=1, offer=payload, accepted=1),
        _protocol_row(3),
    ]


def test_derive_closed_loop_offers_pairs_transactions_with_worker_receipts() -> None:
    records, offers = derive_closed_loop_offers(
        _one_offer_rows(),
        _protocol_ports(),
        _blueprint(),
    )

    assert offers == ({WIDGET_KEY: 3},)
    assert len(records) == 1
    record = records[0]
    assert record.index == 1
    assert record.recipe == "widget-maker"
    assert record.crafts == 3
    assert record.worker == 0
    assert record.transaction_row == 1
    assert record.transaction_tick == 101
    assert record.receipt_row == 2
    assert record.receipt_tick == 102


def test_derive_closed_loop_offers_rejects_payload_change_after_valid() -> None:
    rows = _one_offer_rows()
    rows[1] = _protocol_row(1, request=1, valid=1, offer={WIDGET_KEY: 2})

    with pytest.raises(AssertionError, match="offer payload was not stable before valid"):
        derive_closed_loop_offers(rows, _protocol_ports(), _blueprint())


def test_derive_closed_loop_offers_rejects_receipt_without_held_handshake() -> None:
    rows = _one_offer_rows()
    rows[2] = _protocol_row(2, offer={WIDGET_KEY: 3}, accepted=1)

    with pytest.raises(AssertionError, match="without request/valid held"):
        derive_closed_loop_offers(rows, _protocol_ports(), _blueprint())


def test_derive_closed_loop_offers_rejects_ambiguous_multi_lane_offer() -> None:
    rows = _one_offer_rows()
    payload = {WIDGET_KEY: 1, "recipe:other:normal": 1}
    rows[0] = _protocol_row(0, offer=payload)
    rows[1] = _protocol_row(1, request=1, valid=1, offer=payload)
    rows[2] = _protocol_row(2, request=1, valid=1, offer=payload, accepted=1)
    rows[3] = _protocol_row(3)

    with pytest.raises(AssertionError, match="exactly one recipe lane"):
        derive_closed_loop_offers(rows, _protocol_ports(), _blueprint())


def _audit_ports() -> dict[str, PortBinding]:
    return {
        "target": _port("target", "input"),
        "stock": _port("stock", "output"),
        "finished_total": _port("finished_total", "output"),
        "ready_0": _port("ready_0", "output", "signal-A"),
        "accepted": _port("accepted", "output", "signal-A"),
        "accepted_0": _port("accepted_0", "output", "signal-G"),
        "robots": _port("robots", "output"),
        "finished_valid": _port("finished_valid", "output", "signal-A"),
    }


def _audit_row(
    index: int,
    *,
    stock: Mapping[str, int],
    target: Mapping[str, int],
    finished: Mapping[str, int] | None = None,
    ready: int = 1,
    accepted: int = 0,
    robots_available: int = 10,
    robots_total: int = 10,
    finished_valid: int = 0,
) -> TraceRow:
    return TraceRow(
        index,
        100 + index,
        {
            "inputs": {"target": _observation(target)},
            "outputs": {
                "stock": _observation(stock),
                "finished_total": _observation(finished or {}),
                "ready_0": _scalar(ready),
                "accepted": _scalar(accepted),
                "accepted_0": _scalar(0, "signal-G"),
                "robots": _observation(
                    {
                        "virtual:signal-A:normal": robots_available,
                        "virtual:signal-B:normal": robots_total,
                    }
                ),
                "finished_valid": _scalar(finished_valid),
            },
        },
    )


def _offer(index: int, *, crafts: int, transaction_row: int) -> ClosedLoopOffer:
    return ClosedLoopOffer(
        index=index,
        recipe="widget-maker",
        crafts=crafts,
        payload={WIDGET_KEY: crafts},
        transaction_row=transaction_row,
        transaction_tick=100 + transaction_row,
        receipt_row=transaction_row + 1,
        receipt_tick=101 + transaction_row,
        worker=0,
    )


def _analysis(records: list[ClosedLoopOffer]):
    return SimpleNamespace(offer_records=tuple(records))


def _audit_rows() -> list[TraceRow]:
    target = {WIDGET_ITEM_KEY: 1}
    stock = {ORE_ITEM_KEY: 2}
    return [
        _audit_row(0, stock=stock, target=target),
        _audit_row(1, stock=stock, target=target),
        _audit_row(2, stock=stock, target=target),
    ]


def test_policy_audit_matches_a_settled_window_against_the_reference_policy() -> None:
    rows = _audit_rows()
    analysis = _analysis([_offer(1, crafts=1, transaction_row=2)])

    windows = audit_closed_loop_policy(
        analysis,
        rows,
        _blueprint(),
        ports=_audit_ports(),
    )

    assert len(windows) == 1
    assert windows[0].snapshot_row == 1
    assert windows[0].snapshot_tick == 101
    assert windows[0].expected == (("widget-maker", 1),)
    assert len(windows[0].matched) == 1


def test_policy_audit_rejects_offer_not_matching_latest_settled_target() -> None:
    rows = _audit_rows()
    rows[0] = _audit_row(0, stock={ORE_ITEM_KEY: 2}, target={WIDGET_ITEM_KEY: 2})
    rows[1] = _audit_row(1, stock={ORE_ITEM_KEY: 2}, target={WIDGET_ITEM_KEY: 2})
    analysis = _analysis([_offer(1, crafts=1, transaction_row=2)])

    with pytest.raises(AssertionError, match="does not match the first policy offer"):
        audit_closed_loop_policy(analysis, rows, _blueprint(), ports=_audit_ports())


def test_policy_audit_rejects_unsettled_stock_baseline() -> None:
    rows = _audit_rows()
    rows[0] = _audit_row(0, stock={ORE_ITEM_KEY: 1}, target={WIDGET_ITEM_KEY: 1})
    rows[1] = _audit_row(1, stock={ORE_ITEM_KEY: 1}, target={WIDGET_ITEM_KEY: 1})
    analysis = _analysis([_offer(1, crafts=1, transaction_row=2)])

    with pytest.raises(AssertionError, match="no settled observation"):
        audit_closed_loop_policy(analysis, rows, _blueprint(), ports=_audit_ports())


def test_port_map_json_exposes_ports_entities_and_catalogue_metadata() -> None:
    from benchmarks.autonomous_mall.closed_loop import port_map_json

    ports = (
        _port("target", "input"),
        _port("offer", "output"),
        _port("valid", "output", "signal-A"),
    )
    blueprint = SimpleNamespace(
        worker_count=1,
        max_batch_crafts=8,
        settle_window=2,
        public_ports=ports,
        trace_ports=ports,
        machine_entities=(10,),
        requester_entities=(11,),
        provider_entities=(12,),
        storage_entities=(13,),
        input_inserter_entities=(14,),
        output_inserter_entities=(15,),
        roboport_entity=16,
        extra_roboport_entities=(17,),
        reader_entity=18,
        metadata=_metadata(),
    )

    result = port_map_json(blueprint)

    assert result["worker_count"] == 1
    assert result["max_batch_crafts"] == 8
    assert result["settle_window"] == 2
    assert result["trace_ports"] == ["target", "offer", "valid"]
    public_ports = result["public_ports"]
    assert isinstance(public_ports, dict)
    assert public_ports["offer"]["shape"] == "vector"
    assert public_ports["offer"]["signal"] is None
    assert public_ports["valid"]["shape"] == "scalar"
    assert public_ports["valid"]["signal"] == "virtual:signal-A:normal"
    assert public_ports["target"]["direction"] == "input"
    assert result["machine_entities"] == [10]
    assert result["requester_entities"] == [11]
    assert result["provider_entities"] == [12]
    assert result["storage_entities"] == [13]
    assert result["input_inserter_entities"] == [14]
    assert result["output_inserter_entities"] == [15]
    assert result["roboport_entity"] == 16
    assert result["extra_roboport_entities"] == [17]
    assert result["reader_entity"] == 18
    assert result["catalogue"] == {
        "recipe_ranks": {"widget-maker": 1},
        "recipe_yields": {"widget-maker": 1},
    }
