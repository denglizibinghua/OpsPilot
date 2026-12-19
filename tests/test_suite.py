from __future__ import annotations

import json

import pytest

from opspilot import cli
from opspilot.evaluator import load_answer
from opspilot.packs import load_packs_from_dir
from opspilot.suite import (
    attribute_failure,
    format_suite_summary,
    normalize_methods,
    run_evaluation_suite,
    summarize_cases,
)


def _all_packs_and_answers():
    packs = load_packs_from_dir()
    answers = {
        pack.scenario_id: load_answer(pack.scenario_id) for pack in packs
    }
    return packs, answers


def test_offline_suite_metrics_and_failure_attribution_are_deterministic():
    packs, answers = _all_packs_and_answers()
    ledger = run_evaluation_suite(packs, answers, clock=lambda: 0.0)
    again = run_evaluation_suite(packs, answers, clock=lambda: 0.0)
    assert ledger == again

    summary = ledger["summary"]
    suite = summary["suite"]
    expected_ids = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + [
        "AA",
        "AB",
        "AC",
        "AD",
    ]
    assert suite["scenario_ids"] == expected_ids
    assert suite["sample_count"] == 30
    assert suite["methods"] == ["fixed", "direct", "agent"]
    assert suite["model_names"]["fixed"] == ["fixed-baseline"]
    assert suite["model_names"]["direct"] == ["direct-material-v1"]
    assert suite["model_names"]["agent"] == ["rule-mock-v1"]
    assert suite["scenario_splits"]["A"] == "dev"
    assert suite["scenario_splits"]["J"] == "dev"
    assert suite["scenario_splits"]["Q"] == "holdout"
    assert suite["scenario_splits"]["AD"] == "holdout"

    overall = summary["overall"]
    for method in ("direct", "agent"):
        item = overall[method]
        assert item["passed_count"] == 30
        assert item["pass_rate"] == 1.0
        assert item["root_cause_hit_count"] == 22
        assert item["root_cause_sample_count"] == 22
        assert item["root_cause_hit_rate"] == 1.0
        assert item["correct_abandonment_count"] == 5
        assert item["correct_abandonment_rate"] == 1.0
        assert item["normal_control_passed_count"] == 3
        assert item["normal_control_pass_rate"] == 1.0
        assert item["wrong_assertion_count"] == 0
        assert item["wrong_assertion_rate"] == 0.0
        assert item["citation_valid_rate"] == 1.0
        assert item["evidence_support_rate"] == 1.0
        assert item["api_calls"] == 0
        assert item["total_api_tokens"] == 0

    assert overall["agent"]["tool_success_rate"] == 1.0
    assert overall["agent"]["average_tool_calls"] == pytest.approx(
        152 / 30, abs=1e-4
    )
    assert overall["direct"]["average_tool_calls"] == 0.0
    assert overall["direct"]["average_model_calls"] == pytest.approx(1.0)
    assert overall["direct"]["tool_success_rate"] is None

    fixed = overall["fixed"]
    assert fixed["passed_count"] == 2
    assert fixed["pass_rate"] == pytest.approx(2 / 30, abs=1e-4)
    assert fixed["root_cause_hit_count"] == 1
    assert fixed["correct_abandonment_count"] == 1
    assert fixed["normal_control_passed_count"] == 0
    assert fixed["wrong_assertion_count"] == 0
    assert sum(fixed["failure_counts"].values()) == 28
    assert fixed["failure_counts"]["judgment"] == 24
    assert fixed["failure_counts"]["report_generation"] == 4

    fixed_failures = {
        item["scenario_id"]: item
        for item in summary["failures"]["fixed"]
    }
    assert len(fixed_failures) == 28
    assert {"A", "B"}.isdisjoint(fixed_failures)
    assert fixed_failures["C"]["category"] == "judgment"
    assert fixed_failures["H"]["category"] == "judgment"
    assert fixed_failures["J"]["category"] == "report_generation"
    assert fixed_failures["Y"]["category"] == "report_generation"
    assert summary["failures"]["direct"] == []
    assert summary["failures"]["agent"] == []

    assert summary["by_expected_verdict"]["agent"]["confirmed"][
        "root_cause_sample_count"
    ] == 22
    assert summary["by_expected_verdict"]["agent"]["inconclusive"][
        "correct_abandonment_count"
    ] == 5
    assert summary["by_fault_type"]["agent"]["memory_exhaustion"][
        "pass_rate"
    ] == 1.0
    assert summary["by_fault_type"]["agent"]["partial_evidence"][
        "pass_rate"
    ] == 1.0
    assert summary["by_fault_type"]["agent"]["dns_failure"]["sample_count"] == 2
    assert summary["by_fault_type"]["agent"]["tls_certificate_expired"][
        "pass_rate"
    ] == 1.0
    assert summary["by_fault_type"]["agent"]["normal_control"][
        "pass_rate"
    ] == 1.0
    assert summary["by_split"]["agent"]["dev"]["sample_count"] == 16
    assert summary["by_split"]["agent"]["holdout"]["sample_count"] == 14
    assert summary["by_split"]["agent"]["holdout"]["pass_rate"] == 1.0


