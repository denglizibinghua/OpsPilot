"""同一故障问题上比较固定流程、直接材料和自主工具三种方法。"""

from __future__ import annotations

from typing import Any, Callable

from .baseline import run_baseline
from .direct import DirectConfig, run_direct
from .evaluator import evaluate_run
from .loop import LoopConfig, run_agent
from .mock_model import RuleBasedMockModel
from .models import FaultPack

METHOD_LABELS = {
    "fixed": "固定流程",
    "direct": "直接材料",
    "agent": "自主工具",
}


def compare_methods(
    pack: FaultPack,
    answer: dict[str, Any],
    *,
    agent_config: LoopConfig | None = None,
    direct_config: DirectConfig | None = None,
    agent_model: Any | None = None,
    direct_model: Any | None = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    agent_config = agent_config or LoopConfig()
    direct_config = direct_config or DirectConfig()

    runs = {
        "fixed": run_baseline(pack, clock=clock),
        "direct": run_direct(
            pack,
            config=direct_config,
            model=direct_model,
            clock=clock,
        ),
        "agent": run_agent(
            pack,
            agent_model if agent_model is not None else RuleBasedMockModel(),
            agent_config,
            clock=clock,
        ),
    }
    methods: dict[str, Any] = {}
    for key, result in runs.items():
        methods[key] = {
            "label": METHOD_LABELS[key],
            "run": result.to_dict(),
            "evaluation": evaluate_run(result, answer),
        }
    return {
        "scenario_id": pack.scenario_id,
        "pack_version": pack.pack_version,
        "methods": methods,
    }


def _evaluation_text(evaluation: dict[str, Any]) -> str:
    if evaluation["expected_verdict"] == "confirmed":
        return "根因命中" if evaluation["root_cause_hit"] else "未命中根因"
    if evaluation["expected_verdict"] == "inconclusive":
        return "正确放弃" if evaluation["correct_abandonment"] else "未正确放弃"
    return "正常对照通过" if evaluation["normal_control_passed"] else "未通过正常对照"


def format_compare_table(ledger: dict[str, Any]) -> str:
    lines = [
        f"场景 {ledger['scenario_id']} 方法对比（包版本 {ledger['pack_version']}）",
        "方法 | 结论 | 评测 | 引用有效 | 工具调用 | 模型调用 | 输入字符 | 输出字符 | 估算tokens | API tokens",
    ]
    for key in ("fixed", "direct", "agent"):
        entry = ledger["methods"][key]
        run = entry["run"]
        evaluation = entry["evaluation"]
        usage = evaluation.get("usage") or {}
        verdict = run.get("report", {}).get("verdict") if isinstance(run.get("report"), dict) else None
        api_tokens = (
            f"{usage.get('api_prompt_tokens', 0)}+"
            f"{usage.get('api_completion_tokens', 0)}="
            f"{usage.get('api_total_tokens', 0)}"
            if int(usage.get("api_calls", 0) or 0) > 0
            else "-"
        )
        lines.append(
            " | ".join(
                [
                    entry["label"],
                    str(verdict),
                    _evaluation_text(evaluation),
                    "是" if evaluation["citation_valid"] else "否",
                    str(usage.get("tool_calls", run.get("tool_calls", 0))),
                    str(usage.get("model_calls", 0)),
                    str(usage.get("prompt_chars", 0)),
                    str(usage.get("completion_chars", 0)),
                    str(usage.get("estimated_tokens", 0)),
                    api_tokens,
                ]
            )
        )
    return "\n".join(lines)
