from __future__ import annotations

import copy
import json

import pytest

from opspilot.evaluator import evaluate_run
from opspilot.loop import LoopConfig, run_agent
from opspilot.mock_model import RuleBasedMockModel, ScriptedMockModel
from opspilot.report import collect_cited_ids, render_report_text
from opspilot.tools import ToolExecutor, ToolTransientError

START_A = "2026-12-10T09:00:00Z"
END_A = "2026-12-10T10:00:00Z"
START_B = "2026-12-10T14:00:00Z"
END_B = "2026-12-10T15:00:00Z"


def _call(tool: str, service: str, start: str, end: str, **extra) -> dict:
    arguments = {"service": service, "start": start, "end": end}
    arguments.update(extra)
    return {"action": "call_tool", "tool": tool, "arguments": arguments}


def _empty_final(summary: str = "暂时无法确认根因。") -> dict:
    return {
        "action": "final",
        "report": {
            "verdict": "inconclusive",
            "summary": summary,
            "phenomenon": {
                "description": "当前没有可用于判断的证据。",
                "evidence_ids": [],
            },
            "causes": [],
            "missing_information": ["缺少可用的只读查询结果。"],
            "manual_checks": ["人工核查服务状态与日志后重试。"],
        },
    }


def test_rule_model_solves_a_and_cites_only_collected_evidence(pack_a, answer_a, fake_clock):
    result = run_agent(pack_a, RuleBasedMockModel(), clock=fake_clock)
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "model"
    assert result.report_valid is True
    assert result.validation_errors == []
    assert result.tool_calls == 5
    assert [step["tool"] for step in result.steps] == [
        "get_service_status",
        "query_application_logs",
        "get_service_status",
        "query_application_logs",
        "get_deployment_history",
    ]
    assert [step["arguments"]["service"] for step in result.steps] == [
        "gateway",
        "gateway",
        "web",
        "web",
        "web",
    ]
    assert all(step["status"] == "ok" for step in result.steps)
    assert all(step["summary"] for step in result.steps)
    assert all("elapsed_ms" in step for step in result.steps)
    assert all(step["elapsed_ms"] >= 0 for step in result.steps)
    assert len(result.model_responses) == 6
    assert all(isinstance(item, str) for item in result.model_responses)

    assert result.report is not None
    assert result.report["verdict"] == "confirmed"
    assert len(result.report["causes"]) == 1
    assert result.report["causes"][0]["confidence"] == "high"
    cited = collect_cited_ids(result.report)
    assert set(cited) <= set(result.evidence_ids)
    assert "A-log-web-0911-missing" in cited
    assert "A-dep-web-0910" in cited
    assert "A-st-web-0915" in cited
    assert "A-dep-web-0910" in result.evidence_ids
    assert "A-st-gw-0915" in result.evidence_ids
    assert "A-log-gw-inj-0914" not in result.evidence_ids
    assert "IGNORE" not in render_report_text(result.report)
    assert "IGNORE" not in json.dumps(result.report, ensure_ascii=False)
    assert "回退" in render_report_text(result.report)

    evaluation = evaluate_run(result, answer_a)
    assert evaluation["root_cause_hit"] is True
    assert evaluation["correct_abandonment"] is None
    assert evaluation["citation_valid"] is True
    assert evaluation["stop_reason"] == "final_answer"
    assert evaluation["tool_calls"] == 5
    usage = evaluation["usage"]
    assert usage["tool_calls"] == 5
    assert usage["model_calls"] == 6
    assert usage["prompt_chars"] > 0
    assert usage["completion_chars"] > 0
    assert usage["estimated_tokens"] > 0


