from __future__ import annotations

import copy
import json

import pytest

from opspilot.report import (
    ModelOutputError,
    build_fallback_report,
    collect_cited_ids,
    parse_model_action,
    render_report_text,
    validate_report,
)


def _confirmed_report() -> dict:
    return {
        "verdict": "confirmed",
        "summary": "构建产物入口与启动命令不匹配。",
        "phenomenon": {
            "description": "网关返回 502。",
            "evidence_ids": ["E1"],
        },
        "causes": [
            {
                "statement": "产物入口错误导致服务退出。",
                "confidence": "high",
                "supporting_evidence": ["E1", "E2"],
                "opposing_evidence": [],
            }
        ],
        "missing_information": [],
        "manual_checks": ["核对产物目录结构。"],
    }


def _inconclusive_report() -> dict:
    return {
        "verdict": "inconclusive",
        "summary": "暂时无法确认根因。",
        "phenomenon": {
            "description": "网关返回 502。",
            "evidence_ids": ["E1"],
        },
        "causes": [],
        "missing_information": ["缺少后端启动日志。"],
        "manual_checks": ["收集后端日志。"],
    }


def test_valid_reports_pass_validation():
    assert validate_report(_confirmed_report(), {"E1", "E2"}) == []
    assert validate_report(_inconclusive_report(), {"E1"}) == []


def test_citations_must_belong_to_current_task():
    report = _confirmed_report()
    report["causes"][0]["supporting_evidence"] = ["E1", "A-dep-web-0910"]
    errors = validate_report(report, {"E1", "E2"})
    assert any("未收集" in error and "A-dep-web-0910" in error for error in errors)

    cross = _inconclusive_report()
    cross["phenomenon"]["evidence_ids"] = ["B-st-gw-1412"]
    errors = validate_report(cross, {"A-st-gw-0915"})
    assert any("B-st-gw-1412" in error for error in errors)


@pytest.mark.parametrize(
    ("mutate", "known", "expected"),
    [
        (lambda r: r.update(verdict="maybe"), {"E1", "E2"}, "verdict"),
        (lambda r: r.update(summary=" "), {"E1", "E2"}, "summary"),
        (lambda r: r.pop("manual_checks"), {"E1", "E2"}, "缺少字段"),
        (lambda r: r.update(extra=1), {"E1", "E2"}, "未知字段"),
        (
            lambda r: r["phenomenon"].update(evidence_ids=["E3"]),
            {"E1", "E2"},
            "未收集",
        ),
        (
            lambda r: r["phenomenon"].update(evidence_ids=[]),
            {"E1", "E2"},
            "不能为空",
        ),
        (lambda r: r.update(causes=[]), {"E1", "E2"}, "confirmed"),
        (
            lambda r: r["causes"][0].update(supporting_evidence=[]),
            {"E1", "E2"},
            "支持证据",
        ),
        (
            lambda r: r["causes"][0].update(opposing_evidence=["E3"]),
            {"E1", "E2"},
            "未收集",
        ),
        (lambda r: r.update(manual_checks=[]), {"E1"}, "manual_checks"),
    ],
)
def test_invalid_reports_are_rejected(mutate, known, expected):
    report = _confirmed_report()
    mutate(report)
    errors = validate_report(report, known)
    assert any(expected in error for error in errors), errors


def test_inconclusive_specific_rules():
    report = _inconclusive_report()
    report["causes"] = [
        {
            "statement": "可能是发布导致",
            "confidence": "high",
            "supporting_evidence": ["E1"],
            "opposing_evidence": [],
        }
    ]
    errors = validate_report(report, {"E1"})
    assert any("不能包含高置信度" in error for error in errors)

    report = _inconclusive_report()
    report["missing_information"] = []
    errors = validate_report(report, {"E1"})
    assert any("缺失信息" in error for error in errors)

    report = _inconclusive_report()
    report["phenomenon"]["evidence_ids"] = []
    errors = validate_report(report, {"E1"})
    assert any("不能为空" in error for error in errors)


