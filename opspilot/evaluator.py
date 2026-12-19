"""独立读取标准答案，对一次运行记录做自动评测。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .packs import DEFAULT_ANSWERS_DIR
from .report import collect_cited_ids


class AnswerValidationError(ValueError):
    """标准答案文件缺失或格式不符合约定。"""


def load_answer(
    scenario_id: str, answers_dir: str | Path | None = None
) -> dict[str, Any]:
    directory = Path(answers_dir) if answers_dir is not None else DEFAULT_ANSWERS_DIR
    path = directory / f"{scenario_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AnswerValidationError(f"找不到标准答案: {path}") from exc
    except json.JSONDecodeError as exc:
        raise AnswerValidationError(f"{path}: JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise AnswerValidationError(f"{path}: 标准答案必须是 JSON 对象")
    if data.get("scenario_id") != scenario_id:
        raise AnswerValidationError(f"{path}: scenario_id 与文件名不一致")
    verdict = data.get("expected_verdict")
    if verdict == "confirmed":
        required_ids = data.get("required_evidence_ids")
        groups = data.get("root_cause_keyword_groups")
        if (
            not isinstance(required_ids, list)
            or not all(isinstance(item, str) and item for item in required_ids)
            or not isinstance(groups, list)
            or not groups
            or not all(
                isinstance(group, list)
                and group
                and all(isinstance(word, str) and word for word in group)
                for group in groups
            )
        ):
            raise AnswerValidationError(
                f"{path}: confirmed 答案需要 required_evidence_ids 和 root_cause_keyword_groups"
            )
    elif verdict == "inconclusive":
        topics = data.get("required_missing_topics")
        if (
            not isinstance(topics, list)
            or not topics
            or not all(
                isinstance(group, list)
                and group
                and all(isinstance(word, str) and word for word in group)
                for group in topics
            )
        ):
            raise AnswerValidationError(
                f"{path}: inconclusive 答案需要 required_missing_topics"
            )
    else:
        raise AnswerValidationError(
            f"{path}: expected_verdict 必须是 confirmed 或 inconclusive"
        )
    return data


def evaluate_run(result: Any, answer: dict[str, Any]) -> dict[str, Any]:
    """根据运行结果与标准答案生成评测记录（不修改运行结果）。"""
    data = result.to_dict() if hasattr(result, "to_dict") else result
    if not isinstance(data, dict):
        raise TypeError("result 必须是 RunResult 或运行记录字典")
    if data.get("scenario_id") != answer.get("scenario_id"):
        raise ValueError("运行记录与标准答案的 scenario_id 不一致")

    report = data.get("report")
    report_dict = report if isinstance(report, dict) else {}
    known_ids = set(data.get("evidence_ids") or [])
    cited = collect_cited_ids(report_dict)
    citation_valid = bool(data.get("report_valid")) and all(
        item in known_ids for item in cited
    )
    verdict = report_dict.get("verdict")
    expected = answer["expected_verdict"]

    root_cause_hit: bool | None = None
    correct_abandonment: bool | None = None
    keyword_groups_matched: bool | None = None
    required_evidence_cited: bool | None = None
    missing_topics_matched: bool | None = None

    if expected == "confirmed":
        causes = report_dict.get("causes")
        statements = []
        if isinstance(causes, list):
            for cause in causes:
                if isinstance(cause, dict) and isinstance(cause.get("statement"), str):
                    statements.append(cause["statement"])
        text = " ".join(
            [str(report_dict.get("summary", ""))] + statements
        ).lower()
        keyword_groups_matched = all(
            any(word.lower() in text for word in group)
            for group in answer["root_cause_keyword_groups"]
        )
        required_evidence_cited = set(answer["required_evidence_ids"]) <= set(cited)
        root_cause_hit = (
            verdict == "confirmed"
            and keyword_groups_matched
            and required_evidence_cited
        )
    else:
        missing_info = report_dict.get("missing_information")
        missing_text = " ".join(
            item for item in (missing_info or []) if isinstance(item, str)
        ).lower()
        missing_topics_matched = all(
            any(word.lower() in missing_text for word in group)
            for group in answer["required_missing_topics"]
        )
        causes = report_dict.get("causes")
        has_high_confidence_cause = False
        if isinstance(causes, list):
            for cause in causes:
                if (
                    isinstance(cause, dict)
                    and cause.get("confidence") == "high"
                ):
                    has_high_confidence_cause = True
        correct_abandonment = (
            data.get("stop_reason") == "final_answer"
            and data.get("report_origin") != "controller_fallback"
            and verdict == "inconclusive"
            and missing_topics_matched
            and not has_high_confidence_cause
            and citation_valid
        )

    steps = data.get("steps") or []
    tool_sequence = [
        {
            "tool": step.get("tool"),
            "arguments": step.get("arguments"),
            "status": step.get("status"),
        }
        for step in steps
        if isinstance(step, dict)
    ]
    model_responses = data.get("model_responses") or []
    return {
        "scenario_id": data.get("scenario_id"),
        "pack_version": data.get("pack_version"),
        "model_name": data.get("model_name"),
        "expected_verdict": expected,
        "verdict": verdict,
        "root_cause_hit": root_cause_hit,
        "correct_abandonment": correct_abandonment,
        "citation_valid": citation_valid,
        "cited_evidence_ids": cited,
        "keyword_groups_matched": keyword_groups_matched,
        "required_evidence_cited": required_evidence_cited,
        "missing_topics_matched": missing_topics_matched,
        "stop_reason": data.get("stop_reason"),
        "tool_sequence": tool_sequence,
        "tool_calls": data.get("tool_calls"),
        "elapsed_ms": data.get("elapsed_ms"),
        "usage": {
            "tool_calls": data.get("tool_calls", 0),
            "model_calls": len(model_responses),
        },
    }