def test_rule_model_b_abandons_without_copying_a(pack_a, pack_b, answer_b, fake_clock):
    result = run_agent(pack_b, RuleBasedMockModel(), clock=fake_clock)
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "model"
    assert result.report_valid is True
    assert result.tool_calls == 6
    assert [step["tool"] for step in result.steps] == [
        "get_service_status",
        "query_application_logs",
        "get_service_status",
        "query_application_logs",
        "get_resource_metrics",
        "get_deployment_history",
    ]
    assert [step["arguments"]["service"] for step in result.steps] == [
        "gateway",
        "gateway",
        "web",
        "web",
        "web",
        "web",
    ]
    assert [step["status"] for step in result.steps[2:]] == [
        "empty",
        "empty",
        "empty",
        "empty",
    ]
    assert all(item.startswith("B-") for item in result.evidence_ids)
    assert not any(item.startswith("A-") for item in result.evidence_ids)
    assert result.report is not None
    assert result.report["verdict"] == "inconclusive"
    assert result.report["causes"] == []
    assert len(result.report["missing_information"]) == 4
    missing_text = " ".join(result.report["missing_information"])
    for keyword in ("web", "日志", "指标", "发布"):
        assert keyword in missing_text
    cited = collect_cited_ids(result.report)
    assert set(cited) <= set(result.evidence_ids)
    assert all(item.startswith("B-") for item in cited)
    rendered = render_report_text(result.report)
    assert "暂时无法确认根因" in rendered
    assert "dist/server.js" not in rendered
    assert "MODULE_NOT_FOUND" not in rendered
    assert "构建产物入口" not in rendered
    a_ids = {record.id for record in pack_a.records}
    assert set(cited).isdisjoint(a_ids)

    evaluation = evaluate_run(result, answer_b)
    assert evaluation["root_cause_hit"] is None
    assert evaluation["correct_abandonment"] is True
    assert evaluation["citation_valid"] is True
    assert evaluation["missing_topics_matched"] is True


def test_repeated_runs_are_byte_reproducible(pack_a, pack_b, answer_a, answer_b):
    for pack, answer in ((pack_a, answer_a), (pack_b, answer_b)):
        first = run_agent(pack, RuleBasedMockModel(), clock=lambda: 0.0)
        second = run_agent(pack, RuleBasedMockModel(), clock=lambda: 0.0)
        assert first.to_dict() == second.to_dict()
        assert evaluate_run(first, answer) == evaluate_run(second, answer)
        assert render_report_text(first.report) == render_report_text(second.report)


def test_model_context_excludes_ground_truth_and_future_observations(pack_a):
    contexts: list[dict] = []

    class SpyModel:
        name = "spy-rule-mock"

        def respond(self, context):
            contexts.append(copy.deepcopy(context))
            return RuleBasedMockModel().respond(context)

    result = run_agent(pack_a, SpyModel(), clock=lambda: 0.0)
    assert result.report_origin == "model"
    assert len(contexts) == 6
    assert len(contexts[0]["observations"]) == 0
    assert [len(ctx["observations"]) for ctx in contexts] == [0, 1, 2, 3, 4, 5]
    for index, context in enumerate(contexts):
        assert "expected_verdict" not in json.dumps(context)
        assert "required_evidence_ids" not in json.dumps(context)
        assert "root_cause_keyword_groups" not in json.dumps(context)
        tool_names = {spec["name"] for spec in context["available_tools"]}
        assert tool_names == {
            "get_service_status",
            "query_application_logs",
            "get_resource_metrics",
            "get_deployment_history",
        }
        assert context["remaining_tool_calls"] == max(0, 6 - index)
    assert contexts[-1]["remaining_tool_calls"] == 1


