"""“直接把材料交给模型看”的对照方法。

与工具循环不同，这个方法不能查询工具：它在字符预算内挑选并截断证据，
一次性交给模型给出最终报告。用于和固定流程、自主选工具做对比。
"""

from __future__ import annotations

import copy
import json
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from .diagnosis import HEALTHY_STATES, diagnose_evidence
from .loop import RunResult, build_usage, consume_model_metadata, make_task_id
from .models import FaultPack
from .report import (
    ModelOutputError,
    build_fallback_report,
    parse_model_action,
    validate_report,
)


@dataclass
class DirectConfig:
    material_max_chars: int = 12000
    max_records: int = 40
    max_log_chars: int = 400

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truncate(value: Any, limit: int) -> tuple[Any, bool]:
    if isinstance(value, str) and len(value) > limit:
        return value[: max(0, limit - 1)] + "…", True
    return value, False


def _material_priority(record: dict[str, Any]) -> int:
    kind = record.get("kind")
    if kind == "status" and record.get("state") not in HEALTHY_STATES:
        return 0
    if kind == "log" and record.get("level") in {"error", "warn"}:
        return 1
    if kind == "deployment":
        return 2
    if kind == "metric":
        return 3
    if kind == "status":
        return 4
    return 5


def build_material(
    pack: FaultPack,
    config: DirectConfig,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按优先级和字符预算挑选材料，返回记录列表与统计信息。"""
    prepared: list[dict[str, Any]] = []
    truncated_logs = 0
    for record in pack.records:
        item = copy.deepcopy(record.to_dict())
        if item.get("kind") == "log":
            item["message"], truncated = _truncate(
                item.get("message", ""), config.max_log_chars
            )
            if truncated:
                item["message_truncated"] = True
                truncated_logs += 1
        elif item.get("kind") == "status":
            item["detail"], _ = _truncate(item.get("detail", ""), config.max_log_chars)
        elif item.get("kind") == "deployment" and "notes" in item:
            item["notes"], _ = _truncate(item["notes"], config.max_log_chars)
        prepared.append(item)

    ordered = sorted(
        prepared,
        key=lambda item: (
            _material_priority(item),
            str(item.get("timestamp", "")),
            str(item.get("id", "")),
        ),
    )
    selected: list[dict[str, Any]] = []
    used_chars = 2  # JSON 数组的方括号
    for item in ordered:
        if len(selected) >= config.max_records:
            break
        chunk_chars = len(
            json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        ) + (1 if selected else 0)
        if used_chars + chunk_chars > config.material_max_chars:
            continue
        selected.append(item)
        used_chars += chunk_chars

    selected.sort(key=lambda item: (str(item.get("timestamp", "")), str(item.get("id", ""))))
    material_chars = len(
        json.dumps(selected, ensure_ascii=False, separators=(",", ":"))
    )
    meta = {
        "total_records": len(prepared),
        "included_records": len(selected),
        "omitted_records": len(prepared) - len(selected),
        "truncated_logs": truncated_logs,
        "material_chars": material_chars,
        "material_max_chars": config.material_max_chars,
        "max_records": config.max_records,
        "max_log_chars": config.max_log_chars,
    }
    return selected, meta


class RuleBasedDirectModel:
    """离线“直接看材料”模型：只根据传入材料生成最终报告，不调用工具。"""

    name = "direct-material-v1"

    def respond(self, context: dict[str, Any]) -> str:
        task = context.get("task") or {}
        report = diagnose_evidence(
            context.get("material") or [],
            services=list(task.get("services") or []),
        )
        return json.dumps(
            {"action": "final", "report": report},
            ensure_ascii=False,
            separators=(",", ":"),
        )


def run_direct(
    pack: FaultPack,
    *,
    config: DirectConfig | None = None,
    model: Any | None = None,
    task_id: str | None = None,
    clock: Callable[[], float] | None = None,
) -> RunResult:
    config = config or DirectConfig()
    if config.material_max_chars < 100:
        raise ValueError("material_max_chars 必须不小于 100")
    if config.max_records < 1:
        raise ValueError("max_records 必须大于 0")
    if config.max_log_chars < 20:
        raise ValueError("max_log_chars 必须不小于 20")
    clock = clock or time.monotonic
    model = model or RuleBasedDirectModel()
    model_name = str(getattr(model, "name", type(model).__name__))
    config_dict = {"method": "direct", **config.to_dict()}
    task_id = task_id or make_task_id(
        pack.scenario_id, pack.pack_version, model_name, config_dict
    )

    started = clock()
    material, material_meta = build_material(pack, config)
    context = {
        "task": {
            "symptom": pack.symptom,
            "question": pack.question,
            "allowed_time_range": pack.allowed_time_range,
            "services": list(pack.services),
        },
        "note": "直接材料模式：不能调用工具，请只根据 material 中的证据生成最终报告。",
        "material": material,
        "material_meta": material_meta,
    }
    input_chars = len(
        json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    )
    known_ids = {item["id"]: item for item in material}

    call_started = clock()
    raw: Any = None
    model_error: str | None = None
    try:
        raw = model.respond(context)
    except KeyboardInterrupt:
        raise
    except Exception as exc:  # noqa: BLE001 - 模型失败转为可记录的停止原因
        model_error = f"模型调用异常: {type(exc).__name__}: {exc}"
    call_elapsed = max(0.0, clock() - call_started)
    model_responses: list[Any] = []
    model_events: list[dict[str, Any]] = []
    if model_error is None:
        metadata = consume_model_metadata(model)
        model_responses = [copy.deepcopy(raw)]
        output_chars = (
            len(raw)
            if isinstance(raw, str)
            else len(json.dumps(raw, ensure_ascii=False, default=str))
        )
        event: dict[str, Any] = {
            "call": 1,
            "input_chars": input_chars,
            "sent_chars": input_chars,
            "output_chars": output_chars,
            "compacted": bool(
                material_meta["omitted_records"] or material_meta["truncated_logs"]
            ),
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
        model_events = [event]

    stop_reason = "model_error" if model_error is not None else ""
    stop_detail = model_error or ""
    report: dict[str, Any] | None = None
    report_origin: str | None = None
    report_valid = False
    validation_errors: list[str] = []

    if model_error is None:
        try:
            action = parse_model_action(raw)
            if action["action"] != "final":
                raise ModelOutputError("直接材料模式不允许调用工具，只能返回 final 报告")
            errors = validate_report(action["report"], set(known_ids))
            if errors:
                stop_reason = "invalid_report"
                stop_detail = "最终报告未通过校验: " + "；".join(errors)
                validation_errors = errors
            else:
                report = copy.deepcopy(action["report"])
                report_origin = "model"
                report_valid = True
                stop_reason = "final_answer"
                stop_detail = "直接材料模式提交了最终诊断报告。"
        except ModelOutputError as exc:
            stop_reason = "invalid_model_output"
            stop_detail = str(exc)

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

    elapsed_ms = round(max(0.0, clock() - started) * 1000, 3)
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
        steps=[],
        model_responses=model_responses,
        tool_calls=0,
        evidence_ids=list(known_ids.keys()),
        elapsed_ms=elapsed_ms,
        model_events=model_events,
        usage=build_usage(0, model_responses, model_events),
    )
