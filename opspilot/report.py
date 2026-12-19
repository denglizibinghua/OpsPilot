"""模型结构化输出解析、诊断报告校验与文本渲染。"""

from __future__ import annotations

import json
from typing import Any

REPORT_KEYS = {
    "verdict",
    "summary",
    "phenomenon",
    "causes",
    "missing_information",
    "manual_checks",
}
PHENOMENON_KEYS = {"description", "evidence_ids"}
CAUSE_KEYS = {"statement", "confidence", "supporting_evidence", "opposing_evidence"}
CONFIDENCES = {"high", "medium", "low"}
VERDICTS = {"confirmed", "inconclusive", "no_fault"}


class ModelOutputError(ValueError):
    """模型输出不是约定的结构化工具请求或最终报告。"""


def parse_model_action(raw: Any) -> dict[str, Any]:
    """把模型返回的 JSON 文本（或对象）解析为一次合法动作。"""
    if isinstance(raw, (dict, list)):
        data = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ModelOutputError("模型输出为空")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelOutputError(
                f"模型输出不是合法 JSON: {exc.msg} (位置 {exc.pos})"
            ) from exc
    else:
        raise ModelOutputError("模型输出必须是字符串或 JSON 对象")

    if not isinstance(data, dict):
        raise ModelOutputError("模型输出必须是 JSON 对象")

    action = data.get("action")
    if action == "call_tool":
        if set(data) != {"action", "tool", "arguments"}:
            raise ModelOutputError(
                "call_tool 只能包含 action、tool、arguments 三个字段"
            )
        if not isinstance(data["tool"], str) or not data["tool"].strip():
            raise ModelOutputError("call_tool.tool 必须是非空字符串")
        if not isinstance(data["arguments"], dict):
            raise ModelOutputError("call_tool.arguments 必须是 JSON 对象")
        return data
    if action == "final":
        if set(data) != {"action", "report"}:
            raise ModelOutputError("final 只能包含 action、report 两个字段")
        if not isinstance(data["report"], dict):
            raise ModelOutputError("final.report 必须是 JSON 对象")
        return data
    raise ModelOutputError(f"未知 action: {action!r}")


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_evidence_ids(
    value: Any,
    field_name: str,
    known_ids: set[str],
    errors: list[str],
) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"{field_name} 必须是证据编号列表")
        return []
    result: list[str] = []
    for item in value:
        if not _is_nonempty_str(item):
            errors.append(f"{field_name} 包含无效证据编号")
            continue
        if item not in known_ids:
            errors.append(f"{field_name} 引用了本次任务未收集的证据: {item}")
        result.append(item)
    return result


def validate_report(report: Any, known_evidence_ids: set[str]) -> list[str]:
    """校验报告结构和引用归属，返回错误列表（空列表表示合法）。"""
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["report 必须是 JSON 对象"]

    extra = set(report) - REPORT_KEYS
    missing = REPORT_KEYS - set(report)
    if extra:
        errors.append(f"report 存在未知字段: {sorted(extra)}")
    if missing:
        errors.append(f"report 缺少字段: {sorted(missing)}")

    verdict = report.get("verdict")
    if verdict not in VERDICTS:
        errors.append(f"verdict 必须是 {sorted(VERDICTS)} 之一")
    if not _is_nonempty_str(report.get("summary")):
        errors.append("summary 必须是非空字符串")

    phenomenon = report.get("phenomenon")
    phenomenon_ids: list[str] = []
    if not isinstance(phenomenon, dict):
        errors.append("phenomenon 必须是对象")
    else:
        if set(phenomenon) != PHENOMENON_KEYS:
            errors.append("phenomenon 只能包含 description、evidence_ids")
        if not _is_nonempty_str(phenomenon.get("description")):
            errors.append("phenomenon.description 必须是非空字符串")
        phenomenon_ids = _check_evidence_ids(
            phenomenon.get("evidence_ids"),
            "phenomenon.evidence_ids",
            known_evidence_ids,
            errors,
        )
        if known_evidence_ids and not phenomenon_ids:
            errors.append("已有证据时 phenomenon.evidence_ids 不能为空")

    causes = report.get("causes")
    cause_confidences: list[str] = []
    if not isinstance(causes, list):
        errors.append("causes 必须是列表")
        causes = []
    for index, cause in enumerate(causes):
        where = f"causes[{index}]"
        if not isinstance(cause, dict):
            errors.append(f"{where} 必须是对象")
            continue
        if set(cause) != CAUSE_KEYS:
            errors.append(
                f"{where} 只能包含 statement、confidence、"
                "supporting_evidence、opposing_evidence"
            )
        if not _is_nonempty_str(cause.get("statement")):
            errors.append(f"{where}.statement 必须是非空字符串")
        confidence = cause.get("confidence")
        if confidence not in CONFIDENCES:
            errors.append(f"{where}.confidence 必须是 {sorted(CONFIDENCES)} 之一")
            confidence = ""
        cause_confidences.append(confidence)
        supporting = _check_evidence_ids(
            cause.get("supporting_evidence"),
            f"{where}.supporting_evidence",
            known_evidence_ids,
            errors,
        )
        _check_evidence_ids(
            cause.get("opposing_evidence"),
            f"{where}.opposing_evidence",
            known_evidence_ids,
            errors,
        )
        if confidence in {"high", "medium"} and not supporting:
            errors.append(f"{where} 为中/高置信度原因时必须引用支持证据")

    missing_info = report.get("missing_information")
    if not isinstance(missing_info, list):
        errors.append("missing_information 必须是字符串列表")
        missing_info = []
    else:
        for index, item in enumerate(missing_info):
            if not _is_nonempty_str(item):
                errors.append(f"missing_information[{index}] 必须是非空字符串")

    manual_checks = report.get("manual_checks")
    if not isinstance(manual_checks, list) or not manual_checks:
        errors.append("manual_checks 必须是非空字符串列表")
    else:
        for index, item in enumerate(manual_checks):
            if not _is_nonempty_str(item):
                errors.append(f"manual_checks[{index}] 必须是非空字符串")

    if verdict == "confirmed":
        if not any(
            confidence in {"high", "medium"} for confidence in cause_confidences
        ):
            errors.append(
                "confirmed 报告必须包含至少一条中/高置信度且有支持证据的原因"
            )
    elif verdict == "inconclusive":
        if "high" in cause_confidences:
            errors.append("inconclusive 报告不能包含高置信度原因")
        if not missing_info:
            errors.append("inconclusive 报告必须在 missing_information 中列出缺失信息")
    elif verdict == "no_fault":
        if causes:
            errors.append("no_fault 报告不应包含原因断言")

    return errors


