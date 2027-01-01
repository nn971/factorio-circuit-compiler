"""Reusable production-circuit components built from ordinary compiler operations.

These builders expose explicit Level/Event ports and contain no mall, recipe-choice or
scheduling policy. Application benchmarks supply the dispatch targets, recipe catalogue and
reference scheduler.
"""

from .worker import (
    COMPLETION_BUS_SUPPORTED_MIN_SEPARATION,
    DEFAULT_DRAIN_STEPS,
    DEFAULT_SETTLE_STEPS,
    WORKER_CELL_PLACEMENT,
    build_completion_bus,
    build_completion_reporters,
    build_worker_cell,
    build_worker_dispatcher,
)

__all__ = [
    "DEFAULT_DRAIN_STEPS",
    "DEFAULT_SETTLE_STEPS",
    "COMPLETION_BUS_SUPPORTED_MIN_SEPARATION",
    "WORKER_CELL_PLACEMENT",
    "build_completion_bus",
    "build_completion_reporters",
    "build_worker_cell",
    "build_worker_dispatcher",
]
