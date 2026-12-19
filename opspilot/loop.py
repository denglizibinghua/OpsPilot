"""手写工具调用循环：模型选择工具 -> 校验执行 -> 记录观察 -> 停止或继续。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .models import TOOL_SPECS, FaultPack
from .packs import DEFAULT_PACKS_DIR, find_pack
from .report import (
    ModelOutputError,
    build_fallback_report,
    parse_model_action,
    validate_report,
)
from .tools import ToolExecutor


class CheckpointError(ValueError):
    """检查点文件缺失、损坏或状态不符合恢复条件。"""


@dataclass
class LoopConfig:
    max_steps: int = 8
    total_timeout_s: float = 10.0
    call_timeout_s: float = 2.0
    max_retries: int = 1
    context_max_chars: int = 16000
    recent_full_steps: int = 2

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
    model_events: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)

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


def build_usage(
    tool_calls: int,
    model_responses: list[Any],
    model_events: list[dict[str, Any]],
) -> dict[str, Any]:
    prompt_chars = sum(
        int(event.get("sent_chars", event.get("input_chars", 0)) or 0)
        for event in model_events
    )
    completion_chars = sum(
        int(event.get("output_chars", 0) or 0) for event in model_events
    )
    usage: dict[str, Any] = {
        "tool_calls": tool_calls,
        "model_calls": len(model_responses),
        "prompt_chars": prompt_chars,
        "completion_chars": completion_chars,
        "estimated_tokens": (prompt_chars + completion_chars + 3) // 4,
        "estimate_note": "离线按字符数估算约 4 字符/token，不代表真实模型计费",
    }
    api_events = [
        event
        for event in model_events
        if isinstance(event.get("api_usage"), dict)
    ]
    api_prompt = sum(
        int(event["api_usage"].get("prompt_tokens", 0) or 0)
        for event in api_events
    )
    api_completion = sum(
        int(event["api_usage"].get("completion_tokens", 0) or 0)
        for event in api_events
    )
    api_total = sum(
        int(event["api_usage"].get("total_tokens", 0) or 0)
        for event in api_events
    )
    usage.update(
        {
            "api_prompt_tokens": api_prompt,
            "api_completion_tokens": api_completion,
            "api_total_tokens": api_total,
            "api_calls": len(api_events),
            "token_source": "api" if api_events else "estimated",
        }
    )
    return usage


def consume_model_metadata(model: Any) -> dict[str, Any] | None:
    """取出模型上一次调用附带的元数据（例如真实 API usage）。"""
    consume = getattr(model, "consume_call_metadata", None)
    if not callable(consume):
        return None
    try:
        metadata = consume()
    except Exception:  # noqa: BLE001 - 元数据失败不能影响主流程
        return None
    return metadata if isinstance(metadata, dict) else None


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
    if (
        isinstance(config.max_steps, bool)
        or not isinstance(config.max_steps, int)
        or config.max_steps < 1
    ):
        raise ValueError("max_steps 必须是大于 0 的整数")
    if config.total_timeout_s <= 0:
        raise ValueError("total_timeout_s 必须大于 0")
    if config.call_timeout_s <= 0:
        raise ValueError("call_timeout_s 必须大于 0")
    if (
        isinstance(config.max_retries, bool)
        or not isinstance(config.max_retries, int)
        or config.max_retries < 0
    ):
        raise ValueError("max_retries 必须是非负整数")
    if (
        isinstance(config.context_max_chars, bool)
        or not isinstance(config.context_max_chars, int)
        or config.context_max_chars < 200
    ):
        raise ValueError("context_max_chars 必须是不小于 200 的整数")
    if (
        isinstance(config.recent_full_steps, bool)
        or not isinstance(config.recent_full_steps, int)
        or config.recent_full_steps < 0
    ):
        raise ValueError("recent_full_steps 必须是非负整数")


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


def _truncate_text(value: Any, limit: int) -> Any:
    if not isinstance(value, str) or len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _compact_record(record: dict[str, Any], *, log_limit: int, text_limit: int) -> dict[str, Any]:
    base: dict[str, Any] = {}
    for key in ("id", "kind", "timestamp", "source", "service"):
        if key in record:
            base[key] = record[key]
    kind = record.get("kind")
    if kind == "log":
        base["level"] = record.get("level")
        message = record.get("message", "")
        base["message"] = _truncate_text(message, log_limit)
        if isinstance(message, str) and len(message) > log_limit:
            base["message_truncated"] = True
    elif kind == "status":
        base["state"] = record.get("state")
        base["detail"] = _truncate_text(record.get("detail", ""), text_limit)
    elif kind == "metric":
        for key in ("name", "value", "unit"):
            if key in record:
                base[key] = record[key]
    elif kind == "deployment":
        for key in (
            "version",
            "previous_version",
            "change_type",
            "artifact",
            "artifact_format",
            "artifact_layout",
            "entrypoint",
            "start_command",
            "result",
            "notes",
        ):
            if key in record:
                value = record[key]
                base[key] = _truncate_text(value, text_limit) if isinstance(value, str) else value
    else:
        for key, value in record.items():
            if key not in base:
                base[key] = _truncate_text(value, text_limit) if isinstance(value, str) else value
    return base


def _digest_record(record: dict[str, Any], *, log_limit: int = 100) -> dict[str, Any]:
    """历史证据的最小摘要：只保留模型决策所需的关键字段与证据编号。"""
    base: dict[str, Any] = {
        "id": record.get("id"),
        "kind": record.get("kind"),
        "service": record.get("service"),
    }
    kind = record.get("kind")
    if kind == "status":
        base["state"] = record.get("state")
    elif kind == "log":
        base["level"] = record.get("level")
        base["message"] = _truncate_text(record.get("message", ""), log_limit)
    elif kind == "metric":
        base["name"] = record.get("name")
        base["value"] = record.get("value")
    elif kind == "deployment":
        for key in (
            "version",
            "artifact",
            "artifact_format",
            "artifact_layout",
            "entrypoint",
            "start_command",
            "result",
        ):
            if key in record:
                value = record[key]
                base[key] = _truncate_text(value, 80) if isinstance(value, str) else value
    return base


def _context_chars(context: dict[str, Any]) -> int:
    return len(json.dumps(context, ensure_ascii=False, separators=(",", ":"), default=str))


def _build_context(
    pack: FaultPack,
    steps: list[dict[str, Any]],
    config: LoopConfig,
    tool_calls: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    context: dict[str, Any] = {
        "task": {
            "symptom": pack.symptom,
            "question": pack.question,
            "allowed_time_range": pack.allowed_time_range,
            "services": list(pack.services),
        },
        "available_tools": copy.deepcopy(TOOL_SPECS),
        "observations": [copy.deepcopy(_model_observation(step)) for step in steps],
        "remaining_tool_calls": max(0, config.max_steps - tool_calls),
    }
    raw_chars = _context_chars(context)
    if raw_chars <= config.context_max_chars:
        return context, {
            "raw_chars": raw_chars,
            "sent_chars": raw_chars,
            "compacted": False,
        }

    context["context_note"] = (
        "历史证据已压缩以控制上下文长度；所有 evidence_ids 仍完整保留。"
    )
    observations = context["observations"]
    count = len(observations)
    for index, observation in enumerate(observations):
        keep_full = index >= count - config.recent_full_steps
        items = observation.get("evidence") or []
        if keep_full:
            observation["evidence"] = [
                _compact_record(item, log_limit=240, text_limit=160)
                for item in items
            ]
        else:
            observation["evidence"] = [_digest_record(item, log_limit=100) for item in items]
        observation["evidence_compacted"] = True

    sent_chars = _context_chars(context)
    if sent_chars > config.context_max_chars:
        for observation in observations:
            items = observation.get("evidence") or []
            digests = [_digest_record(item, log_limit=60) for item in items]
            if len(digests) > 6:
                observation["evidence_omitted_count"] = len(digests) - 6
                digests = digests[:3] + digests[-3:]
            observation["evidence"] = digests
            observation["evidence_compacted"] = True
        sent_chars = _context_chars(context)

    return context, {
        "raw_chars": raw_chars,
        "sent_chars": sent_chars,
        "compacted": True,
    }


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def run_agent(
    pack: FaultPack,
    model: Any,
    config: LoopConfig | None = None,
    *,
    task_id: str | None = None,
    clock: Callable[[], float] | None = None,
    executor: ToolExecutor | None = None,
    checkpoint_path: str | Path | None = None,
    _resume_state: dict[str, Any] | None = None,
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

    if _resume_state is not None:
        steps: list[dict[str, Any]] = copy.deepcopy(_resume_state.get("steps") or [])
        model_responses: list[Any] = copy.deepcopy(
            _resume_state.get("model_responses") or []
        )
        model_events: list[dict[str, Any]] = copy.deepcopy(
            _resume_state.get("model_events") or []
        )
        elapsed_before_s = float(_resume_state.get("elapsed_before_s") or 0.0)
        known_ids: dict[str, dict[str, Any]] = {}
        seen_signatures: set[str] = set()
        for step in steps:
            seen_signatures.add(_signature(step["tool"], step["arguments"]))
            for item in step.get("evidence") or []:
                known_ids.setdefault(item["id"], copy.deepcopy(item))
        tool_calls = len(steps)
    else:
        steps = []
        model_responses = []
        model_events = []
        elapsed_before_s = 0.0
        known_ids = {}
        seen_signatures = set()
        tool_calls = 0

    started = clock() - elapsed_before_s
    checkpoint_file = Path(checkpoint_path) if checkpoint_path else None

    stop_reason = ""
    stop_detail = ""
    report: dict[str, Any] | None = None
    report_origin: str | None = None
    report_valid = False
    validation_errors: list[str] = []

    def elapsed_s() -> float:
        return max(0.0, clock() - started)

    def write_running_checkpoint() -> None:
        if checkpoint_file is None:
            return
        _write_json_atomic(
            checkpoint_file,
            {
                "checkpoint_version": 1,
                "checkpoint_status": "running",
                "task_id": task_id,
                "scenario_id": pack.scenario_id,
                "pack_version": pack.pack_version,
                "model_name": model_name,
                "config": config_dict,
                "steps": steps,
                "model_responses": model_responses,
                "model_events": model_events,
                "elapsed_ms": round(elapsed_s() * 1000, 3),
            },
        )

    write_running_checkpoint()

    while True:
        if elapsed_s() > config.total_timeout_s:
            stop_reason = "total_timeout"
            stop_detail = f"总耗时超过预算 {config.total_timeout_s} 秒。"
            break

        context, stats = _build_context(pack, steps, config, tool_calls)

        call_started = clock()
        try:
            raw = model.respond(context)
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 - 模型失败必须转为可记录的停止原因
            stop_reason = "model_error"
            stop_detail = f"模型调用异常: {type(exc).__name__}: {exc}"
            break
        call_elapsed = max(0.0, clock() - call_started)
        metadata = consume_model_metadata(model)
        model_responses.append(copy.deepcopy(raw))
        if isinstance(raw, str):
            output_chars = len(raw)
        else:
            output_chars = len(json.dumps(raw, ensure_ascii=False, default=str))
        event: dict[str, Any] = {
            "call": len(model_events) + 1,
            "input_chars": stats["raw_chars"],
            "sent_chars": stats["sent_chars"],
            "output_chars": output_chars,
            "compacted": stats["compacted"],
            "elapsed_ms": round(call_elapsed * 1000, 3),
        }
        if metadata:
            usage_meta = metadata.get("usage")
            if isinstance(usage_meta, dict):
                event["api_usage"] = copy.deepcopy(usage_meta)
            if metadata.get("response_model") is not None:
                event["response_model"] = metadata["response_model"]
            if metadata.get("finish_reason") is not None:
                event["finish_reason"] = metadata["finish_reason"]
        model_events.append(event)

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
            stop_detail = (
                f"已达到最大工具调用步数 {config.max_steps}，"
                f"模型仍请求调用工具 {tool_name}。"
            )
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

        write_running_checkpoint()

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
    result = RunResult(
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
        model_events=model_events,
        usage=build_usage(tool_calls, model_responses, model_events),
    )

    if checkpoint_file is not None:
        payload = result.to_dict()
        payload["checkpoint_version"] = 1
        payload["checkpoint_status"] = "done"
        _write_json_atomic(checkpoint_file, payload)

    return result


def resume_agent(
    checkpoint_path: str | Path,
    model: Any,
    *,
    pack: FaultPack | None = None,
    packs_dir: str | Path | None = None,
    clock: Callable[[], float] | None = None,
    executor: ToolExecutor | None = None,
) -> RunResult:
    """从 running 状态的检查点继续执行；完成后把检查点写成 done。"""
    path = Path(checkpoint_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CheckpointError(f"找不到检查点: {path}") from exc
    except json.JSONDecodeError as exc:
        raise CheckpointError(f"{path}: JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise CheckpointError("检查点顶层必须是 JSON 对象")
    status = payload.get("checkpoint_status")
    if status == "done":
        raise CheckpointError("任务已完成，无需恢复")
    if status != "running":
        raise CheckpointError(f"检查点状态不是 running: {status!r}")
    scenario_id = payload.get("scenario_id")
    if not isinstance(scenario_id, str) or not scenario_id:
        raise CheckpointError("检查点缺少 scenario_id")
    if pack is None:
        try:
            pack = find_pack(scenario_id, packs_dir or DEFAULT_PACKS_DIR)
        except Exception as exc:  # noqa: BLE001
            raise CheckpointError(f"无法加载检查点对应的故障包: {exc}") from exc
    if pack.scenario_id != scenario_id:
        raise CheckpointError("传入的故障包与检查点场景不一致")
    saved_version = payload.get("pack_version")
    if saved_version and saved_version != pack.pack_version:
        raise CheckpointError(
            f"故障包版本不一致: 检查点 {saved_version}，当前 {pack.pack_version}"
        )
    config_data = payload.get("config")
    if not isinstance(config_data, dict):
        raise CheckpointError("检查点缺少 config")
    defaults = LoopConfig().to_dict()
    defaults.update(
        {key: value for key, value in config_data.items() if key in defaults}
    )
    try:
        config = LoopConfig(**defaults)
    except TypeError as exc:
        raise CheckpointError(f"检查点 config 无效: {exc}") from exc
    resume_state = {
        "steps": payload.get("steps") or [],
        "model_responses": payload.get("model_responses") or [],
        "model_events": payload.get("model_events") or [],
        "elapsed_before_s": float(payload.get("elapsed_ms") or 0.0) / 1000.0,
    }
    return run_agent(
        pack,
        model,
        config,
        task_id=payload.get("task_id"),
        clock=clock,
        executor=executor,
        checkpoint_path=path,
        _resume_state=resume_state,
    )