def test_format_suite_summary_contains_tables_groups_and_attribution():
    packs, answers = _all_packs_and_answers()
    ledger = run_evaluation_suite(packs, answers, clock=lambda: 0.0)
    text = format_suite_summary(ledger)
    assert text.startswith(
        "评测集: 30 个场景（A, B, C, D, E, F, G, H, I, J, K, L, M, N, "
        "O, P, Q, R, S, T, U, V, W, X, Y, Z, AA, AB, AC, AD）"
    )
    assert "总体指标:" in text
    assert "按期望结论:" in text
    assert "按故障类型:" in text
    assert "按数据划分:" in text
    assert "数据划分: dev 16、holdout 14" in text
    assert "失败归因:" in text
    assert "根因命中率" in text
    assert "错误断言率" in text
    assert "工具成功率" in text
    assert "内存耗尽" in text
    assert "仅有部分证据" in text
    assert "- [固定流程] C" in text
    assert "report_generation" in text


def test_attribute_failure_categories():
    confirmed_answer = {
        "scenario_id": "T",
        "expected_verdict": "confirmed",
        "required_evidence_ids": ["E1"],
        "root_cause_keyword_groups": [["根因"]],
    }
    inconclusive_answer = {
        "scenario_id": "T",
        "expected_verdict": "inconclusive",
        "required_missing_topics": [["日志"]],
    }
    no_fault_answer = {
        "scenario_id": "T",
        "expected_verdict": "no_fault",
        "required_evidence_ids": ["E1"],
        "no_fault_keyword_groups": [["正常"]],
    }

    def evaluation(expected, **overrides):
        data = {
            "expected_verdict": expected,
            "verdict": "inconclusive",
            "root_cause_hit": False,
            "correct_abandonment": False,
            "normal_control_passed": False,
            "keyword_groups_matched": False,
            "required_evidence_cited": False,
            "missing_topics_matched": False,
            "citation_valid": True,
            "cited_evidence_ids": [],
        }
        data.update(overrides)
        return data

    def run_data(**overrides):
        data = {
            "stop_reason": "final_answer",
            "stop_detail": "done",
            "evidence_ids": [],
            "model_events": [],
        }
        data.update(overrides)
        return data

    assert (
        attribute_failure(
            run_data(stop_reason="final_answer"),
            evaluation("confirmed", root_cause_hit=True),
            confirmed_answer,
        )
        is None
    )

    tool_failure = attribute_failure(
        run_data(stop_reason="max_steps", stop_detail="步数用尽"),
        evaluation("confirmed"),
        confirmed_answer,
    )
    assert tool_failure["category"] == "tool_selection"

    invalid_report = attribute_failure(
        run_data(stop_reason="invalid_report", stop_detail="字段非法"),
        evaluation("confirmed", citation_valid=False),
        confirmed_answer,
    )
    assert invalid_report["category"] == "report_generation"

    missing_evidence = attribute_failure(
        run_data(evidence_ids=[]),
        evaluation("confirmed"),
        confirmed_answer,
    )
    assert missing_evidence["category"] == "evidence_acquisition"
    assert missing_evidence["missing_required_evidence_ids"] == ["E1"]

    context_loss = attribute_failure(
        run_data(
            evidence_ids=["E1", "E2"],
            model_events=[{"call": 1, "compacted": True}],
        ),
        evaluation(
            "confirmed",
            verdict="confirmed",
            keyword_groups_matched=True,
            cited_evidence_ids=["E2"],
        ),
        confirmed_answer,
    )
    assert context_loss["category"] == "context_loss"

    uncited_report = attribute_failure(
        run_data(evidence_ids=["E1", "E2"]),
        evaluation(
            "confirmed",
            verdict="confirmed",
            keyword_groups_matched=True,
            cited_evidence_ids=["E2"],
        ),
        confirmed_answer,
    )
    assert uncited_report["category"] == "report_generation"

    wrong_assertion = attribute_failure(
        run_data(evidence_ids=["E1"]),
        evaluation("inconclusive", verdict="confirmed"),
        inconclusive_answer,
    )
    assert wrong_assertion["category"] == "judgment"
    assert "错误断言" in wrong_assertion["reason"]

    missing_topics = attribute_failure(
        run_data(evidence_ids=["E1"]),
        evaluation("inconclusive", verdict="inconclusive"),
        inconclusive_answer,
    )
    assert missing_topics["category"] == "report_generation"

    conservative_normal = attribute_failure(
        run_data(evidence_ids=["E1"]),
        evaluation(
            "no_fault",
            verdict="inconclusive",
            required_evidence_cited=True,
            cited_evidence_ids=["E1"],
        ),
        no_fault_answer,
    )
    assert conservative_normal["category"] == "judgment"
    assert "过度保守" in conservative_normal["reason"]


