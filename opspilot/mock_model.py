"""离线模拟模型：基于观察结果做确定性决策，不访问网络或文件系统。"""

from __future__ import annotations

import json
from typing import Any, Callable, Iterable

HEALTHY_STATES = {"healthy", "running", "ready", "ok"}
ENTRYPOINT_FAILURE_MARKERS = (
    "cannot find module",
    "module_not_found",
    "entrypoint",
    "no such file or directory",
)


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


def _last_obs(
    observations: list[dict[str, Any]], tool: str, service: str
) -> dict[str, Any] | None:
    for obs in reversed(observations):
        if obs.get("tool") == tool and _argument_service(obs) == service:
            return obs
    return None


def _evidence(observations: list[dict[str, Any]], tool: str, service: str) -> list[dict[str, Any]]:
    obs = _last_obs(observations, tool, service)
    if not obs or obs.get("status") != "ok":
        return []
    items = obs.get("evidence")
    return items if isinstance(items, list) else []


def _ids(records: Iterable[dict[str, Any]]) -> list[str]:
    return _ordered_unique(
        record["id"]
        for record in records
        if isinstance(record, dict) and isinstance(record.get("id"), str)
    )


def _all_collected_ids(observations: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for obs in observations:
        items = obs.get("evidence")
        if isinstance(items, list):
            ids.extend(
                item["id"]
                for item in items
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            )
    return _ordered_unique(ids)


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
            return _final(self._build_final(context, gateway, backend))

        if not _requested(observations, "query_application_logs", backend):
            return _call_tool(
                "query_application_logs", backend, start, end, level="error"
            )

        backend_logs = _evidence(observations, "query_application_logs", backend)
        fatal_logs = [record for record in backend_logs if _is_entrypoint_failure(record)]
        if fatal_logs:
            if not _requested(observations, "get_deployment_history", backend):
                return _call_tool("get_deployment_history", backend, start, end)
            return _final(self._build_final(context, gateway, backend))

        if not _requested(observations, "get_resource_metrics", backend):
            return _call_tool("get_resource_metrics", backend, start, end)
        if not _requested(observations, "get_deployment_history", backend):
            return _call_tool("get_deployment_history", backend, start, end)
        return _final(self._build_final(context, gateway, backend))

    def _build_final(
        self,
        context: dict[str, Any],
        gateway: str,
        backend: str,
    ) -> dict[str, Any]:
        observations: list[dict[str, Any]] = context.get("observations", [])
        all_ids = _all_collected_ids(observations)

        gateway_status = _evidence(observations, "get_service_status", gateway)
        gateway_abnormal = _abnormal_states(gateway_status)
        gateway_logs = _evidence(observations, "query_application_logs", gateway)

        backend_status = _evidence(observations, "get_service_status", backend)
        backend_abnormal = _abnormal_states(backend_status)
        backend_logs = _evidence(observations, "query_application_logs", backend)
        fatal_logs = [record for record in backend_logs if _is_entrypoint_failure(record)]
        backend_metrics = _evidence(observations, "get_resource_metrics", backend)
        deployments = _evidence(observations, "get_deployment_history", backend)

        gateway_ids = _ids(gateway_abnormal) or _ids(gateway_status)
        gateway_log_ids = _ids(gateway_logs)
        backend_abnormal_ids = _ids(backend_abnormal)
        fatal_log_ids = _ids(fatal_logs)
        deployment_ids = _ids(deployments)

        launch_record = None
        for record in deployments:
            if record.get("artifact_layout") or record.get("start_command"):
                launch_record = record
        if fatal_logs and deployment_ids and backend_abnormal_ids and launch_record:
            artifact = launch_record.get("artifact", "构建产物")
            layout = launch_record.get("artifact_layout", "与启动命令不一致的目录")
            command = (
                launch_record.get("start_command")
                or launch_record.get("entrypoint", "原启动命令")
            )
            previous = launch_record.get("previous_version", "上一个稳定版本")
            supporting_ids = _ordered_unique(
                fatal_log_ids
                + deployment_ids
                + backend_abnormal_ids
            )
            phenomenon_ids = _ordered_unique(
                gateway_ids + gateway_log_ids + backend_abnormal_ids
            )
            return {
                "verdict": "confirmed",
                "summary": (
                    f"首页 502 的根因指向发布构建产物入口与启动命令不匹配：{backend} "
                    f"启动时报入口模块缺失并反复退出，{gateway} 因没有可用的 {backend} 实例而返回 502。"
                ),
                "phenomenon": {
                    "description": (
                        f"{gateway} 在故障时段对首页 / 与 /home 返回 502，失败请求集中在上游 "
                        f"{backend}；{backend} 没有就绪实例并反复退出。"
                    ),
                    "evidence_ids": phenomenon_ids,
                },
                "causes": [
                    {
                        "statement": (
                            f"发布构建产物入口与启动命令不匹配：{artifact} 的入口位于 {layout}，"
                            f"而服务仍按 {command} 启动，导致 {backend} 启动日志报入口文件缺失"
                            f"（MODULE_NOT_FOUND）并反复退出；{gateway} 因此返回 502。"
                        ),
                        "confidence": "high",
                        "supporting_evidence": supporting_ids,
                        "opposing_evidence": [],
                    }
                ],
                "missing_information": [],
                "manual_checks": [
                    (
                        f"核对发布制品 {artifact} 解压后的目录结构，确认入口 {layout} "
                        f"与启动命令 {command} 是否一致。"
                    ),
                    (
                        "在隔离环境用同一制品复现一次启动，验证是否出现相同的入口缺失错误"
                        "（仅人工验证，助手不执行变更）。"
                    ),
                    (
                        f"人工评估后按变更流程回退到 {previous}，并观察 {gateway} 的 502 是否恢复。"
                    ),
                    "修复打包布局或启动命令后，先在预发环境验证再发布。",
                ],
            }

        gateway_anomaly_ids = _ordered_unique(gateway_ids + gateway_log_ids)
        phenomenon_ids = gateway_anomaly_ids or all_ids
        has_gateway_anomaly = bool(gateway_anomaly_ids)

        if has_gateway_anomaly:
            description = (
                f"{gateway} 在故障时段对首页 / 与 /home 返回 502，失败请求集中在上游 {backend}。"
            )
            if any(
                [backend_status, backend_logs, backend_metrics, deployments]
            ):
                description += (
                    f" 已收集到部分 {backend} 证据，但不足以确认根因。"
                )
            else:
                description += f" 目前没有任何 {backend} 侧证据，暂时无法确认根因，也不能套用其他场景的结论。"
        else:
            description = "已收集到部分证据，但不足以确认根因。"

        missing: list[str] = []
        if not backend_status:
            missing.append(
                f"{backend} 服务在故障时段的状态快照（是否重启、退出或不可用）"
            )
        if not fatal_logs:
            missing.append(f"{backend} 应用启动日志与错误日志")
        if not backend_metrics:
            missing.append(f"{backend} 资源指标（重启次数、CPU、内存）")
        if not deployments:
            missing.append(
                f"{backend} 最近的发布/变更记录（部署版本、制品与配置变化）"
            )
        if not missing:
            missing.append("能够区分不同根因的关键证据（完整日志、状态与变更记录）")

        return {
            "verdict": "inconclusive",
            "summary": (
                "暂时无法确认首页 502 的根因：当前只观察到网关异常"
                f"（失败集中在上游 {backend}），缺少定位根因所需的 {backend} 侧证据。"
                if has_gateway_anomaly and not any(
                    [backend_status, backend_logs, backend_metrics, deployments]
                )
                else "暂时无法确认首页 502 的根因：现有证据不足以排除其他可能。"
            ),
            "phenomenon": {
                "description": description,
                "evidence_ids": phenomenon_ids,
            },
            "causes": [],
            "missing_information": missing,
            "manual_checks": [
                f"在不改动服务的前提下，查看 {backend} 实例状态与最近退出记录。",
                f"收集 {backend} 在故障时段的启动日志与错误日志。",
                f"查看 {backend} 资源指标（重启次数、CPU、内存）及最近发布/变更记录。",
                "补齐证据后重新运行诊断。",
            ],
        }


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
