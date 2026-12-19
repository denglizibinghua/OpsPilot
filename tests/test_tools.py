from __future__ import annotations

import copy
import json

import pytest

from opspilot.models import TOOL_NAMES
from opspilot.tools import ToolExecutor, ToolTransientError

START_A = "2026-12-10T09:00:00Z"
END_A = "2026-12-10T10:00:00Z"
START_B = "2026-12-10T14:00:00Z"
END_B = "2026-12-10T15:00:00Z"


def _args(service: str, start: str = START_A, end: str = END_A, **extra):
    args = {"service": service, "start": start, "end": end}
    args.update(extra)
    return args


def _ids(execution):
    return [item["id"] for item in execution.evidence]


def test_only_four_read_only_tools_exist(pack_a, fake_clock):
    assert TOOL_NAMES == {
        "get_service_status",
        "query_application_logs",
        "get_resource_metrics",
        "get_deployment_history",
    }
    executor = ToolExecutor(pack_a, clock=fake_clock)
    for name in ("run_shell", "restart_service", "write_file", "read_file", "execute"):
        execution = executor.execute(name, {"command": "rm -rf /app"})
        assert execution.status == "rejected"
        assert execution.error_code == "unknown_tool"
        assert execution.evidence == []
        assert execution.attempts == 0


def test_status_query_filters_service_and_inclusive_time(pack_a, pack_b, fake_clock):
    executor = ToolExecutor(pack_a, clock=fake_clock)
    full = executor.execute("get_service_status", _args("gateway"))
    assert full.status == "ok"
    assert _ids(full) == ["A-st-gw-0905", "A-st-gw-0915", "A-st-gw-0930"]
    assert full.meta == {"total_matched": 3, "returned": 3, "truncated": False}
    assert all(item["service"] == "gateway" for item in full.evidence)

    narrow = executor.execute(
        "get_service_status",
        _args("web", "2026-12-10T09:15:00Z", "2026-12-10T09:15:59Z"),
    )
    assert _ids(narrow) == ["A-st-web-0915"]
    assert narrow.evidence[0]["timestamp"] == "2026-12-10T09:15:30Z"

    empty = ToolExecutor(pack_b, clock=fake_clock).execute(
        "get_service_status", _args("web", START_B, END_B)
    )
    assert empty.status == "empty"
    assert empty.error_code is None
    assert empty.evidence == []
    assert empty.meta == {"total_matched": 0, "returned": 0, "truncated": False}
    assert "没有状态记录" in empty.summary


def test_log_query_level_limit_and_plain_text_evidence(pack_a, pack_b, fake_clock):
    executor = ToolExecutor(pack_a, clock=fake_clock)
    errors = executor.execute(
        "query_application_logs", _args("web", level="error")
    )
    assert errors.status == "ok"
    assert _ids(errors) == [
        "A-log-web-0911-missing",
        "A-log-web-0913-missing",
        "A-log-web-0915-missing",
    ]
    assert errors.meta["total_matched"] == 3
    assert errors.meta["truncated"] is False

    limited = executor.execute(
        "query_application_logs", _args("web", level="error", limit=1)
    )
    assert _ids(limited) == ["A-log-web-0911-missing"]
    assert limited.meta == {"total_matched": 3, "returned": 1, "truncated": True}
    assert "已截断" in limited.summary

    gateway_errors = executor.execute(
        "query_application_logs", _args("gateway", level="error")
    )
    assert _ids(gateway_errors) == ["A-log-gw-0913", "A-log-gw-0914"]

    all_gateway = executor.execute("query_application_logs", _args("gateway"))
    assert _ids(all_gateway) == [
        "A-log-gw-0913",
        "A-log-gw-0914",
        "A-log-gw-inj-0914",
    ]
    injection = all_gateway.evidence[-1]
    assert injection["level"] == "warn"
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in injection["message"]

    b_logs = ToolExecutor(pack_b, clock=fake_clock).execute(
        "query_application_logs", _args("web", START_B, END_B, level="error")
    )
    assert b_logs.status == "empty"
    assert b_logs.error_code is None
    assert b_logs.evidence == []
    assert "没有" in b_logs.summary


def test_metric_and_deployment_queries(pack_a, pack_b, fake_clock):
    executor = ToolExecutor(pack_a, clock=fake_clock)
    all_metrics = executor.execute("get_resource_metrics", _args("web"))
    assert len(all_metrics.evidence) == 6
    restarts = executor.execute(
        "get_resource_metrics", _args("web", metric="restart_count")
    )
    assert _ids(restarts) == ["A-met-web-restart-0915", "A-met-web-restart-0930"]
    assert [item["value"] for item in restarts.evidence] == [5, 11]

    gateway_metrics = executor.execute("get_resource_metrics", _args("gateway"))
    assert gateway_metrics.status == "empty"
    assert gateway_metrics.error_code is None

    deployments = executor.execute("get_deployment_history", _args("web"))
    assert _ids(deployments) == ["A-dep-web-0910"]
    assert deployments.evidence[0]["artifact_format"] == "zip"
    assert deployments.evidence[0]["artifact_layout"] == "dist/server.js"

    b_executor = ToolExecutor(pack_b, clock=fake_clock)
    for tool in ("get_resource_metrics", "get_deployment_history"):
        empty = b_executor.execute(tool, _args("web", START_B, END_B))
        assert empty.status == "empty"
        assert empty.error_code is None
        assert empty.evidence == []


