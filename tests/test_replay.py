from __future__ import annotations

import json

import pytest

from opspilot.baseline import run_baseline
from opspilot.direct import run_direct
from opspilot.loop import LoopConfig, run_agent
from opspilot.mock_model import RuleBasedMockModel, ScriptedMockModel
from opspilot.replay import ReplayError, replay_trace

START_A = "2026-12-10T09:00:00Z"
END_A = "2026-12-10T10:00:00Z"


def _write(tmp_path, name: str, data) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("pack_name", ["a", "b"])
def test_agent_trace_replays_consistently(
    request, tmp_path, pack_name
):
    pack = request.getfixturevalue(f"pack_{pack_name}")
    result = run_agent(pack, RuleBasedMockModel(), clock=lambda: 0.0)
    trace_data = result.to_dict()
    trace_data["evaluation"] = {"note": "extra data is ignored by replay"}
    path = _write(tmp_path, f"{pack.scenario_id}.json", trace_data)
    replay = replay_trace(path)
    assert replay.ok is True
    assert replay.mismatches == []
    assert replay.replayed["report"] == trace_data["report"]
    assert replay.replayed["stop_reason"] == trace_data["stop_reason"]
    assert replay.replayed["evidence_ids"] == trace_data["evidence_ids"]


def test_baseline_trace_replays_consistently(pack_b, tmp_path):
    result = run_baseline(pack_b, clock=lambda: 0.0)
    path = _write(tmp_path, "baseline.json", result.to_dict())
    replay = replay_trace(path)
    assert replay.ok is True
    assert replay.mismatches == []
    assert replay.replayed["report"] == result.report


@pytest.mark.parametrize("scenario_id", ["A", "B", "H"])
def test_direct_material_trace_replays_consistently(scenario_id, tmp_path):
    from opspilot.packs import find_pack

    pack = find_pack(scenario_id)
    result = run_direct(pack, clock=lambda: 0.0)
    path = _write(tmp_path, f"direct-{scenario_id}.json", result.to_dict())
    replay = replay_trace(path)
    assert replay.ok is True
    assert replay.mismatches == []
    assert replay.replayed["report"] == result.report
    assert replay.replayed["stop_reason"] == result.stop_reason


def test_replay_detects_tampered_report_and_steps(pack_a, tmp_path):
    data = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0).to_dict()
    tampered = json.loads(json.dumps(data))
    tampered["report"]["summary"] = "被篡改的摘要"
    replay = replay_trace(_write(tmp_path, "tampered_report.json", tampered))
    assert replay.ok is False
    assert any("report" in mismatch for mismatch in replay.mismatches)

    tampered_step = json.loads(json.dumps(data))
    tampered_step["steps"][0]["summary"] = "被篡改的工具摘要"
    replay = replay_trace(_write(tmp_path, "tampered_step.json", tampered_step))
    assert replay.ok is False
    assert any("steps" in mismatch for mismatch in replay.mismatches)


def test_replay_supports_non_normal_stop_traces(pack_a, tmp_path):
    duplicate = {
        "action": "call_tool",
        "tool": "get_service_status",
        "arguments": {
            "service": "gateway",
            "start": START_A,
            "end": END_A,
        },
    }
    result = run_agent(
        pack_a,
        ScriptedMockModel([duplicate, duplicate], name="duplicate-script"),
        clock=lambda: 0.0,
    )
    assert result.stop_reason == "no_new_evidence"
    replay = replay_trace(_write(tmp_path, "duplicate.json", result.to_dict()))
    assert replay.ok is True
    assert replay.replayed["stop_reason"] == "no_new_evidence"

    malformed = run_agent(
        pack_a,
        ScriptedMockModel(["not json"], name="malformed-script"),
        clock=lambda: 0.0,
    )
    replay = replay_trace(_write(tmp_path, "malformed.json", malformed.to_dict()))
    assert replay.ok is True
    assert replay.replayed["stop_reason"] == "invalid_model_output"

    limit = run_agent(
        pack_a,
        ScriptedMockModel(
            [
                duplicate,
                {
                    "action": "call_tool",
                    "tool": "query_application_logs",
                    "arguments": {
                        "service": "gateway",
                        "start": START_A,
                        "end": END_A,
                        "level": "error",
                    },
                },
                {
                    "action": "call_tool",
                    "tool": "get_service_status",
                    "arguments": {
                        "service": "web",
                        "start": START_A,
                        "end": END_A,
                    },
                },
            ],
            name="limit-script",
        ),
        LoopConfig(max_steps=2),
        clock=lambda: 0.0,
    )
    assert limit.stop_reason == "max_steps"
    replay = replay_trace(_write(tmp_path, "limit.json", limit.to_dict()))
    assert replay.ok is True
    assert replay.replayed["stop_reason"] == "max_steps"


def test_replay_errors_are_clear(tmp_path):
    with pytest.raises(ReplayError):
        replay_trace(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ReplayError):
        replay_trace(bad)
    empty = _write(tmp_path, "empty.json", {})
    with pytest.raises(ReplayError):
        replay_trace(empty)
    no_responses = _write(tmp_path, "no_responses.json", {"scenario_id": "A"})
    with pytest.raises(ReplayError):
        replay_trace(no_responses)
