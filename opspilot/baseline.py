"""O0 对照组：固定顺序查询 + 规则分类，输出带证据编号的报告。"""

from __future__ import annotations

import copy
import time
from typing import Any, Callable

from .loop import RunResult, build_usage, make_task_id
from .models import FaultPack
from .report import build_fallback_report, validate_report
from .tools import ToolExecutor

HEALTHY_STATES = {"healthy", "running", "ready", "ok"}
ENTRYPOINT_MARKERS = (
    "cannot find module",
    "module_not_found",
    "entrypoint",
    "no such file or directory",
)


def _pick_services(services: tuple[str, ...]) -> tuple[str, str]:
    gateway = "gateway" if "gateway" in services else services[0]
    candidates = [name for name in services if name != gateway]
    backend = "web" if "web" in candidates else (candidates[0] if candidates else gateway)
    return gateway, backend


def _ids(records: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(record["id"] for record in records))


def _evidence_from_steps(
    steps: list[dict[str, Any]], tool: str, service: str
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for step in steps:
        args = step.get("arguments")
        if (
            step.get("tool") == tool
            and isinstance(args, dict)
            and args.get("service") == service
            and step.get("status") == "ok"
        ):
            items.extend(step.get("evidence", []))
    return items


def _is_fatal(record: dict[str, Any]) -> bool:
    message = str(record.get("message", "")).lower()
    return record.get("kind") == "log" and any(
        marker in message for marker in ENTRYPOINT_MARKERS
    )


def _build_baseline_report(
    gateway: str, backend: str, steps: list[dict[str, Any]]
) -> dict[str, Any]:
    gw_status = _evidence_from_steps(steps, "get_service_status", gateway)
    gw_logs = _evidence_from_steps(steps, "query_application_logs", gateway)
    be_status = _evidence_from_steps(steps, "get_service_status", backend)
    be_logs = _evidence_from_steps(steps, "query_application_logs", backend)
    be_metrics = _evidence_from_steps(steps, "get_resource_metrics", backend)
    be_deploys = _evidence_from_steps(steps, "get_deployment_history", backend)

    gw_abnormal = [item for item in gw_status if item.get("state") not in HEALTHY_STATES]
    be_abnormal = [item for item in be_status if item.get("state") not in HEALTHY_STATES]
    fatal_logs = [item for item in be_logs if _is_fatal(item)]
    launch_record = next(
        (
            item
            for item in be_deploys
            if item.get("artifact_layout") or item.get("start_command")
        ),
        None,
    )

    gw_anomaly_ids = _ids(gw_abnormal + gw_logs)
    if fatal_logs and be_abnormal and launch_record is not None:
        artifact = launch_record.get("artifact", "构建产物")
        layout = launch_record.get("artifact_layout", "未知目录")
        command = (
            launch_record.get("start_command")
            or launch_record.get("entrypoint", "原启动命令")
        )
        previous = launch_record.get("previous_version", "上一个稳定版本")
        supporting = list(
            dict.fromkeys(_ids(fatal_logs) + _ids(be_deploys) + _ids(be_abnormal))
        )
        phenomenon_ids = list(
            dict.fromkeys((_ids(gw_abnormal) or _ids(gw_status)) + _ids(gw_logs) + _ids(be_abnormal))
        )
        return {
            "verdict": "confirmed",
            "summary": (
                f"固定规则判定：发布构建产物入口与启动命令不匹配，导致 {backend} 反复退出、"
                f"{gateway} 对首页返回 502。"
            ),
            "phenomenon": {
                "description": (
                    f"{gateway} 对首页 / 与 /home 返回 502；{backend} 无就绪实例并反复重启。"
                ),
                "evidence_ids": phenomenon_ids,
            },
            "causes": [
                {
                    "statement": (
                        f"发布构建产物入口与启动命令不匹配：{artifact} 的入口位于 {layout}，"
                        f"而启动命令为 {command}，导致 {backend} 启动报入口缺失（MODULE_NOT_FOUND）"
                        f"并反复退出，{gateway} 因而返回 502。"
                    ),
                    "confidence": "high",
                    "supporting_evidence": supporting,
                    "opposing_evidence": [],
                }
            ],
            "missing_information": [],
            "manual_checks": [
                f"核对发布制品 {artifact} 解压后的目录结构，确认入口 {layout} 与启动命令 {command} 是否一致。",
                "在隔离环境用同一制品复现启动过程，确认是否出现相同的入口缺失错误。",
                f"人工评估后按变更流程回退到 {previous}，再观察 {gateway} 的 502 是否恢复。",
                "修复打包布局或启动命令后先在预发环境验证。",
            ],
        }

    any_backend_evidence = bool(be_status or be_logs or be_metrics or be_deploys)
    if gw_anomaly_ids and not any_backend_evidence:
        return {
            "verdict": "inconclusive",
            "summary": (
                f"暂时无法确认首页 502 的根因：固定流程只看到 {gateway} 异常"
                f"（失败集中在上游 {backend}），缺少 {backend} 侧证据。"
            ),
            "phenomenon": {
                "description": (
                    f"{gateway} 在故障时段对首页 / 与 /home 返回 502，失败请求集中在上游 {backend}；"
                    f"当前没有 {backend} 侧证据，不能照搬其他场景的结论。"
                ),
                "evidence_ids": gw_anomaly_ids,
            },
            "causes": [],
            "missing_information": [
                f"{backend} 服务在故障时段的状态快照（是否重启、退出或不可用）",
                f"{backend} 应用启动日志与错误日志",
                f"{backend} 资源指标（重启次数、CPU、内存）",
                f"{backend} 最近的发布/变更记录（部署版本、制品与配置变化）",
            ],
            "manual_checks": [
                f"在不改动服务的前提下，查看 {backend} 实例状态与最近退出记录。",
                f"收集 {backend} 在故障时段的启动日志与错误日志。",
                f"查看 {backend} 资源指标（重启次数、CPU、内存）及最近发布/变更记录。",
                "补齐证据后重新运行诊断。",
            ],
        }

    all_ids: list[str] = []
    for step in steps:
        all_ids.extend(step.get("evidence_ids", []))
    all_ids = list(dict.fromkeys(all_ids))
    return {
        "verdict": "inconclusive",
        "summary": "暂时无法确认根因：固定规则流程收集到的证据不足以支持确定结论。",
        "phenomenon": {
            "description": "固定流程收集到一些证据，但规则未能匹配出可确认的根因。",
            "evidence_ids": gw_anomaly_ids or all_ids,
        },
        "causes": [],
        "missing_information": [
            "能够区分根因的关键证据（补充服务状态、启动日志、资源指标或发布记录）。"
        ],
        "manual_checks": [
            "人工核对已收集证据，并补齐缺失的服务状态、日志、指标与发布记录。",
            "补齐证据后重新运行诊断。",
        ],
    }


def run_baseline(
    pack: FaultPack,
    *,
    task_id: str | None = None,
    clock: Callable[[], float] | None = None,
    executor: ToolExecutor | None = None,
) -> RunResult:
    clock = clock or time.monotonic
    executor = executor or ToolExecutor(pack, call_timeout_s=2.0, max_retries=1, clock=clock)
    gateway, backend = _pick_services(pack.services)
    start = pack.allowed_time_range["start"]
    end = pack.allowed_time_range["end"]
    plan = [
        ("get_service_status", {"service": gateway, "start": start, "end": end}),
        (
            "query_application_logs",
            {"service": gateway, "start": start, "end": end, "level": "error"},
        ),
        ("get_service_status", {"service": backend, "start": start, "end": end}),
        (
            "query_application_logs",
            {"service": backend, "start": start, "end": end, "level": "error"},
        ),
        ("get_resource_metrics", {"service": backend, "start": start, "end": end}),
        ("get_deployment_history", {"service": backend, "start": start, "end": end}),
    ]
    config = {
        "fixed_order": [tool for tool, _ in plan],
        "classifier": "baseline-rules-v1",
    }
    task_id = task_id or make_task_id(
        pack.scenario_id, pack.pack_version, "fixed-baseline", config
    )
    started = clock()
    steps: list[dict[str, Any]] = []
    known_ids: dict[str, dict[str, Any]] = {}

    for index, (tool, arguments) in enumerate(plan, start=1):
        execution = executor.execute(tool, arguments)
        new_ids = [
            item["id"] for item in execution.evidence if item["id"] not in known_ids
        ]
        for item in execution.evidence:
            known_ids.setdefault(item["id"], copy.deepcopy(item))
        steps.append(
            {
                "step": index,
                "tool": execution.tool,
                "arguments": execution.arguments,
                "status": execution.status,
                "error_code": execution.error_code,
                "error": execution.error,
                "summary": execution.summary,
                "evidence_ids": [item["id"] for item in execution.evidence],
                "new_evidence_ids": new_ids,
                "evidence": execution.evidence,
                "meta": execution.meta,
                "attempts": execution.attempts,
                "elapsed_ms": execution.elapsed_ms,
            }
        )

    report = _build_baseline_report(gateway, backend, steps)
    errors = validate_report(report, set(known_ids))
    stop_reason = "final_answer"
    stop_detail = "固定顺序查询完成并生成规则报告。"
    report_origin = "baseline_rules"
    report_valid = True
    validation_errors: list[str] = []
    if errors:
        validation_errors = errors
        report = build_fallback_report("invalid_report", "；".join(errors), list(known_ids))
        fallback_errors = validate_report(report, set(known_ids))
        report_origin = "controller_fallback"
        report_valid = not fallback_errors
        stop_reason = "invalid_report"
        stop_detail = "固定规则报告未通过校验: " + "；".join(errors)
        validation_errors = errors + fallback_errors

    elapsed_ms = round(max(0.0, clock() - started) * 1000, 3)
    return RunResult(
        task_id=task_id,
        scenario_id=pack.scenario_id,
        pack_version=pack.pack_version,
        model_name="fixed-baseline",
        config=config,
        stop_reason=stop_reason,
        stop_detail=stop_detail,
        report=report,
        report_origin=report_origin,
        report_valid=report_valid,
        validation_errors=validation_errors,
        steps=steps,
        model_responses=[],
        tool_calls=len(steps),
        evidence_ids=list(known_ids.keys()),
        elapsed_ms=elapsed_ms,
        model_events=[],
        usage=build_usage(len(steps), [], []),
    )
