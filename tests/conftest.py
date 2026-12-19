from __future__ import annotations

import copy

import pytest

from opspilot.evaluator import load_answer
from opspilot.packs import (
    DEFAULT_ANSWERS_DIR,
    DEFAULT_PACKS_DIR,
    load_pack,
    parse_pack_data,
)


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(scope="session")
def pack_a():
    return load_pack(DEFAULT_PACKS_DIR / "A_post_release_502_bad_artifact.json")


@pytest.fixture(scope="session")
def pack_b():
    return load_pack(DEFAULT_PACKS_DIR / "B_post_release_502_missing_evidence.json")


@pytest.fixture(scope="session")
def answer_a():
    return load_answer("A", DEFAULT_ANSWERS_DIR)


@pytest.fixture(scope="session")
def answer_b():
    return load_answer("B", DEFAULT_ANSWERS_DIR)


@pytest.fixture
def pack_factory():
    def _make(
        records: list[dict] | None = None,
        *,
        services: list[str] | None = None,
        scenario_id: str = "T",
        start: str = "2026-01-01T00:00:00Z",
        end: str = "2026-01-01T01:00:00Z",
        pack_version: str = "0.1.0",
    ):
        data = {
            "schema_version": 1,
            "scenario_id": scenario_id,
            "pack_version": pack_version,
            "title": "合成测试故障",
            "symptom": "测试现象",
            "question": "测试问题",
            "allowed_time_range": {"start": start, "end": end},
            "services": list(services or ["gateway", "web"]),
            "records": copy.deepcopy(records or []),
        }
        return parse_pack_data(data)

    return _make
