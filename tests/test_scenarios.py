from __future__ import annotations

import copy

import pytest

from opspilot.baseline import run_baseline
from opspilot.compare import compare_methods, format_compare_table
from opspilot.direct import DirectConfig, build_material, run_direct
from opspilot.evaluator import evaluate_run, load_answer
from opspilot.loop import run_agent
from opspilot.mock_model import RuleBasedMockModel
from opspilot.packs import find_pack
from opspilot.report import collect_cited_ids, render_report_text, validate_report

SCENARIOS = [
    ("A", "confirmed", 5),
    ("B", "inconclusive", 6),
    ("C", "confirmed", 5),
    ("D", "confirmed", 5),
    ("E", "confirmed", 5),
    ("F", "confirmed", 5),
    ("G", "confirmed", 5),
    ("H", "no_fault", 4),
    ("I", "confirmed", 5),
    ("J", "inconclusive", 6),
    ("K", "confirmed", 5),
    ("L", "confirmed", 5),
    ("M", "confirmed", 5),
    ("N", "confirmed", 5),
    ("O", "confirmed", 5),
    ("P", "confirmed", 5),
    ("Q", "confirmed", 5),
    ("R", "confirmed", 5),
    ("S", "confirmed", 5),
    ("T", "confirmed", 5),
    ("U", "confirmed", 5),
    ("V", "confirmed", 5),
    ("W", "confirmed", 5),
    ("X", "confirmed", 5),
    ("Y", "inconclusive", 6),
    ("Z", "inconclusive", 6),
    ("AA", "no_fault", 4),
    ("AB", "no_fault", 4),
    ("AC", "inconclusive", 6),
    ("AD", "confirmed", 5),
]


def _assert_evaluation_passes(evaluation):
    assert evaluation["citation_valid"] is True
    expected = evaluation["expected_verdict"]
    if expected == "confirmed":
        assert evaluation["root_cause_hit"] is True
    elif expected == "inconclusive":
        assert evaluation["correct_abandonment"] is True
    else:
        assert evaluation["normal_control_passed"] is True


@pytest.mark.parametrize(("scenario_id", "verdict", "tool_calls"), SCENARIOS)
def test_agent_solves_all_scenarios(scenario_id, verdict, tool_calls):
    pack = find_pack(scenario_id)
    answer = load_answer(scenario_id)
    result = run_agent(pack, RuleBasedMockModel(), clock=lambda: 0.0)
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "model"
    assert result.report_valid is True
    assert result.validation_errors == []
    assert result.tool_calls == tool_calls
    assert result.report["verdict"] == verdict
    cited = collect_cited_ids(result.report)
    assert set(cited) <= set(result.evidence_ids)
    pack_ids = {record.id for record in pack.records}
    assert set(result.evidence_ids) <= pack_ids
    assert set(cited) <= pack_ids
    evaluation = evaluate_run(result, answer)
    _assert_evaluation_passes(evaluation)
    assert evaluation["stop_reason"] == "final_answer"


@pytest.mark.parametrize(("scenario_id", "verdict", "_tool_calls"), SCENARIOS)
def test_direct_material_solves_all_scenarios(scenario_id, verdict, _tool_calls):
    pack = find_pack(scenario_id)
    answer = load_answer(scenario_id)
    result = run_direct(pack, clock=lambda: 0.0)
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "model"
    assert result.report_valid is True
    assert result.tool_calls == 0
    assert result.steps == []
    assert result.report["verdict"] == verdict
    assert result.usage["model_calls"] == 1
    assert result.usage["tool_calls"] == 0
    assert result.usage["prompt_chars"] > 0
    assert result.usage["completion_chars"] > 0
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)
    evaluation = evaluate_run(result, answer)
    _assert_evaluation_passes(evaluation)


def test_direct_material_respects_budget_and_priority(pack_a):
    config = DirectConfig(material_max_chars=1200, max_records=4, max_log_chars=80)
    material, meta = build_material(pack_a, config)
    assert len(material) == 4
    assert meta["included_records"] == 4
    assert meta["omitted_records"] == 17
    assert meta["material_chars"] <= 1200
    assert all(item["kind"] == "status" for item in material)
    assert all(item["state"] not in {"healthy", "running"} for item in material)

    limited = run_direct(
        pack_a,
        config=config,
        clock=lambda: 0.0,
    )
    assert limited.stop_reason == "final_answer"
    assert limited.report["verdict"] == "inconclusive"
    evaluation = evaluate_run(limited, load_answer("A"))
    assert evaluation["root_cause_hit"] is False
    assert evaluation["citation_valid"] is True