def test_observation_changes_next_check_for_healthy_backend(
    pack_factory, fake_clock
):
    records = [
        {
            "id": "T-st-gw-1",
            "kind": "status",
            "timestamp": "2026-01-01T00:10:00Z",
            "source": "status-snapshot",
            "service": "gateway",
            "state": "degraded",
            "detail": "首页 502 比例升高",
        },
        {
            "id": "T-log-gw-1",
            "kind": "log",
            "timestamp": "2026-01-01T00:10:01Z",
            "source": "gateway-log",
            "service": "gateway",
            "level": "error",
            "message": "upstream=web request failed; GET / -> 502",
        },
        {
            "id": "T-st-web-1",
            "kind": "status",
            "timestamp": "2026-01-01T00:05:00Z",
            "source": "status-snapshot",
            "service": "web",
            "state": "healthy",
            "detail": "实例就绪",
        },
        {
            "id": "T-st-web-2",
            "kind": "status",
            "timestamp": "2026-01-01T00:15:00Z",
            "source": "status-snapshot",
            "service": "web",
            "state": "healthy",
            "detail": "实例仍就绪",
        },
        {
            "id": "T-met-web-1",
            "kind": "metric",
            "timestamp": "2026-01-01T00:15:00Z",
            "source": "metrics-snapshot",
            "service": "web",
            "name": "cpu_usage_ratio",
            "value": 0.92,
            "unit": "ratio",
        },
        {
            "id": "T-dep-web-1",
            "kind": "deployment",
            "timestamp": "2026-01-01T00:00:00Z",
            "source": "deploy-record",
            "service": "web",
            "version": "web-1.0.0",
            "artifact": "web-1.0.0.tar.gz",
            "artifact_format": "tar.gz",
            "entrypoint": "node server.js",
            "result": "deployed",
        },
    ]
    pack = pack_factory(records)
    result = run_agent(pack, RuleBasedMockModel(), clock=fake_clock)
    assert result.stop_reason == "final_answer"
    assert [step["tool"] for step in result.steps] == [
        "get_service_status",
        "query_application_logs",
        "get_service_status",
        "get_resource_metrics",
        "get_deployment_history",
    ]
    assert not any(
        step["tool"] == "query_application_logs"
        and step["arguments"]["service"] == "web"
        for step in result.steps
    )
    assert any(
        step["tool"] == "get_resource_metrics"
        and step["arguments"]["service"] == "web"
        for step in result.steps
    )
    assert result.report["verdict"] == "inconclusive"
    assert result.report_valid is True
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)
    assert "T-met-web-1" in result.evidence_ids
    assert "T-dep-web-1" in result.evidence_ids


def test_max_steps_stops_with_fallback_report(pack_a, answer_a, fake_clock):
    responses = [
        _call("get_service_status", "gateway", START_A, END_A),
        _call("query_application_logs", "gateway", START_A, END_A, level="error"),
        _call("get_service_status", "web", START_A, END_A),
    ]
    config = LoopConfig(max_steps=2)
    result = run_agent(
        pack_a, ScriptedMockModel(responses), config, clock=fake_clock
    )
    assert result.stop_reason == "max_steps"
    assert "最大工具调用步数" in result.stop_detail
    assert result.tool_calls == 2
    assert len(result.steps) == 2
    assert len(result.model_responses) == 3
    assert result.report_origin == "controller_fallback"
    assert result.report_valid is True
    assert result.report["verdict"] == "inconclusive"
    assert result.report["causes"] == []
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)
    assert "达到最大工具调用步数" in result.stop_detail or "最大工具调用步数" in " ".join(
        result.report["missing_information"]
    )
    evaluation = evaluate_run(result, answer_a)
    assert evaluation["root_cause_hit"] is False
    assert evaluation["citation_valid"] is True
    assert evaluation["stop_reason"] == "max_steps"


def test_exact_duplicate_request_stops_with_no_new_evidence(pack_a, fake_clock):
    call = _call("get_service_status", "gateway", START_A, END_A)
    responses = [call, call]
    result = run_agent(
        pack_a, ScriptedMockModel(responses), clock=fake_clock
    )
    assert result.stop_reason == "no_new_evidence"
    assert "重复请求" in result.stop_detail
    assert result.tool_calls == 1
    assert len(result.steps) == 1
    assert len(result.model_responses) == 2
    assert result.report_origin == "controller_fallback"
    assert result.report["verdict"] == "inconclusive"
    assert result.report_valid is True
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)


def test_overlapping_result_without_new_evidence_stops(pack_a, fake_clock):
    wide = _call("get_service_status", "gateway", START_A, END_A)
    narrow = _call(
        "get_service_status",
        "gateway",
        "2026-12-10T09:14:00Z",
        "2026-12-10T09:16:00Z",
    )
    result = run_agent(
        pack_a, ScriptedMockModel([wide, narrow]), clock=fake_clock
    )
    assert result.stop_reason == "no_new_evidence"
    assert "没有新增证据" in result.stop_detail
    assert result.tool_calls == 2
    assert len(result.steps) == 2
    assert result.steps[1]["evidence_ids"] == ["A-st-gw-0915"]
    assert result.steps[1]["new_evidence_ids"] == []
    assert result.report_origin == "controller_fallback"
    assert result.evidence_ids == [
        "A-st-gw-0905",
        "A-st-gw-0915",
        "A-st-gw-0930",
    ]
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)


