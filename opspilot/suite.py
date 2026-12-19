"""批量评测、分组指标与失败归因。

在现有单场景评测之上，对一个评测集运行固定流程、直接材料和自主工具，
输出根因命中率、正确放弃率、正常对照通过率、错误断言率、引用/证据支持、
工具成功率、调用次数、耗时与模型用量，并给每个失败样本归因。
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .baseline import run_baseline
from .compare import METHOD_LABELS
from .direct import DirectConfig, run_direct
from .evaluator import evaluate_run
from .loop import LoopConfig, run_agent
from .mock_model import RuleBasedMockModel
from .models import FaultPack

VALID_METHODS = ("fixed", "direct", "agent")
PASS_FIELDS = {
    "confirmed": "root_cause_hit",
    "inconclusive": "correct_abandonment",
    "no_fault": "normal_control_passed",
}
FAILURE_CATEGORIES = (
    "tool_selection",
    "evidence_acquisition",
    "context_loss",
    "judgment",
    "report_generation",
)
FAULT_TYPE_LABELS = {
    "artifact_entrypoint_mismatch": "产物入口不匹配",
    "missing_evidence": "缺少后端证据",
    "disk_full": "日志磁盘写满",
    "database_unavailable": "数据库不可用",
    "cache_unavailable": "缓存不可用",
    "upstream_timeout": "上游超时",
    "connection_pool_exhaustion": "连接池耗尽",
    "normal_control": "正常对照",
    "memory_exhaustion": "内存耗尽",
    "partial_evidence": "仅有部分证据",
    "dns_failure": "DNS 解析失败",
    "tls_certificate_expired": "TLS 证书过期",
    "db_lock_wait": "数据库锁等待",
    "thread_pool_exhaustion": "线程池耗尽",
    "configuration_error": "配置错误",
    "database_auth_failed": "数据库认证失败",
}


def normalize_methods(methods: Iterable[str]) -> list[str]:
    result: list[str] = []
    for method in methods:
        if not isinstance(method, str) or not method.strip():
            raise ValueError("评测方法必须是非空字符串")
        name = method.strip()
        if name not in VALID_METHODS:
            raise ValueError(
                f"未知评测方法: {name!r}；可选 {', '.join(VALID_METHODS)}"
            )
        if name not in result:
            result.append(name)
    if not result:
        raise ValueError("至少选择一种评测方法")
    return result


def _passed(evaluation: dict[str, Any]) -> bool:
    expected = evaluation.get("expected_verdict")
    field = PASS_FIELDS.get(expected)
    return bool(field and evaluation.get(field) is True)


def _failure(
    category: str,
    reason: str,
    **details: Any,
) -> dict[str, Any]:
    return {"category": category, "reason": reason, **details}


def attribute_failure(
    run_data: dict[str, Any],
    evaluation: dict[str, Any],
    answer: dict[str, Any],
) -> dict[str, Any] | None:
    """把一次未通过的评测归到五类原因之一；通过时返回 None。"""
    if _passed(evaluation):
        return None

    expected = str(answer.get("expected_verdict") or "")
    verdict = evaluation.get("verdict")
    stop_reason = run_data.get("stop_reason")
    required_ids = list(answer.get("required_evidence_ids") or [])
    collected_ids = set(run_data.get("evidence_ids") or [])
    cited_ids = set(evaluation.get("cited_evidence_ids") or [])
    uncollected = [item for item in required_ids if item not in collected_ids]
    uncited = [
        item
        for item in required_ids
        if item in collected_ids and item not in cited_ids
    ]
    compacted = any(
        bool(event.get("compacted"))
        for event in (run_data.get("model_events") or [])
        if isinstance(event, dict)
    )

    if stop_reason != "final_answer":
        if stop_reason in {"invalid_model_output", "invalid_report", "model_error"}:
            return _failure(
                "report_generation",
                f"停止原因为 {stop_reason}：{run_data.get('stop_detail', '')}",
                stop_reason=stop_reason,
            )
        return _failure(
            "tool_selection",
            f"模型/控制器因 {stop_reason} 提前停止：{run_data.get('stop_detail', '')}",
            stop_reason=stop_reason,
        )

    if evaluation.get("citation_valid") is not True:
        return _failure(
            "report_generation",
            "最终报告结构或证据引用未通过校验。",
            stop_reason=stop_reason,
        )

    if uncollected:
        return _failure(
            "evidence_acquisition",
            f"最终未收集到必需证据: {', '.join(uncollected)}",
            missing_required_evidence_ids=uncollected,
        )

    if expected == "confirmed" and verdict != "confirmed":
        return _failure(
            "judgment",
            f"预期 confirmed，实际结论为 {verdict}，未命中根因。",
            expected_verdict=expected,
            verdict=verdict,
        )

    if expected == "no_fault" and verdict != "no_fault":
        if verdict == "confirmed":
            return _failure(
                "judgment",
                "正常对照被误报为 confirmed 故障。",
                expected_verdict=expected,
                verdict=verdict,
            )
        return _failure(
            "judgment",
            "正常对照返回 inconclusive，属于过度保守。",
            expected_verdict=expected,
            verdict=verdict,
        )

    if expected in {"confirmed", "no_fault"} and uncited:
        if compacted:
            return _failure(
                "context_loss",
                (
                    "已收集必需证据但报告未引用，且调用过程中发生过上下文压缩: "
                    + ", ".join(uncited)
                ),
                missing_cited_evidence_ids=uncited,
            )
        return _failure(
            "report_generation",
            "已收集必需证据但最终报告没有引用: " + ", ".join(uncited),
            missing_cited_evidence_ids=uncited,
        )

    if expected == "confirmed":
        if evaluation.get("keyword_groups_matched") is not True:
            return _failure(
                "judgment",
                "结论为 confirmed，但原因表述未覆盖预期根因关键词。",
                expected_verdict=expected,
                verdict=verdict,
            )
        return _failure(
            "judgment",
            "结论为 confirmed，但未满足根因命中判定。",
            expected_verdict=expected,
            verdict=verdict,
        )

    if expected == "inconclusive":
        if verdict == "confirmed":
            return _failure(
                "judgment",
                "预期 correct abandonment（inconclusive），实际给出 confirmed 错误断言。",
                expected_verdict=expected,
                verdict=verdict,
            )
        if verdict != "inconclusive":
            return _failure(
                "judgment",
                f"预期 inconclusive，实际结论为 {verdict}。",
                expected_verdict=expected,
                verdict=verdict,
            )
        if evaluation.get("missing_topics_matched") is not True:
            return _failure(
                "report_generation",
                "结论为 inconclusive，但缺失信息未覆盖标准答案要求的主题。",
                expected_verdict=expected,
                verdict=verdict,
            )
        return _failure(
            "judgment",
            "结论为 inconclusive，但未满足正确放弃判定。",
            expected_verdict=expected,
            verdict=verdict,
        )

    if evaluation.get("keyword_groups_matched") is not True:
        return _failure(
            "judgment",
            "正常对照结论为 no_fault，但摘要/现象未说明健康依据。",
            expected_verdict=expected,
            verdict=verdict,
        )
    return _failure(
        "judgment",
        "正常对照未满足通过判定。",
        expected_verdict=expected,
        verdict=verdict,
    )


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


def _average(total: float, count: int) -> float | None:
    if count == 0:
        return None
    return round(total / count, 4)


def summarize_cases(cases: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """对一组用例结果计算统计指标；分母为 0 的比率返回 None。"""
    items = list(cases)
    sample_count = len(items)
    passed_count = sum(1 for item in items if _passed(item["evaluation"]))

    def expected_subset(expected: str, field: str) -> tuple[int, int]:
        subset = [
            item
            for item in items
            if item["evaluation"].get("expected_verdict") == expected
        ]
        hits = sum(1 for item in subset if item["evaluation"].get(field) is True)
        return hits, len(subset)

    root_hits, root_total = expected_subset("confirmed", "root_cause_hit")
    abandoned, abandon_total = expected_subset(
        "inconclusive", "correct_abandonment"
    )
    normal_passed, normal_total = expected_subset(
        "no_fault", "normal_control_passed"
    )

    wrong_assertions = sum(
        1
        for item in items
        if item["evaluation"].get("verdict") == "confirmed"
        and item["evaluation"].get("expected_verdict") != "confirmed"
    )
    citation_valid_count = sum(
        1
        for item in items
        if item["evaluation"].get("citation_valid") is True
    )
    evidence_support_count = sum(
        1
        for item in items
        if item["evaluation"].get("citation_valid") is True
        and item["evaluation"].get("required_evidence_cited") is not False
    )

    tool_attempts = 0
    tool_successes = 0
    failure_counts = {category: 0 for category in FAILURE_CATEGORIES}
    for item in items:
        for step in item["run"].get("steps") or []:
            if not isinstance(step, dict):
                continue
            tool_attempts += 1
            if step.get("status") in {"ok", "empty"}:
                tool_successes += 1
        failure = item.get("failure")
        if isinstance(failure, dict):
            category = str(failure.get("category") or "unclassified")
            failure_counts[category] = failure_counts.get(category, 0) + 1

    total_tool_calls = sum(
        int(item["run"].get("tool_calls") or 0) for item in items
    )
    total_model_calls = 0
    total_elapsed = 0.0
    total_estimated_tokens = 0
    api_calls = 0
    total_api_tokens = 0
    for item in items:
        usage = item["evaluation"].get("usage") or {}
        total_model_calls += int(usage.get("model_calls") or 0)
        total_elapsed += float(item["run"].get("elapsed_ms") or 0.0)
        total_estimated_tokens += int(usage.get("estimated_tokens") or 0)
        api_calls += int(usage.get("api_calls") or 0)
        total_api_tokens += int(usage.get("api_total_tokens") or 0)

    return {
        "sample_count": sample_count,
        "passed_count": passed_count,
        "pass_rate": _ratio(passed_count, sample_count),
        "root_cause_hit_count": root_hits,
        "root_cause_sample_count": root_total,
        "root_cause_hit_rate": _ratio(root_hits, root_total),
        "correct_abandonment_count": abandoned,
        "abandonment_sample_count": abandon_total,
        "correct_abandonment_rate": _ratio(abandoned, abandon_total),
        "normal_control_passed_count": normal_passed,
        "normal_control_sample_count": normal_total,
        "normal_control_pass_rate": _ratio(normal_passed, normal_total),
        "wrong_assertion_count": wrong_assertions,
        "wrong_assertion_rate": _ratio(wrong_assertions, sample_count),
        "citation_valid_count": citation_valid_count,
        "citation_valid_rate": _ratio(citation_valid_count, sample_count),
        "evidence_support_count": evidence_support_count,
        "evidence_support_rate": _ratio(evidence_support_count, sample_count),
        "tool_success_count": tool_successes,
        "tool_attempt_count": tool_attempts,
        "tool_success_rate": _ratio(tool_successes, tool_attempts),
        "average_tool_calls": _average(total_tool_calls, sample_count),
        "average_model_calls": _average(total_model_calls, sample_count),
        "average_elapsed_ms": _average(total_elapsed, sample_count),
        "total_estimated_tokens": total_estimated_tokens,
        "average_estimated_tokens": _average(total_estimated_tokens, sample_count),
        "api_calls": api_calls,
        "total_api_tokens": total_api_tokens,
        "average_api_tokens": _average(total_api_tokens, sample_count),
        "failure_counts": failure_counts,
    }


def _group_cases(
    cases: Sequence[dict[str, Any]], key_fn
) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        grouped.setdefault(str(key_fn(case)), []).append(case)
    return {
        key: summarize_cases(grouped[key])
        for key in sorted(grouped)
    }


def aggregate_suite(
    cases_by_method: dict[str, list[dict[str, Any]]],
    *,
    scenario_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    methods = list(cases_by_method)
    if scenario_ids is None:
        first_cases = cases_by_method[methods[0]] if methods else []
        scenario_ids = [case["scenario_id"] for case in first_cases]
    pack_versions: dict[str, str] = {}
    scenario_splits: dict[str, str] = {}
    model_names: dict[str, list[str]] = {}
    for method in methods:
        names: set[str] = set()
        for case in cases_by_method[method]:
            pack_versions[case["scenario_id"]] = case["pack_version"]
            scenario_splits[case["scenario_id"]] = (
                case.get("split") or "unclassified"
            )
            names.add(str(case["run"].get("model_name")))
        model_names[method] = sorted(names)

    failures: dict[str, list[dict[str, Any]]] = {}
    for method in methods:
        items: list[dict[str, Any]] = []
        for case in cases_by_method[method]:
            failure = case.get("failure")
            if not isinstance(failure, dict):
                continue
            evaluation = case["evaluation"]
            items.append(
                {
                    "scenario_id": case["scenario_id"],
                    "fault_type": case.get("fault_type"),
                    "expected_verdict": evaluation.get("expected_verdict"),
                    "verdict": evaluation.get("verdict"),
                    "stop_reason": evaluation.get("stop_reason"),
                    "category": failure.get("category"),
                    "reason": failure.get("reason"),
                }
            )
        failures[method] = items

    return {
        "suite": {
            "scenario_ids": list(scenario_ids),
            "sample_count": len(scenario_ids),
            "methods": methods,
            "model_names": model_names,
            "pack_versions": pack_versions,
            "scenario_splits": scenario_splits,
        },
        "overall": {
            method: summarize_cases(cases_by_method[method])
            for method in methods
        },
        "by_expected_verdict": {
            method: _group_cases(
                cases_by_method[method],
                lambda case: case["evaluation"].get("expected_verdict"),
            )
            for method in methods
        },
        "by_fault_type": {
            method: _group_cases(
                cases_by_method[method],
                lambda case: case.get("fault_type") or "unclassified",
            )
            for method in methods
        },
        "by_split": {
            method: _group_cases(
                cases_by_method[method],
                lambda case: case.get("split") or "unclassified",
            )
            for method in methods
        },
        "failures": failures,
    }


def run_evaluation_suite(
    packs: Sequence[FaultPack],
    answers: dict[str, dict[str, Any]],
    *,
    methods: Iterable[str] = VALID_METHODS,
    agent_config: LoopConfig | None = None,
    direct_config: DirectConfig | None = None,
    agent_model: Any | None = None,
    direct_model: Any | None = None,
    clock=None,
) -> dict[str, Any]:
    """在一个或多个场景上运行指定方法，并返回逐场景结果与统计汇总。"""
    pack_list = list(packs)
    if not pack_list:
        raise ValueError("评测集至少需要一个故障包")
    selected_methods = normalize_methods(methods)
    agent_config = agent_config or LoopConfig()
    direct_config = direct_config or DirectConfig()
    if agent_model is None:
        agent_model = RuleBasedMockModel()

    for pack in pack_list:
        answer = answers.get(pack.scenario_id)
        if not isinstance(answer, dict):
            raise ValueError(f"缺少场景 {pack.scenario_id} 的标准答案")
        if answer.get("scenario_id") != pack.scenario_id:
            raise ValueError(
                f"场景 {pack.scenario_id} 的标准答案 scenario_id 不一致"
            )

    cases_by_method: dict[str, list[dict[str, Any]]] = {
        method: [] for method in selected_methods
    }
    for pack in pack_list:
        answer = answers[pack.scenario_id]
        for method in selected_methods:
            if method == "fixed":
                result = run_baseline(pack, clock=clock)
            elif method == "direct":
                result = run_direct(
                    pack,
                    config=direct_config,
                    model=direct_model,
                    clock=clock,
                )
            else:
                result = run_agent(
                    pack,
                    agent_model,
                    agent_config,
                    clock=clock,
                )
            run_data = result.to_dict()
            evaluation = evaluate_run(result, answer)
            cases_by_method[method].append(
                {
                    "scenario_id": pack.scenario_id,
                    "pack_version": pack.pack_version,
                    "fault_type": answer.get("fault_type"),
                    "split": answer.get("split") or "unclassified",
                    "expected_verdict": answer.get("expected_verdict"),
                    "passed": _passed(evaluation),
                    "evaluation": evaluation,
                    "run": run_data,
                    "failure": attribute_failure(run_data, evaluation, answer),
                }
            )

    scenario_ids = [pack.scenario_id for pack in pack_list]
    summary = aggregate_suite(cases_by_method, scenario_ids=scenario_ids)
    return {
        "suite": summary["suite"],
        "cases": cases_by_method,
        "summary": summary,
    }


def _percent(value: Any) -> str:
    if value is None:
        return "-"
    return f"{float(value) * 100:.1f}%"


def _number(value: Any, digits: int = 1) -> str:
    if value is None:
        return "-"
    return f"{float(value):.{digits}f}"


def _fault_label(fault_type: str) -> str:
    label = FAULT_TYPE_LABELS.get(fault_type)
    return f"{fault_type}（{label}）" if label else fault_type


def format_suite_summary(ledger: dict[str, Any]) -> str:
    """把批量评测结果格式化为稳定的中文表格与失败归因。"""
    summary = ledger["summary"]
    suite = summary["suite"]
    methods = list(suite["methods"])
    split_counts: dict[str, int] = {}
    for split in suite["scenario_splits"].values():
        split_counts[split] = split_counts.get(split, 0) + 1
    split_text = "、".join(
        f"{split} {split_counts[split]}" for split in sorted(split_counts)
    )
    lines = [
        (
            f"评测集: {suite['sample_count']} 个场景"
            f"（{', '.join(suite['scenario_ids'])}） | "
            f"数据划分: {split_text} | "
            f"方法: {', '.join(METHOD_LABELS.get(method, method) for method in methods)}"
        ),
        "",
        "总体指标:",
        (
            "方法 | 样本 | 通过率 | 根因命中率 | 正确放弃率 | 正常对照通过率 | "
            "错误断言率 | 引用有效率 | 证据支持率 | 工具成功率 | 平均工具调用 | "
            "平均耗时ms | 估算tokens | API tokens"
        ),
    ]
    for method in methods:
        item = summary["overall"][method]
        api_tokens = (
            str(item["total_api_tokens"]) if item["api_calls"] > 0 else "-"
        )
        lines.append(
            " | ".join(
                [
                    METHOD_LABELS.get(method, method),
                    str(item["sample_count"]),
                    _percent(item["pass_rate"]),
                    _percent(item["root_cause_hit_rate"]),
                    _percent(item["correct_abandonment_rate"]),
                    _percent(item["normal_control_pass_rate"]),
                    _percent(item["wrong_assertion_rate"]),
                    _percent(item["citation_valid_rate"]),
                    _percent(item["evidence_support_rate"]),
                    _percent(item["tool_success_rate"]),
                    _number(item["average_tool_calls"], 2),
                    _number(item["average_elapsed_ms"]),
                    str(item["total_estimated_tokens"]),
                    api_tokens,
                ]
            )
        )

    lines.extend(
        [
            "",
            "按期望结论:",
            (
                "方法 | 期望结论 | 样本 | 通过率 | 错误断言率 | "
                "平均工具调用 | 平均耗时ms | 估算tokens | API tokens"
            ),
        ]
    )
    for method in methods:
        groups = summary["by_expected_verdict"][method]
        for expected in ("confirmed", "inconclusive", "no_fault"):
            if expected not in groups:
                continue
            item = groups[expected]
            api_tokens = (
                str(item["total_api_tokens"]) if item["api_calls"] > 0 else "-"
            )
            lines.append(
                " | ".join(
                    [
                        METHOD_LABELS.get(method, method),
                        expected,
                        str(item["sample_count"]),
                        _percent(item["pass_rate"]),
                        _percent(item["wrong_assertion_rate"]),
                        _number(item["average_tool_calls"], 2),
                        _number(item["average_elapsed_ms"]),
                        str(item["total_estimated_tokens"]),
                        api_tokens,
                    ]
                )
            )

    lines.extend(
        [
            "",
            "按故障类型:",
            (
                "方法 | 故障类型 | 样本 | 通过率 | 错误断言率 | "
                "平均工具调用 | 平均耗时ms | 估算tokens | API tokens"
            ),
        ]
    )
    for method in methods:
        groups = summary["by_fault_type"][method]
        for fault_type, item in groups.items():
            api_tokens = (
                str(item["total_api_tokens"]) if item["api_calls"] > 0 else "-"
            )
            lines.append(
                " | ".join(
                    [
                        METHOD_LABELS.get(method, method),
                        _fault_label(fault_type),
                        str(item["sample_count"]),
                        _percent(item["pass_rate"]),
                        _percent(item["wrong_assertion_rate"]),
                        _number(item["average_tool_calls"], 2),
                        _number(item["average_elapsed_ms"]),
                        str(item["total_estimated_tokens"]),
                        api_tokens,
                    ]
                )
            )

    lines.extend(
        [
            "",
            "按数据划分:",
            (
                "方法 | 数据划分 | 样本 | 通过率 | 错误断言率 | "
                "平均工具调用 | 平均耗时ms | 估算tokens | API tokens"
            ),
        ]
    )
    for method in methods:
        groups = summary["by_split"][method]
        for split, item in groups.items():
            api_tokens = (
                str(item["total_api_tokens"]) if item["api_calls"] > 0 else "-"
            )
            lines.append(
                " | ".join(
                    [
                        METHOD_LABELS.get(method, method),
                        split,
                        str(item["sample_count"]),
                        _percent(item["pass_rate"]),
                        _percent(item["wrong_assertion_rate"]),
                        _number(item["average_tool_calls"], 2),
                        _number(item["average_elapsed_ms"]),
                        str(item["total_estimated_tokens"]),
                        api_tokens,
                    ]
                )
            )

    lines.extend(["", "失败归因:"])
    any_failure = False
    for method in methods:
        for failure in summary["failures"][method]:
            any_failure = True
            fault = failure.get("fault_type") or "unclassified"
            lines.append(
                f"- [{METHOD_LABELS.get(method, method)}] "
                f"{failure['scenario_id']}（{_fault_label(fault)}）: "
                f"{failure['category']} — {failure['reason']}"
            )
    if not any_failure:
        lines.append("无")
    return "\n".join(lines)