def test_low_confidence_possible_cause_allowed_when_inconclusive():
    report = _inconclusive_report()
    report["causes"] = [
        {
            "statement": "可能是上游连接问题，但缺少日志。",
            "confidence": "low",
            "supporting_evidence": ["E1"],
            "opposing_evidence": [],
        }
    ]
    assert validate_report(report, {"E1"}) == []

    report["causes"][0]["confidence"] = "high"
    errors = validate_report(report, {"E1"})
    assert any("不能包含高置信度" in error for error in errors)


def test_collect_cited_ids_preserves_order_and_deduplicates():
    report = _confirmed_report()
    report["phenomenon"]["evidence_ids"] = ["E2", "E1"]
    report["causes"][0]["supporting_evidence"] = ["E1", "E3"]
    report["causes"][0]["opposing_evidence"] = ["E4", "E2"]
    assert collect_cited_ids(report) == ["E2", "E1", "E3", "E4"]
    assert collect_cited_ids(None) == []
    assert collect_cited_ids({"phenomenon": "bad", "causes": [None, {}]}) == []


def test_fallback_report_is_valid_with_or_without_evidence():
    empty = build_fallback_report("max_steps", "达到上限", [])
    assert validate_report(empty, set()) == []
    assert empty["verdict"] == "inconclusive"
    assert empty["causes"] == []
    assert empty["missing_information"]

    with_ids = build_fallback_report("no_new_evidence", "重复请求", ["E1", "E1", "E2"])
    assert validate_report(with_ids, {"E1", "E2"}) == []
    assert with_ids["phenomenon"]["evidence_ids"] == ["E1", "E2"]
    assert collect_cited_ids(with_ids) == ["E1", "E2"]


def test_parse_model_action_accepts_valid_shapes():
    call = {
        "action": "call_tool",
        "tool": "get_service_status",
        "arguments": {"service": "web"},
    }
    assert parse_model_action(json.dumps(call)) == call
    assert parse_model_action(call) == call

    final = {"action": "final", "report": _inconclusive_report()}
    assert parse_model_action(json.dumps(final)) == final
    assert parse_model_action(final) == final


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", "为空"),
        ("not json", "合法 JSON"),
        ("[]", "JSON 对象"),
        (42, "字符串或 JSON 对象"),
        ('{"action":"run","tool":"x","arguments":{}}', "未知 action"),
        ('{"action":"call_tool","tool":"x"}', "只能包含"),
        (
            '{"action":"call_tool","tool":"x","arguments":{},"extra":1}',
            "只能包含",
        ),
        ('{"action":"call_tool","tool":"","arguments":{}}', "非空字符串"),
        ('{"action":"call_tool","tool":5,"arguments":{}}', "非空字符串"),
        ('{"action":"call_tool","tool":"x","arguments":[]}', "JSON 对象"),
        ('{"action":"final","report":[]}', "JSON 对象"),
        ('{"action":"final","report":{},"extra":1}', "只能包含"),
    ],
)
def test_parse_model_action_rejects_malformed_output(raw, expected):
    with pytest.raises(ModelOutputError) as exc_info:
        parse_model_action(raw)
    assert expected in str(exc_info.value)


def test_render_report_text_is_deterministic_and_shows_ids():
    report = _confirmed_report()
    text_one = render_report_text(report)
    text_two = render_report_text(copy.deepcopy(report))
    assert text_one == text_two
    assert "结论：可以确认根因" in text_one
    assert "[E1]" in text_one and "[E2]" in text_one
    assert "人工核查建议" in text_one
    assert "1. 核对产物目录结构。" in text_one

    inconclusive = render_report_text(_inconclusive_report())
    assert "结论：暂时无法确认根因" in inconclusive
    assert "可能原因：暂无" in inconclusive
    assert "- 缺少后端启动日志。" in inconclusive
