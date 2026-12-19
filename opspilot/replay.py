"""回放本地运行记录：用记录中的模型响应重新执行，核对结果是否一致。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .baseline import run_baseline
from .direct import DirectConfig, run_direct
from .loop import LoopConfig, run_agent
from .mock_model import ScriptedMockModel
from .packs import DEFAULT_PACKS_DIR, find_pack


class ReplayError(ValueError):
    """回放记录缺失或格式不符合约定。"""


@dataclass
class ReplayResult:
    ok: bool
    mismatches: list[str]
    original: dict[str, Any]
    replayed: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mismatches": self.mismatches,
            "original": self.original,
            "replayed": self.replayed,
        }


def _project(run: dict[str, Any]) -> dict[str, Any]:
    steps = []
    for step in run.get("steps") or []:
        if not isinstance(step, dict):
            continue
        steps.append(
            {
                "step": step.get("step"),
                "tool": step.get("tool"),
                "arguments": step.get("arguments"),
                "status": step.get("status"),
                "error_code": step.get("error_code"),
                "error": step.get("error"),
                "summary": step.get("summary"),
                "evidence_ids": step.get("evidence_ids"),
                "meta": step.get("meta"),
                "attempts": step.get("attempts"),
            }
        )
    return {
        "scenario_id": run.get("scenario_id"),
        "pack_version": run.get("pack_version"),
        "model_name": run.get("model_name"),
        "stop_reason": run.get("stop_reason"),
        "stop_detail": run.get("stop_detail"),
        "report": run.get("report"),
        "report_origin": run.get("report_origin"),
        "report_valid": run.get("report_valid"),
        "validation_errors": run.get("validation_errors"),
        "tool_calls": run.get("tool_calls"),
        "evidence_ids": run.get("evidence_ids"),
        "steps": steps,
    }


def replay_trace(
    trace_path: str | Path,
    *,
    packs_dir: str | Path | None = None,
) -> ReplayResult:
    path = Path(trace_path)
    try:
        trace = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReplayError(f"找不到回放记录: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReplayError(f"{path}: JSON 解析失败: {exc}") from exc
    if not isinstance(trace, dict):
        raise ReplayError("回放记录顶层必须是 JSON 对象")
    scenario_id = trace.get("scenario_id")
    if not isinstance(scenario_id, str) or not scenario_id:
        raise ReplayError("回放记录缺少 scenario_id")

    pack = find_pack(scenario_id, packs_dir or DEFAULT_PACKS_DIR)
    model_name = trace.get("model_name")
    task_id = trace.get("task_id") if isinstance(trace.get("task_id"), str) else None

    if model_name == "fixed-baseline":
        rerun = run_baseline(pack, task_id=task_id)
    elif model_name == "direct-material-v1" or (
        isinstance(trace.get("config"), dict)
        and trace["config"].get("method") == "direct"
    ):
        config_data = trace.get("config")
        if not isinstance(config_data, dict):
            raise ReplayError("直接材料回放记录缺少 config")
        try:
            direct_config = DirectConfig(
                material_max_chars=config_data.get("material_max_chars", 12000),
                max_records=config_data.get("max_records", 40),
                max_log_chars=config_data.get("max_log_chars", 400),
            )
        except TypeError as exc:
            raise ReplayError(f"直接材料回放的 config 无效: {exc}") from exc
        responses = trace.get("model_responses")
        if not isinstance(responses, list) or not responses:
            raise ReplayError("直接材料回放记录缺少 model_responses")
        model = ScriptedMockModel(responses, name=str(model_name or "direct-material-v1"))
        rerun = run_direct(
            pack,
            config=direct_config,
            model=model,
            task_id=task_id,
        )
    else:
        config_data = trace.get("config")
        if not isinstance(config_data, dict):
            raise ReplayError("回放记录缺少 config")
        try:
            defaults = LoopConfig().to_dict()
            defaults.update(
                {key: value for key, value in config_data.items() if key in defaults}
            )
            config = LoopConfig(**defaults)
        except TypeError as exc:
            raise ReplayError(f"回放记录的 config 无效: {exc}") from exc
        responses = trace.get("model_responses")
        if not isinstance(responses, list):
            raise ReplayError("回放记录缺少 model_responses 列表")
        model = ScriptedMockModel(
            responses, name=str(model_name or "scripted-mock")
        )
        rerun = run_agent(pack, model, config, task_id=task_id)

    replayed = rerun.to_dict()
    original_projection = _project(trace)
    replayed_projection = _project(replayed)
    mismatches: list[str] = []
    for key in original_projection:
        if original_projection[key] != replayed_projection[key]:
            mismatches.append(f"字段 {key} 不一致")
    return ReplayResult(
        ok=not mismatches,
        mismatches=mismatches,
        original=trace,
        replayed=replayed,
    )
