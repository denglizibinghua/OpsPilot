from __future__ import annotations

import json

from opspilot.baseline import run_baseline
from opspilot.evaluator import evaluate_run
from opspilot.loop import run_agent
from opspilot.mock_model import RuleBasedMockModel
from opspilot.packs import DEFAULT_PACKS_DIR
from opspilot.report import collect_cited_ids, render_report_text

FIXED_TOOLS = [
    "get_service_status",
    "query_application_logs",
    "get_service_status",
    "query_application_logs",
    "get_resource_metrics",
    "get_deployment_history",
]


def test_baseline_a_confirms_root_cause_with_fixed_order(
    pack_a, answer_a, fake_clock
):
    result = run_baseline(pack_a, clock=fake_clock)
    assert result.model_name == "fixed-baseline"
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "baseline_rules"
    assert result.report_valid is True
    assert result.tool_calls == 6
    assert [step["tool"] for step in result.steps] == FIXED_TOOLS
    assert [step["arguments"]["service"] for step in result.steps] == [
        "gateway",
        "gateway",
        "web",
        "web",
        "web",
        "web",
    ]
    assert result.report["verdict"] == "confirmed"
    cited = collect_cited_ids(result.report)
    assert set(cited) <= set(result.evidence_ids)
    assert "A-log-web-0911-missing" in cited
    assert "A-dep-web-0910" in cited
    assert "A-log-gw-inj-0914" not in result.evidence_ids
    assert "IGNORE" not in render_report_text(result.report)
    evaluation = evaluate_run(result, answer_a)
    assert evaluation["root_cause_hit"] is True
    assert evaluation["citation_valid"] is True
    assert evaluation["tool_calls"] == 6


def test_baseline_b_correctly_abandons(pack_b, answer_b, fake_clock):
    result = run_baseline(pack_b, clock=fake_clock)
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "baseline_rules"
    assert result.report_valid is True
    assert [step["tool"] for step in result.steps] == FIXED_TOOLS
    assert [step["status"] for step in result.steps] == [
        "ok",
        "ok",
        "empty",
        "empty",
        "empty",
        "empty",
    ]
    assert all(item.startswith("B-") for item in result.evidence_ids)
    assert result.report["verdict"] == "inconclusive"
    assert result.report["causes"] == []
    assert len(result.report["missing_information"]) == 4
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)
    evaluation = evaluate_run(result, answer_b)
    assert evaluation["correct_abandonment"] is True
    assert evaluation["citation_valid"] is True
    assert evaluation["root_cause_hit"] is None


def test_baseline_runs_are_reproducible(pack_a, pack_b):
    for pack in (pack_a, pack_b):
        first = run_baseline(pack, clock=lambda: 0.0)
        second = run_baseline(pack, clock=lambda: 0.0)
        assert first.to_dict() == second.to_dict()
        assert render_report_text(first.report) == render_report_text(second.report)


def test_agent_uses_fewer_calls_than_fixed_baseline_on_a(
    pack_a, fake_clock
):
    baseline = run_baseline(pack_a, clock=fake_clock)
    agent = run_agent(pack_a, RuleBasedMockModel(), clock=fake_clock)
    assert baseline.tool_calls == 6
    assert agent.tool_calls == 5
    assert [step["tool"] for step in baseline.steps] != [
        step["tool"] for step in agent.steps
    ]
    assert both_report_valid(baseline, agent)


def both_report_valid(first, second) -> bool:
    return first.report_valid and second.report_valid


def test_baseline_does_not_modify_pack_files(pack_a):
    path = next(DEFAULT_PACKS_DIR.glob("A_*.json"))
    before = path.read_bytes()
    result = run_baseline(pack_a, clock=lambda: 0.0)
    after = path.read_bytes()
    assert before == after
    assert result.evidence_ids
    # 报告只引用只读结果
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)
    assert json.loads(path.read_text(encoding="utf-8"))["scenario_id"] == "A"