def collect_cited_ids(report: Any) -> list[str]:
    """按出现顺序收集报告中引用的全部证据编号（对畸形输入保持宽容）。"""
    cited: list[str] = []
    if not isinstance(report, dict):
        return cited

    def add_many(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item not in cited:
                    cited.append(item)

    phenomenon = report.get("phenomenon")
    if isinstance(phenomenon, dict):
        add_many(phenomenon.get("evidence_ids"))
    causes = report.get("causes")
    if isinstance(causes, list):
        for cause in causes:
            if isinstance(cause, dict):
                add_many(cause.get("supporting_evidence"))
                add_many(cause.get("opposing_evidence"))
    return cited


def _format_ids(ids: list[str]) -> str:
    return " ".join(f"[{item}]" for item in ids)


def render_report_text(report: dict[str, Any]) -> str:
    """把报告渲染为稳定的中文文本，证据编号以 [ID] 标出。"""
    verdict_label = {
        "confirmed": "可以确认根因",
        "inconclusive": "暂时无法确认根因",
        "no_fault": "未发现故障（现有证据正常）",
    }.get(report.get("verdict"), "暂时无法确认根因")
    lines = [f"结论：{verdict_label}", f"摘要：{report.get('summary', '')}"]

    phenomenon = report.get("phenomenon", {})
    phenomenon_ids = phenomenon.get("evidence_ids", [])
    phenomenon_line = f"现象：{phenomenon.get('description', '')}"
    if phenomenon_ids:
        phenomenon_line += f" 证据：{_format_ids(phenomenon_ids)}"
    lines.append(phenomenon_line)

    causes = report.get("causes", [])
    if causes:
        lines.append("可能原因：")
        for index, cause in enumerate(causes, start=1):
            lines.append(
                f"{index}. (置信度: {cause.get('confidence', '')}) {cause.get('statement', '')}"
            )
            supporting = cause.get("supporting_evidence", [])
            opposing = cause.get("opposing_evidence", [])
            lines.append(
                f"   支持证据：{_format_ids(supporting) if supporting else '无'}"
            )
            lines.append(
                f"   反对证据：{_format_ids(opposing) if opposing else '无'}"
            )
    else:
        lines.append("可能原因：暂无（证据不足，不作断言）")

    missing = report.get("missing_information", [])
    if missing:
        lines.append("缺失信息：")
        for item in missing:
            lines.append(f"- {item}")
    else:
        lines.append("缺失信息：无")

    lines.append("人工核查建议：")
    for index, item in enumerate(report.get("manual_checks", []), start=1):
        lines.append(f"{index}. {item}")
    return "\n".join(lines)


FALLBACK_REASONS = {
    "max_steps": "已达到最大工具调用步数，尚未完成全部检查。",
    "total_timeout": "总耗时超过预算，诊断被中止。",
    "no_new_evidence": "重复或无新证据的请求触发了停止条件。",
    "invalid_model_output": "模型返回了无法解析的结构化输出。",
    "invalid_report": "模型提交的最终报告未通过结构或引用校验。",
    "model_error": "模型调用出现异常。",
}


def build_fallback_report(
    stop_reason: str,
    stop_detail: str,
    collected_evidence_ids: list[str],
) -> dict[str, Any]:
    """控制器在非正常结束时生成的保守报告：明确无法确认并给出缺失信息。"""
    reason = FALLBACK_REASONS.get(stop_reason, "诊断提前停止。")
    detail = stop_detail.strip() if isinstance(stop_detail, str) else ""
    missing_detail = f"{reason} 详情：{detail}" if detail else reason
    return {
        "verdict": "inconclusive",
        "summary": f"暂时无法确认根因：{reason}",
        "phenomenon": {
            "description": "控制器在得出结论前停止；以下为本次任务已经收集到的证据编号。",
            "evidence_ids": list(dict.fromkeys(collected_evidence_ids)),
        },
        "causes": [],
        "missing_information": [
            missing_detail,
            "尚未完成对相关服务状态、应用日志、资源指标和发布记录的完整核对。",
        ],
        "manual_checks": [
            "人工查看尚未覆盖的服务状态、应用日志、资源指标与发布记录。",
            "补齐证据或修正模型输出后重新运行诊断。",
        ],
    }
