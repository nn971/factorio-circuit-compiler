"""Session setup shared by opt-in in-game acceptance tests."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from tests.in_game.trivial import trivial_fixture
from tools.factorio_test.archive import EngineEnvironment, ensure_engine
from tools.factorio_test.fixture import Fixture
from tools.factorio_test.launcher import RunOutcome, new_run_id, run_fixture


@dataclass(frozen=True, slots=True)
class EngineSession:
    environment: EngineEnvironment
    trivial_fixture: Fixture
    trivial_outcome: RunOutcome


@pytest.fixture(scope="session")
def engine_session() -> EngineSession:
    environment = ensure_engine()
    fixture = trivial_fixture(engine_version=environment.version, run_id=new_run_id("trivial"))
    outcome = run_fixture(fixture, engine=environment, timeout_seconds=60)
    return EngineSession(
        environment=environment,
        trivial_fixture=fixture,
        trivial_outcome=outcome,
    )


@pytest.fixture(scope="session")
def engine(engine_session: EngineSession) -> EngineEnvironment:
    return engine_session.environment