def test_summarize_cases_wrong_assertion_and_tool_success_metrics():
    def case(expected, verdict, *, passed_field=None, steps=None):
        evaluation = {
            "expected_verdict": expected,
            "verdict": verdict,
            "root_cause_hit": passed_field if expected == "confirmed" else None,
            "correct_abandonment": (
                passed_field if expected == "inconclusive" else None
            ),
            "normal_control_passed": (
                passed_field if expected == "no_fault" else None
            ),
            "citation_valid": True,
            "required_evidence_cited": True,
            "usage": {
                "model_calls": 1,
                "estimated_tokens": 100,
                "api_calls": 1,
                "api_total_tokens": 80,
            },
        }
        return {
            "scenario_id": "T",
            "pack_version": "1.0.0",
            "fault_type": "test",
            "evaluation": evaluation,
            "run": {
                "tool_calls": len(steps or []),
                "elapsed_ms": 200.0 if steps and len(steps) == 3 else 100.0,
                "steps": steps or [],
            },
            "failure": None,
        }

    cases = [
        case(
            "no_fault",
            "confirmed",
            passed_field=False,
            steps=[
                {"status": "ok"},
                {"status": "empty"},
                {"status": "rejected"},
            ],
        ),
        case("confirmed", "confirmed", passed_field=True, steps=[{"status": "ok"}]),
    ]
    summary = summarize_cases(cases)
    assert summary["sample_count"] == 2
    assert summary["passed_count"] == 1
    assert summary["wrong_assertion_count"] == 1
    assert summary["wrong_assertion_rate"] == 0.5
    assert summary["tool_success_count"] == 3
    assert summary["tool_attempt_count"] == 4
    assert summary["tool_success_rate"] == 0.75
    assert summary["average_tool_calls"] == 2.0
    assert summary["average_elapsed_ms"] == 150.0
    assert summary["total_estimated_tokens"] == 200
    assert summary["total_api_tokens"] == 160


def test_normalize_methods_validation():
    assert normalize_methods(["agent", "agent", "direct"]) == ["agent", "direct"]
    with pytest.raises(ValueError):
        normalize_methods([])
    with pytest.raises(ValueError):
        normalize_methods(["unknown"])


def test_cli_eval_saves_ledger_and_respects_no_save(tmp_path, capsys):
    runs_dir = tmp_path / "runs"
    assert (
        cli.main(
            [
                "eval",
                "--packs",
                "A,B,H",
                "--methods",
                "direct,agent",
                "--runs-dir",
                str(runs_dir),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "评测集: 3 个场景（A, B, H）" in out
    assert "100.0%" in out
    assert "失败归因:\n无" in out
    record_path = runs_dir / "eval-offline-direct-agent.json"
    assert record_path.exists()
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["provider"] == "offline"
    assert record["summary"]["overall"]["agent"]["passed_count"] == 3
    assert set(record["cases"]) == {"direct", "agent"}

    no_save_dir = tmp_path / "never_created"
    assert (
        cli.main(
            [
                "eval",
                "--packs",
                "H",
                "--methods",
                "agent",
                "--runs-dir",
                str(no_save_dir),
                "--no-save",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert not no_save_dir.exists()


def test_cli_eval_reports_bad_method_and_pack(capsys):
    assert cli.main(["eval", "--methods", "unknown", "--no-save"]) == 2
    assert "未知评测方法" in capsys.readouterr().err
    assert cli.main(["eval", "--packs", "ZZ", "--no-save"]) == 2
    assert "未找到场景" in capsys.readouterr().err


def test_cli_eval_can_filter_holdout_split(tmp_path, capsys):
    runs_dir = tmp_path / "runs"
    assert (
        cli.main(
            [
                "eval",
                "--split",
                "holdout",
                "--methods",
                "agent",
                "--runs-dir",
                str(runs_dir),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "评测集: 14 个场景（Q, R, S, T, U, V, W, X, Y, Z, AA, AB, AC, AD）" in out
    assert "100.0%" in out
    record = runs_dir / "eval-offline-holdout-agent.json"
    assert record.exists()
