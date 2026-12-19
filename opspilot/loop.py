"""手写工具调用循环：模型选择工具 -> 校验执行 -> 记录观察 -> 停止或继续。"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from .models import TOOL_SPECS, FaultPack
from .report import (
    ModelOutputError,
    build_fallback_report,
    parse_model_action,
    validate_report,
)
from .tools import ToolExecutor


@dataclass
class LoopConfig:
    max_steps: int = 6
    total_timeout_s: float = 10.0
    call_timeout_s: float = 2.0
    max_retries: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunResult:
    task_id: str
    scenario_id: str
    pack_version: str
    model_name: str
    config: dict[str, Any]
    stop_reason: str
    stop_detail: str
    report: dict[str, Any] | None
    report_origin: str | None
    report_valid: bool
    validation_errors: list[str]
    steps: list[dict[str, Any]]
    model_responses: list[Any]
    tool_calls: int
    evidence_ids: list[str]
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(asdict(self))


def make_task_id(
    scenario_id: str,
    pack_version: str,
    model_name: str,
    config: dict[str, Any],
) -> str:
    payload = {
        "scenario_id": scenario_id,
        "pack_version": pack_version,
        "model_name": model_name,
        "config": config,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"task-{scenario_id}-{digest}"


def _signature(tool: str, arguments: Any) -> str:
    raw = json.dumps(
        arguments,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=repr,
    )
    return f"{tool}\x1f{raw}"


def _validate_config(config: LoopConfig) -> None:
    if isinstance(config.max_steps, bool) or not isinstance(config.max_steps, int) or config.max_steps < 1:
        raise ValueError("max_steps 必须是大于 0 的整数")
    if config.total_timeout_s <= 0:
        raise ValueError("total_timeout_s 必须大于 0")
    if config.call_timeout_s <= 0:
        raise ValueError("call_timeout_s 必须大于 0")
    if isinstance(config.max_retries, bool) or not isinstance(config.max_retries, int) or config.max_retries < 0:
        raise ValueError("max_retries 必须是非负整数")


def _model_observation(step: dict[str, Any]) -> dict[str, Any]:
    return {
        "step": step["step"],
        "tool": step["tool"],
        "arguments": step["arguments"],
        "status": step["status"],
        "error_code": step["error_code"],
        "error": step["error"],
        "summary": step["summary"],
        "evidence_ids": step["evidence_ids"],
        "evidence": step["evidence"],
        "meta": step["meta"],
    }


def run_agent(
    pack: FaultPack,
    model: Any,
    config: LoopConfig | None = None,
    *,
    task_id: str | None = None,
    clock: Callable[[], float] | None = None,
    executor: ToolExecutor | None = None,
) -> RunResult:
    config = config or LoopConfig()
    _validate_config(config)
    clock = clock or time.monotonic
    executor = executor or ToolExecutor(
        pack,
        call_timeout_s=config.call_timeout_s,
        max_retries=config.max_retries,
        clock=clock,
    )
    model_name = str(getattr(model, "name", type(model).__name__))
    config_dict = config.to_dict()
    task_id = task_id or make_task_id(
        pack.scenario_id, pack.pack_version, model_name, config_dict
    )

    started = clock()
    steps: list[dict[str, Any]] = []
    model_responses: list[Any] = []
    known_ids: dict[str, dict[str, Any]] = {}
    seen_signatures: set[str] = set()
    tool_calls = 0

    stop_reason = ""
    stop_detail = ""
    report: dict[str, Any] | None = None
    report_origin: str | None = None
    report_valid = False
    validation_errors: list[str] = []

    def elapsed_s() -> float:
        return max(0.0, clock() - started)

    while True:
        if elapsed_s() > config.total_timeout_s:
            stop_reason = "total_timeout"
            stop_detail = f"总耗时超过预算 {config.total_timeout_s} 秒。"
            break

        context = {
            "task": {
                "symptom": pack.symptom,
                "question": pack.question,
                "allowed_time_range": pack.allowed_time_range,
                "services": list(pack.services),
            },
            "available_tools": copy.deepcopy(TOOL_SPECS),
            "observations": [_model_observation(step) for step in steps],
            "remaining_tool_calls": max(0, config.max_steps - tool_calls),
        }

        try:
            raw = model.respond(context)
        except Exception as exc:  # noqa: BLE001 - 模型失败必须转为可记录的停止原因
            stop_reason = "model_error"
            stop_detail = f"模型调用异常: {type(exc).__name__}: {exc}"
            break
        model_responses.append(copy.deepcopy(raw))

        if elapsed_s() > config.total_timeout_s:
            stop_reason = "total_timeout"
            stop_detail = f"总耗时超过预算 {config.total_timeout_s} 秒。"
            break

        try:
            action = parse_model_action(raw)
        except ModelOutputError as exc:
            stop_reason = "invalid_model_output"
            stop_detail = str(exc)
            break

        if action["action"] == "final":
            errors = validate_report(action["report"], set(known_ids))
            if errors:
                stop_reason = "invalid_report"
                stop_detail = "最终报告未通过校验: " + "；".join(errors)
                validation_errors = errors
                report = None
                report_origin = None
                report_valid = False
            else:
                report = copy.deepcopy(action["report"])
                report_origin = "model"
                report_valid = True
                stop_reason = "final_answer"
                stop_detail = "模型提交了最终诊断报告。"
            break

        tool_name = action["tool"]
        arguments = action["arguments"]

        if tool_calls >= config.max_steps:
            stop_reason = "max_steps"
            stop_detail = f"已达到最大工具调用步数 {config.max_steps}，模型仍请求调用工具 {tool_name}。"
            break

        signature = _signature(tool_name, arguments)
        if signature in seen_signatures:
            stop_reason = "no_new_evidence"
            stop_detail = (
                f"模型重复请求同一工具和参数（{tool_name}），不会产生新证据。"
            )
            break
        seen_signatures.add(signature)

        execution = executor.execute(tool_name, arguments)
        tool_calls += 1
        new_ids = [
            item["id"]
            for item in execution.evidence
            if item["id"] not in known_ids
        ]
        for item in execution.evidence:
            known_ids.setdefault(item["id"], copy.deepcopy(item))

        step = {
            "step": tool_calls,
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
        steps.append(step)

        if execution.evidence and not new_ids:
            stop_reason = "no_new_evidence"
            stop_detail = (
                f"工具 {tool_name} 只返回了本次任务中已经收集过的证据，没有新增证据。"
            )
            break

        if elapsed_s() > config.total_timeout_s:
            stop_reason = "total_timeout"
            stop_detail = f"总耗时超过预算 {config.total_timeout_s} 秒。"
            break

    if report is None:
        fallback = build_fallback_report(
            stop_reason or "model_error",
            stop_detail,
            list(known_ids.keys()),
        )
        fallback_errors = validate_report(fallback, set(known_ids))
        report = fallback
        report_origin = "controller_fallback"
        report_valid = not fallback_errors
        validation_errors = validation_errors + fallback_errors

    elapsed_ms = round(elapsed_s() * 1000, 3)
    return RunResult(
        task_id=task_id,
        scenario_id=pack.scenario_id,
        pack_version=pack.pack_version,
        model_name=model_name,
        config=config_dict,
        stop_reason=stop_reason,
        stop_detail=stop_detail,
        report=report,
        report_origin=report_origin,
        report_valid=report_valid,
        validation_errors=validation_errors,
        steps=steps,
        model_responses=model_responses,
        tool_calls=tool_calls,
        evidence_ids=list(known_ids.keys()),
        elapsed_ms=elapsed_ms,
    )
