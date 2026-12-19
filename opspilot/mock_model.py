"""离线模拟模型：基于观察结果做确定性决策，不访问网络或文件系统。"""

from __future__ import annotations

import json
from typing import Any, Iterable

from .diagnosis import ENTRYPOINT_FAILURE_MARKERS, HEALTHY_STATES, diagnose_evidence


def _ordered_unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _call_tool(tool: str, service: str, start: str, end: str, **extra: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {"service": service, "start": start, "end": end}
    arguments.update(extra)
    return {"action": "call_tool", "tool": tool, "arguments": arguments}


def _final(report: dict[str, Any]) -> dict[str, Any]:
    return {"action": "final", "report": report}


def _pick_services(services: list[str]) -> tuple[str, str]:
    gateway = "gateway" if "gateway" in services else services[0]
    candidates = [name for name in services if name != gateway]
    backend = "web" if "web" in candidates else (candidates[0] if candidates else gateway)
    return gateway, backend


def _argument_service(obs: dict[str, Any]) -> str | None:
    args = obs.get("arguments")
    if isinstance(args, dict) and isinstance(args.get("service"), str):
        return args["service"]
    return None


def _requested(observations: list[dict[str, Any]], tool: str, service: str) -> bool:
    return any(
        obs.get("tool") == tool and _argument_service(obs) == service
        for obs in observations
    )


def _evidence(
    observations: list[dict[str, Any]], tool: str, service: str
) -> list[dict[str, Any]]:
    for obs in reversed(observations):
        if obs.get("tool") == tool and _argument_service(obs) == service:
            if obs.get("status") != "ok":
                return []
            items = obs.get("evidence")
            return items if isinstance(items, list) else []
    return []


def _abnormal_states(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        record
        for record in records
        if record.get("state") not in HEALTHY_STATES
    ]


def _is_entrypoint_failure(record: dict[str, Any]) -> bool:
    if record.get("kind") != "log":
        return False
    message = str(record.get("message", "")).lower()
    return any(marker in message for marker in ENTRYPOINT_FAILURE_MARKERS)


def _collect_records(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    records: list[dict[str, Any]] = []
    for obs in observations:
        items = obs.get("evidence")
        if not isinstance(items, list):
            continue
        for record in items:
            if not isinstance(record, dict):
                continue
            record_id = record.get("id")
            if not isinstance(record_id, str) or record_id in seen:
                continue
            seen.add(record_id)
            records.append(record)
    return records


class RuleBasedMockModel:
    """确定性的离线模拟模型：根据已收集证据选择下一步检查。"""

    name = "rule-mock-v1"

    def respond(self, context: dict[str, Any]) -> str:
        action = self._decide(context)
        return json.dumps(action, ensure_ascii=False, separators=(",", ":"))

    def _decide(self, context: dict[str, Any]) -> dict[str, Any]:
        task = context["task"]
        observations: list[dict[str, Any]] = context.get("observations", [])
        window = task["allowed_time_range"]
        start, end = window["start"], window["end"]
        services = list(task.get("services") or ["gateway"])
        gateway, backend = _pick_services(services)

        if not _requested(observations, "get_service_status", gateway):
            return _call_tool("get_service_status", gateway, start, end)

        gateway_status = _evidence(observations, "get_service_status", gateway)
        gateway_abnormal = _abnormal_states(gateway_status)
        if gateway_abnormal and not _requested(
            observations, "query_application_logs", gateway
        ):
            return _call_tool(
                "query_application_logs", gateway, start, end, level="error"
            )

        if not _requested(observations, "get_service_status", backend):
            return _call_tool("get_service_status", backend, start, end)

        backend_status = _evidence(observations, "get_service_status", backend)
        backend_healthy = bool(backend_status) and all(
            record.get("state") in HEALTHY_STATES for record in backend_status
        )

        if backend_healthy:
            if not _requested(observations, "get_resource_metrics", backend):
                return _call_tool("get_resource_metrics", backend, start, end)
            if not _requested(observations, "get_deployment_history", backend):
                return _call_tool("get_deployment_history", backend, start, end)
            return _final(self._build_final(context))

        if not _requested(observations, "query_application_logs", backend):
            return _call_tool(
                "query_application_logs", backend, start, end, level="error"
            )

        backend_logs = _evidence(observations, "query_application_logs", backend)
        fatal_logs = [record for record in backend_logs if _is_entrypoint_failure(record)]
        if fatal_logs:
            if not _requested(observations, "get_deployment_history", backend):
                return _call_tool("get_deployment_history", backend, start, end)
            return _final(self._build_final(context))

        if not _requested(observations, "get_resource_metrics", backend):
            return _call_tool("get_resource_metrics", backend, start, end)

        report = self._build_final(context)
        if report.get("verdict") in {"confirmed", "no_fault"}:
            return _final(report)

        if not _requested(observations, "get_deployment_history", backend):
            return _call_tool("get_deployment_history", backend, start, end)
        return _final(self._build_final(context))

    def _build_final(self, context: dict[str, Any]) -> dict[str, Any]:
        task = context["task"]
        records = _collect_records(context.get("observations", []))
        services = list(task.get("services") or [])
        return diagnose_evidence(records, services)


class ScriptedMockModel:
    """按脚本顺序返回预设响应，用于测试边界路径与回放。"""

    def __init__(self, responses: Iterable[Any], *, name: str = "scripted-mock") -> None:
        self.responses = list(responses)
        self.name = name
        self.index = 0

    def respond(self, context: dict[str, Any]) -> Any:
        if self.index >= len(self.responses):
            raise RuntimeError("脚本化模拟模型没有更多响应")
        item = self.responses[self.index]
        self.index += 1
        if callable(item):
            return item(context)
        if isinstance(item, str):
            return item
        return json.dumps(item, ensure_ascii=False)