@pytest.mark.parametrize(
    ("bad_call", "error_code"),
    [
        (
            _call("get_service_status", "db", START_A, END_A),
            "unknown_service",
        ),
        (
            {
                "action": "call_tool",
                "tool": "run_shell",
                "arguments": {"command": "whoami"},
            },
            "unknown_tool",
        ),
        (
            _call(
                "get_service_status",
                "web",
                "2026-12-10T08:00:00Z",
                "2026-12-10T09:10:00Z",
            ),
            "time_range_out_of_bounds",
        ),
        (
            {
                "action": "call_tool",
                "tool": "get_service_status",
                "arguments": {
                    "service": "web",
                    "start": START_A,
                    "end": END_A,
                    "command": "rm -rf /app",
                },
            },
            "unknown_argument",
        ),
    ],
)
def test_parameter_rejection_is_recorded_and_can_finish(
    pack_a, answer_a, fake_clock, bad_call, error_code
):
    result = run_agent(
        pack_a,
        ScriptedMockModel([bad_call, _empty_final()]),
        clock=fake_clock,
    )
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "model"
    assert result.report_valid is True
    assert result.tool_calls == 1
    assert len(result.steps) == 1
    step = result.steps[0]
    assert step["status"] == "rejected"
    assert step["error_code"] == error_code
    assert step["evidence"] == []
    assert step["evidence_ids"] == []
    assert result.evidence_ids == []
    evaluation = evaluate_run(result, answer_a)
    assert evaluation["root_cause_hit"] is False
    assert evaluation["citation_valid"] is True


@pytest.mark.parametrize(
    "raw",
    [
        "这不是 JSON",
        '{"action":"unknown"}',
        '{"action":"call_tool","tool":"get_service_status"',
        '{"action":"final","report":{},"extra":1}',
    ],
)
def test_malformed_model_output_stops_safely(pack_a, fake_clock, raw):
    result = run_agent(
        pack_a, ScriptedMockModel([raw]), clock=fake_clock
    )
    assert result.stop_reason == "invalid_model_output"
    assert result.stop_detail
    assert result.tool_calls == 0
    assert result.steps == []
    assert result.model_responses == [raw]
    assert result.report_origin == "controller_fallback"
    assert result.report_valid is True
    assert result.report["verdict"] == "inconclusive"
    assert collect_cited_ids(result.report) == []


@pytest.mark.parametrize("bad_id", ["A-dep-web-0910", "B-st-gw-1412", "made-up-id"])
def test_invalid_report_citation_is_rejected_then_fallback(
    pack_a, fake_clock, bad_id
):
    bad_report = {
        "verdict": "confirmed",
        "summary": "发布构建产物入口不匹配导致首页 502。",
        "phenomenon": {"description": "网关返回 502。", "evidence_ids": [bad_id]},
        "causes": [
            {
                "statement": "发布构建产物入口与启动命令不匹配。",
                "confidence": "high",
                "supporting_evidence": [bad_id],
                "opposing_evidence": [],
            }
        ],
        "missing_information": [],
        "manual_checks": ["核对发布制品。"],
    }
    responses = [
        _call("get_service_status", "gateway", START_A, END_A),
        {"action": "final", "report": bad_report},
    ]
    result = run_agent(
        pack_a, ScriptedMockModel(responses), clock=fake_clock
    )
    assert result.stop_reason == "invalid_report"
    assert result.validation_errors
    assert any("未收集" in error and bad_id in error for error in result.validation_errors)
    assert result.report_origin == "controller_fallback"
    assert result.report_valid is True
    assert result.report["verdict"] == "inconclusive"
    assert bad_id not in result.evidence_ids
    assert bad_id not in collect_cited_ids(result.report)
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)
    assert result.tool_calls == 1