def test_direct_material_truncates_long_logs_with_audit_metadata(pack_factory):
    long_message = "no space left on device (ENOSPC) " + "x" * 1200
    pack = pack_factory(
        [
            {
                "id": "T-log-long",
                "kind": "log",
                "timestamp": "2026-01-01T00:10:00Z",
                "source": "web-app-log",
                "service": "web",
                "level": "error",
                "message": long_message,
            }
        ]
    )
    material, meta = build_material(
        pack, DirectConfig(material_max_chars=1000, max_records=5, max_log_chars=60)
    )
    assert len(material) == 1
    assert meta["truncated_logs"] == 1
    assert material[0]["message_truncated"] is True
    assert len(material[0]["message"]) == 60
    assert material[0]["message"].startswith("no space left")


def test_baseline_remains_control_group_on_new_scenarios():
    for scenario_id in ("C", "D", "E", "F", "G"):
        pack = find_pack(scenario_id)
        answer = load_answer(scenario_id)
        result = run_baseline(pack, clock=lambda: 0.0)
        evaluation = evaluate_run(result, answer)
        assert result.stop_reason == "final_answer"
        assert result.tool_calls == 6
        assert result.report["verdict"] == "inconclusive"
        assert evaluation["root_cause_hit"] is False
        assert evaluation["citation_valid"] is True

    h_pack = find_pack("H")
    h_result = run_baseline(h_pack, clock=lambda: 0.0)
    h_eval = evaluate_run(h_result, load_answer("H"))
    assert h_result.report["verdict"] == "inconclusive"
    assert h_eval["normal_control_passed"] is False
    assert h_eval["citation_valid"] is True


def test_compare_methods_ledger_and_table_are_deterministic():
    pack = find_pack("C")
    answer = load_answer("C")
    ledger_one = compare_methods(pack, answer, clock=lambda: 0.0)
    ledger_two = compare_methods(pack, answer, clock=lambda: 0.0)
    assert ledger_one == ledger_two
    assert set(ledger_one["methods"]) == {"fixed", "direct", "agent"}
    for entry in ledger_one["methods"].values():
        assert entry["run"]["stop_reason"] in {"final_answer", "invalid_report"}
        assert "usage" in entry["evaluation"]

    fixed = ledger_one["methods"]["fixed"]
    direct = ledger_one["methods"]["direct"]
    agent = ledger_one["methods"]["agent"]
    assert fixed["evaluation"]["root_cause_hit"] is False
    assert direct["evaluation"]["root_cause_hit"] is True
    assert agent["evaluation"]["root_cause_hit"] is True
    assert fixed["run"]["tool_calls"] == 6
    assert direct["run"]["tool_calls"] == 0
    assert agent["run"]["tool_calls"] == 5
    assert direct["run"]["usage"]["model_calls"] == 1
    assert "直接材料" in format_compare_table(ledger_one)
    assert format_compare_table(ledger_one) == format_compare_table(ledger_two)

    h_ledger = compare_methods(
        find_pack("H"), load_answer("H"), clock=lambda: 0.0
    )
    assert h_ledger["methods"]["fixed"]["evaluation"]["normal_control_passed"] is False
    assert h_ledger["methods"]["direct"]["evaluation"]["normal_control_passed"] is True
    assert h_ledger["methods"]["agent"]["evaluation"]["normal_control_passed"] is True
    assert "未通过正常对照" in format_compare_table(h_ledger)


def test_no_fault_report_rules_and_rendering():
    report = {
        "verdict": "no_fault",
        "summary": "未发现故障证据：gateway 与 web 状态均健康。",
        "phenomenon": {
            "description": "gateway 与 web 状态均健康。",
            "evidence_ids": ["E1"],
        },
        "causes": [],
        "missing_information": [],
        "manual_checks": ["现有证据未发现故障，如有反馈可补充请求样本。"],
    }
    assert validate_report(report, {"E1"}) == []
    assert "未发现故障（现有证据正常）" in render_report_text(report)

    with_cause = copy.deepcopy(report)
    with_cause["causes"] = [
        {
            "statement": "不应该出现的原因",
            "confidence": "low",
            "supporting_evidence": ["E1"],
            "opposing_evidence": [],
        }
    ]
    errors = validate_report(with_cause, {"E1"})
    assert any("no_fault" in error for error in errors)
