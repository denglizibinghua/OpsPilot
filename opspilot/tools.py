"""只读工具校验与执行器。

工具只能读取当前 FaultPack 的记录；参数按工具约定严格校验，
未知工具、越界时间和写入类请求都会被拒绝。
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import Any, Callable

from .models import (
    TOOL_NAMES,
    TOOL_TO_RECORD_KIND,
    FaultPack,
)
from .timeutil import parse_iso8601

ALLOWED_LOG_LEVELS = {"info", "warn", "error"}
ALLOWED_METRICS = {
    "cpu_usage_ratio",
    "memory_usage_mb",
    "restart_count",
    "error_rate",
    "disk_usage_ratio",
    "disk_free_mb",
    "connection_pool_wait_ratio",
    "db_pool_waiting",
    "cache_miss_ratio",
    "redis_error_rate",
    "request_latency_ms",
    "db_lock_wait_seconds",
    "thread_pool_active_ratio",
}
MAX_LOG_LIMIT = 20

REQUIRED_ARGUMENTS = {"service", "start", "end"}
OPTIONAL_ARGUMENTS: dict[str, set[str]] = {
    "get_service_status": set(),
    "query_application_logs": {"level", "limit", "source"},
    "get_resource_metrics": {"metric"},
    "get_deployment_history": set(),
}


class ToolValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ToolTransientError(RuntimeError):
    """模拟可重试的暂时性工具错误。"""


@dataclass
class ToolExecution:
    tool: str
    arguments: Any
    status: str
    error_code: str | None
    error: str | None
    summary: str
    evidence: list[dict[str, Any]]
    meta: dict[str, Any]
    attempts: int
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "arguments": self.arguments,
            "status": self.status,
            "error_code": self.error_code,
            "error": self.error,
            "summary": self.summary,
            "evidence": self.evidence,
            "meta": self.meta,
            "attempts": self.attempts,
            "elapsed_ms": self.elapsed_ms,
        }


class ToolExecutor:
    """在当前故障包上执行预定义的只读工具。"""

    def __init__(
        self,
        pack: FaultPack,
        *,
        call_timeout_s: float = 2.0,
        max_retries: int = 1,
        clock: Callable[[], float] | None = None,
        handlers: dict[str, Callable[[dict[str, Any], Callable[[], dict[str, Any]]], dict[str, Any]]]
        | None = None,
    ) -> None:
        if call_timeout_s <= 0:
            raise ValueError("call_timeout_s 必须大于 0")
        if max_retries < 0:
            raise ValueError("max_retries 不能为负数")
        self._pack = pack
        self._call_timeout_s = float(call_timeout_s)
        self._max_retries = int(max_retries)
        self._clock = clock or time.monotonic
        self._handlers = handlers or {}

    def execute(self, tool_name: Any, arguments: Any) -> ToolExecution:
        started = self._clock()
        if not isinstance(tool_name, str) or tool_name not in TOOL_NAMES:
            return self._rejected(
                tool_name,
                arguments,
                started,
                "unknown_tool",
                f"未知工具: {tool_name!r}；只允许预定义的只读工具。",
            )

        try:
            parsed = self._validate(tool_name, arguments)
        except ToolValidationError as exc:
            return self._rejected(
                tool_name, arguments, started, exc.code, exc.message
            )

        handler = self._handlers.get(tool_name)
        attempts = 0
        last_transient_error = ""

        while attempts < self._max_retries + 1:
            attempts += 1
            try:
                def default_runner() -> dict[str, Any]:
                    return self._execute_builtin(tool_name, parsed)

                result = (
                    handler(parsed, default_runner) if handler else default_runner()
                )
                elapsed = max(0.0, self._clock() - started)
                if elapsed > self._call_timeout_s:
                    return ToolExecution(
                        tool=tool_name,
                        arguments=copy.deepcopy(arguments),
                        status="timeout",
                        error_code="call_timeout",
                        error=(
                            f"工具调用耗时 {elapsed:.3f}s，超过单次超时 "
                            f"{self._call_timeout_s:.3f}s，结果已丢弃。"
                        ),
                        summary="工具调用超时，未采用本次结果。",
                        evidence=[],
                        meta={"attempts": attempts},
                        attempts=attempts,
                        elapsed_ms=round(elapsed * 1000, 3),
                    )
                if not isinstance(result, dict):
                    raise TypeError("工具返回结果必须是对象")
                summary = result.get("summary", "")
                evidence = result.get("evidence", [])
                meta = result.get("meta", {})
                if not isinstance(summary, str):
                    raise TypeError("工具返回的 summary 必须是字符串")
                if not isinstance(evidence, list) or not all(
                    isinstance(item, dict) and isinstance(item.get("id"), str)
                    for item in evidence
                ):
                    raise TypeError("工具返回的 evidence 必须是带 id 的对象列表")
                if not isinstance(meta, dict):
                    raise TypeError("工具返回的 meta 必须是对象")
                evidence_copy = copy.deepcopy(evidence)
                status = "ok" if evidence_copy else "empty"
                return ToolExecution(
                    tool=tool_name,
                    arguments=copy.deepcopy(arguments),
                    status=status,
                    error_code=None,
                    error=None,
                    summary=summary,
                    evidence=evidence_copy,
                    meta=copy.deepcopy(meta),
                    attempts=attempts,
                    elapsed_ms=round(elapsed * 1000, 3),
                )
            except ToolTransientError as exc:
                last_transient_error = str(exc)
                elapsed = max(0.0, self._clock() - started)
                if elapsed > self._call_timeout_s:
                    return ToolExecution(
                        tool=tool_name,
                        arguments=copy.deepcopy(arguments),
                        status="timeout",
                        error_code="call_timeout",
                        error=(
                            f"工具调用耗时 {elapsed:.3f}s，超过单次超时 "
                            f"{self._call_timeout_s:.3f}s，结果已丢弃。"
                        ),
                        summary="工具调用超时，未采用本次结果。",
                        evidence=[],
                        meta={"attempts": attempts},
                        attempts=attempts,
                        elapsed_ms=round(elapsed * 1000, 3),
                    )
                continue
            except Exception as exc:  # noqa: BLE001 - 工具失败不能拖垮控制器
                elapsed = max(0.0, self._clock() - started)
                return ToolExecution(
                    tool=tool_name,
                    arguments=copy.deepcopy(arguments),
                    status="error",
                    error_code="tool_error",
                    error=f"{type(exc).__name__}: {exc}",
                    summary="工具执行失败，未获得证据。",
                    evidence=[],
                    meta={"attempts": attempts},
                    attempts=attempts,
                    elapsed_ms=round(elapsed * 1000, 3),
                )

        elapsed = max(0.0, self._clock() - started)
        return ToolExecution(
            tool=tool_name,
            arguments=copy.deepcopy(arguments),
            status="error",
            error_code="transient_error",
            error=(
                f"工具连续 {attempts} 次暂时失败，已用尽重试次数 "
                f"{self._max_retries}: {last_transient_error}"
            ),
            summary="工具暂时不可用，有限重试后仍未成功。",
            evidence=[],
            meta={"attempts": attempts},
            attempts=attempts,
            elapsed_ms=round(elapsed * 1000, 3),
        )

    def _rejected(
        self,
        tool_name: Any,
        arguments: Any,
        started: float,
        code: str,
        message: str,
    ) -> ToolExecution:
        elapsed = max(0.0, self._clock() - started)
        return ToolExecution(
            tool=tool_name if isinstance(tool_name, str) else repr(tool_name),
            arguments=copy.deepcopy(arguments),
            status="rejected",
            error_code=code,
            error=message,
            summary=f"请求被拒绝：{message}",
            evidence=[],
            meta={},
            attempts=0,
            elapsed_ms=round(elapsed * 1000, 3),
        )

    def _validate(self, tool_name: str, arguments: Any) -> dict[str, Any]:
        allowed = REQUIRED_ARGUMENTS | OPTIONAL_ARGUMENTS[tool_name]
        if not isinstance(arguments, dict):
            raise ToolValidationError(
                "invalid_arguments", "arguments 必须是 JSON 对象"
            )
        unknown = set(arguments) - allowed
        if unknown:
            names = "、".join(sorted(unknown))
            raise ToolValidationError(
                "unknown_argument", f"工具 {tool_name} 不接受字段: {names}"
            )
        missing = REQUIRED_ARGUMENTS - set(arguments)
        if missing:
            names = "、".join(sorted(missing))
            raise ToolValidationError(
                "missing_argument", f"工具 {tool_name} 缺少必填字段: {names}"
            )

        service = arguments["service"]
        if not isinstance(service, str) or not service.strip():
            raise ToolValidationError("invalid_service", "service 必须是非空字符串")
        if service not in self._pack.services:
            raise ToolValidationError(
                "unknown_service",
                f"服务 {service!r} 不在当前故障包声明的服务列表中",
            )

        start_text = arguments["start"]
        end_text = arguments["end"]
        try:
            start_dt = parse_iso8601(start_text)
            end_dt = parse_iso8601(end_text)
        except (ValueError, TypeError) as exc:
            raise ToolValidationError(
                "invalid_time_format",
                f"start/end 必须是带时区的 ISO 8601 时间: {exc}",
            ) from exc
        if start_dt >= end_dt:
            raise ToolValidationError(
                "invalid_time_range", "start 必须早于 end"
            )
        if (
            start_dt < self._pack.allowed_start
            or end_dt > self._pack.allowed_end
        ):
            raise ToolValidationError(
                "time_range_out_of_bounds",
                (
                    "查询时间范围超出当前故障包允许范围 "
                    f"{self._pack.allowed_time_range['start']} 至 "
                    f"{self._pack.allowed_time_range['end']}"
                ),
            )

        parsed: dict[str, Any] = {
            "service": service,
            "start_text": start_text.strip(),
            "end_text": end_text.strip(),
            "start_dt": start_dt,
            "end_dt": end_dt,
        }

        if "level" in arguments:
            level = arguments["level"]
            if not isinstance(level, str) or level not in ALLOWED_LOG_LEVELS:
                raise ToolValidationError(
                    "invalid_level",
                    f"level 必须是 {sorted(ALLOWED_LOG_LEVELS)} 之一",
                )
            parsed["level"] = level

        if "limit" in arguments:
            limit = arguments["limit"]
            if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit < 1
                or limit > MAX_LOG_LIMIT
            ):
                raise ToolValidationError(
                    "invalid_limit",
                    f"limit 必须是 1 到 {MAX_LOG_LIMIT} 之间的整数",
                )
            parsed["limit"] = limit

        if "metric" in arguments:
            metric = arguments["metric"]
            if not isinstance(metric, str) or metric not in ALLOWED_METRICS:
                raise ToolValidationError(
                    "invalid_metric",
                    f"metric 必须是 {sorted(ALLOWED_METRICS)} 之一",
                )
            parsed["metric"] = metric

        if "source" in arguments:
            source = arguments["source"]
            if (
                not isinstance(source, str)
                or not source.strip()
                or len(source) > 120
            ):
                raise ToolValidationError(
                    "invalid_source", "source 必须是 1 到 120 个字符的非空字符串"
                )
            parsed["source"] = source.strip()

        return parsed

    def _execute_builtin(
        self, tool_name: str, parsed: dict[str, Any]
    ) -> dict[str, Any]:
        kind = TOOL_TO_RECORD_KIND[tool_name]
        service = parsed["service"]
        start_dt = parsed["start_dt"]
        end_dt = parsed["end_dt"]

        matched = [
            record
            for record in self._pack.records
            if record.kind == kind
            and record.fields.get("service") == service
            and start_dt <= record.ts <= end_dt
        ]

        if tool_name == "query_application_logs" and "level" in parsed:
            matched = [
                record
                for record in matched
                if record.fields.get("level") == parsed["level"]
            ]
        if tool_name == "query_application_logs" and "source" in parsed:
            matched = [
                record for record in matched if record.source == parsed["source"]
            ]
        if tool_name == "get_resource_metrics" and "metric" in parsed:
            matched = [
                record
                for record in matched
                if record.fields.get("name") == parsed["metric"]
            ]

        matched.sort(key=lambda record: (record.ts, record.id))
        total_matched = len(matched)
        truncated = False
        selected = matched
        if tool_name == "query_application_logs":
            limit = parsed.get("limit", MAX_LOG_LIMIT)
            if total_matched > limit:
                selected = matched[:limit]
                truncated = True

        evidence = [copy.deepcopy(record.to_dict()) for record in selected]
        window = f"{parsed['start_text']} 至 {parsed['end_text']}"

        if tool_name == "get_service_status":
            if evidence:
                latest = evidence[-1]
                summary = (
                    f"找到 {len(evidence)} 条 {service} 状态记录；"
                    f"最新状态为 {latest.get('state')}（{latest.get('timestamp')}）。"
                )
            else:
                summary = f"{service} 在 {window} 内没有状态记录。"
        elif tool_name == "query_application_logs":
            level_label = parsed.get("level", "全部级别")
            source_label = (
                f"，来源 {parsed['source']}" if "source" in parsed else ""
            )
            if total_matched:
                summary = (
                    f"找到 {total_matched} 条 {service} 的 {level_label} 日志"
                    f"{source_label}，"
                    f"返回 {len(evidence)} 条"
                    + ("（超出 limit，已截断）" if truncated else "")
                    + "。"
                )
            else:
                summary = (
                    f"{service} 在 {window} 内没有 {level_label} 日志记录"
                    f"{source_label}。"
                )
        elif tool_name == "get_resource_metrics":
            metric_label = parsed.get("metric", "全部")
            if evidence:
                summary = (
                    f"找到 {len(evidence)} 条 {service} 的 {metric_label} 指标记录。"
                )
            else:
                summary = (
                    f"{service} 在 {window} 内没有 {metric_label} 指标记录。"
                )
        else:
            if evidence:
                versions = "、".join(
                    str(item.get("version")) for item in evidence
                )
                summary = (
                    f"找到 {len(evidence)} 条 {service} 的发布记录；版本: {versions}。"
                )
            else:
                summary = f"{service} 在 {window} 内没有发布记录。"

        return {
            "summary": summary,
            "evidence": evidence,
            "meta": {
                "total_matched": total_matched,
                "returned": len(evidence),
                "truncated": truncated,
            },
        }