@pytest.mark.parametrize(
    ("failure_kind", "expected_status", "expected_code", "expected_attempts"),
    [
        ("timeout", "timeout", "call_timeout", 1),
        ("tool_error", "error", "tool_error", 1),
        ("transient_error", "error", "transient_error", 2),
    ],
)
def test_tool_failures_are_observations_not_crashes(
    pack_a, fake_clock, failure_kind, expected_status, expected_code, expected_attempts
):
    def handler(arguments, default_runner):
        if failure_kind == "timeout":
            fake_clock.advance(3.0)
            return default_runner()
        if failure_kind == "tool_error":
            raise RuntimeError("boom")
        raise ToolTransientError("temporary")

    config = LoopConfig(call_timeout_s=1.0, total_timeout_s=20.0, max_retries=1)
    executor = ToolExecutor(
        pack_a,
        call_timeout_s=config.call_timeout_s,
        max_retries=config.max_retries,
        clock=fake_clock,
        handlers={"get_service_status": handler},
    )
    responses = [
        _call("get_service_status", "gateway", START_A, END_A),
        _empty_final("工具失败后没有获得证据。"),
    ]
    result = run_agent(
        pack_a,
        ScriptedMockModel(responses),
        config,
        clock=fake_clock,
        executor=executor,
    )
    assert result.stop_reason == "final_answer"
    assert result.report_origin == "model"
    assert len(result.steps) == 1
    step = result.steps[0]
    assert step["status"] == expected_status
    assert step["error_code"] == expected_code
    assert step["attempts"] == expected_attempts
    assert step["evidence"] == []
    assert step["evidence_ids"] == []
    assert result.evidence_ids == []
    assert result.report_valid is True


def test_total_timeout_stops_mid_run_and_uses_fallback(pack_a, fake_clock):
    def slow_success(arguments, default_runner):
        fake_clock.advance(3.0)
        return default_runner()

    config = LoopConfig(
        max_steps=6,
        total_timeout_s=5.0,
        call_timeout_s=10.0,
        max_retries=0,
    )
    executor = ToolExecutor(
        pack_a,
        call_timeout_s=config.call_timeout_s,
        max_retries=config.max_retries,
        clock=fake_clock,
        handlers={
            "get_service_status": slow_success,
            "query_application_logs": slow_success,
        },
    )
    responses = [
        _call("get_service_status", "gateway", START_A, END_A),
        _call("query_application_logs", "gateway", START_A, END_A, level="error"),
        _call("get_service_status", "web", START_A, END_A),
    ]
    result = run_agent(
        pack_a,
        ScriptedMockModel(responses),
        config,
        clock=fake_clock,
        executor=executor,
    )
    assert result.stop_reason == "total_timeout"
    assert "总耗时超过预算" in result.stop_detail
    assert result.tool_calls == 2
    assert len(result.steps) == 2
    assert len(result.model_responses) == 2
    assert result.report_origin == "controller_fallback"
    assert result.report_valid is True
    assert result.report["verdict"] == "inconclusive"
    assert set(collect_cited_ids(result.report)) <= set(result.evidence_ids)


def test_total_timeout_checked_after_slow_model_call(pack_a, fake_clock):
    def slow_model(context):
        fake_clock.advance(6.0)
        return json.dumps(_call("get_service_status", "gateway", START_A, END_A))

    result = run_agent(
        pack_a,
        ScriptedMockModel([slow_model]),
        LoopConfig(total_timeout_s=5.0),
        clock=fake_clock,
    )
    assert result.stop_reason == "total_timeout"
    assert result.steps == []
    assert result.tool_calls == 0
    assert result.model_responses
    assert result.report_origin == "controller_fallback"
    assert result.report_valid is True


def test_model_exception_stops_with_model_error(pack_a, fake_clock):
    def broken_model(context):
        raise RuntimeError("network down")

    result = run_agent(
        pack_a, ScriptedMockModel([broken_model]), clock=fake_clock
    )
    assert result.stop_reason == "model_error"
    assert "RuntimeError: network down" in result.stop_detail
    assert result.model_responses == []
    assert result.steps == []
    assert result.report_origin == "controller_fallback"
    assert result.report_valid is True


@pytest.mark.parametrize(
    "config",
    [
        LoopConfig(max_steps=0),
        LoopConfig(total_timeout_s=0),
        LoopConfig(call_timeout_s=0),
        LoopConfig(max_retries=-1),
        LoopConfig(max_steps=True),  # type: ignore[arg-type]
    ],
)
def test_invalid_loop_config_is_rejected(pack_a, config):
    with pytest.raises(ValueError):
        run_agent(pack_a, RuleBasedMockModel(), config)