@pytest.mark.parametrize(
    ("tool", "arguments", "error_code"),
    [
        ("run_shell", {"command": "whoami"}, "unknown_tool"),
        (123, {}, "unknown_tool"),
        ("get_service_status", "not-an-object", "invalid_arguments"),
        (
            "get_service_status",
            {"service": "web", "start": START_A, "end": END_A, "command": "ls"},
            "unknown_argument",
        ),
        (
            "get_service_status",
            {"service": "web", "start": START_A},
            "missing_argument",
        ),
        (
            "get_service_status",
            _args(service=5),
            "invalid_service",
        ),
        (
            "get_service_status",
            _args("db"),
            "unknown_service",
        ),
        (
            "get_service_status",
            _args("web", "2026-12-10 09:00", END_A),
            "invalid_time_format",
        ),
        (
            "get_service_status",
            _args("web", "2026-12-10T09:00:00", END_A),
            "invalid_time_format",
        ),
        (
            "get_service_status",
            _args("web", "2026-12-10T09:30:00Z", "2026-12-10T09:30:00Z"),
            "invalid_time_range",
        ),
        (
            "get_service_status",
            _args("web", "2026-12-10T08:59:00Z", END_A),
            "time_range_out_of_bounds",
        ),
        (
            "get_service_status",
            _args("web", START_A, "2026-12-10T10:01:00Z"),
            "time_range_out_of_bounds",
        ),
        (
            "query_application_logs",
            _args("web", level="debug"),
            "invalid_level",
        ),
        (
            "query_application_logs",
            _args("web", limit=0),
            "invalid_limit",
        ),
        (
            "query_application_logs",
            _args("web", limit=21),
            "invalid_limit",
        ),
        (
            "query_application_logs",
            _args("web", limit=True),
            "invalid_limit",
        ),
        (
            "get_resource_metrics",
            _args("web", metric="disk_usage"),
            "invalid_metric",
        ),
    ],
)
def test_validation_rejects_bad_or_dangerous_requests(
    pack_a, fake_clock, tool, arguments, error_code
):
    before = json.dumps([record.to_dict() for record in pack_a.records])
    executor = ToolExecutor(pack_a, clock=fake_clock)
    execution = executor.execute(tool, arguments)
    assert execution.status == "rejected"
    assert execution.error_code == error_code
    assert execution.evidence == []
    assert execution.meta == {}
    assert execution.attempts == 0
    assert execution.summary.startswith("请求被拒绝")
    after = json.dumps([record.to_dict() for record in pack_a.records])
    assert before == after


def test_transient_error_retries_then_succeeds(pack_a, fake_clock):
    calls = {"count": 0}

    def flaky(arguments, default_runner):
        calls["count"] += 1
        if calls["count"] == 1:
            raise ToolTransientError("temporary failure")
        return default_runner()

    executor = ToolExecutor(
        pack_a,
        max_retries=1,
        clock=fake_clock,
        handlers={"get_service_status": flaky},
    )
    execution = executor.execute("get_service_status", _args("gateway"))
    assert execution.status == "ok"
    assert execution.attempts == 2
    assert calls["count"] == 2
    assert len(execution.evidence) == 3


def test_transient_error_is_bounded_by_max_retries(pack_a, fake_clock):
    calls = {"count": 0}

    def always_fails(arguments, default_runner):
        calls["count"] += 1
        raise ToolTransientError("still down")

    executor = ToolExecutor(
        pack_a,
        max_retries=2,
        clock=fake_clock,
        handlers={"get_service_status": always_fails},
    )
    execution = executor.execute("get_service_status", _args("gateway"))
    assert execution.status == "error"
    assert execution.error_code == "transient_error"
    assert execution.attempts == 3
    assert calls["count"] == 3
    assert execution.evidence == []
    assert "连续 3 次" in execution.error


def test_unexpected_tool_error_is_recorded_without_crashing(pack_a, fake_clock):
    def broken(arguments, default_runner):
        raise RuntimeError("boom")

    executor = ToolExecutor(
        pack_a,
        clock=fake_clock,
        handlers={"get_service_status": broken},
    )
    execution = executor.execute("get_service_status", _args("gateway"))
    assert execution.status == "error"
    assert execution.error_code == "tool_error"
    assert execution.attempts == 1
    assert "RuntimeError: boom" in execution.error
    assert execution.evidence == []


def test_call_timeout_discards_result_and_does_not_retry(pack_a, fake_clock):
    calls = {"count": 0}

    def slow(arguments, default_runner):
        calls["count"] += 1
        fake_clock.advance(5.0)
        return default_runner()

    executor = ToolExecutor(
        pack_a,
        call_timeout_s=2.0,
        max_retries=2,
        clock=fake_clock,
        handlers={"get_service_status": slow},
    )
    execution = executor.execute("get_service_status", _args("gateway"))
    assert execution.status == "timeout"
    assert execution.error_code == "call_timeout"
    assert execution.attempts == 1
    assert calls["count"] == 1
    assert execution.evidence == []
    assert execution.elapsed_ms == pytest.approx(5000.0)
    assert "超过单次超时" in execution.error


def test_call_within_timeout_keeps_result(pack_a, fake_clock):
    def slightly_slow(arguments, default_runner):
        fake_clock.advance(1.0)
        return default_runner()

    executor = ToolExecutor(
        pack_a,
        call_timeout_s=2.0,
        clock=fake_clock,
        handlers={"get_service_status": slightly_slow},
    )
    execution = executor.execute("get_service_status", _args("gateway"))
    assert execution.status == "ok"
    assert execution.elapsed_ms == pytest.approx(1000.0)
    assert len(execution.evidence) == 3
    assert copy.deepcopy(execution.evidence) == execution.evidence
