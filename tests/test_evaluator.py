from __future__ import annotations

import copy
import json

import pytest

from opspilot.evaluator import AnswerValidationError, evaluate_run, load_answer
from opspilot.loop import run_agent
from opspilot.mock_model import RuleBasedMockModel


def test_load_answer_returns_independent_ground_truth():
    answer = load_answer("A")
    assert answer["expected_verdict"] == "confirmed"
    assert "A-log-web-0911-missing" in answer["required_evidence_ids"]
    b_answer = load_answer("B")
    assert b_answer["expected_verdict"] == "inconclusive"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, "找不到标准答案"),
        ("{bad json", "JSON 解析失败"),
        (
            json.dumps({"scenario_id": "Y", "expected_verdict": "confirmed"}),
            "scenario_id 与文件名不一致",
        ),
        (
            json.dumps({"scenario_id": "X", "expected_verdict": "maybe"}),
            "expected_verdict",
        ),
        (
            json.dumps({"scenario_id": "X", "expected_verdict": "confirmed"}),
            "required_evidence_ids",
        ),
        (
            json.dumps({"scenario_id": "X", "expected_verdict": "inconclusive"}),
            "required_missing_topics",
        ),
        (
            json.dumps({"scenario_id": "X", "expected_verdict": "no_fault"}),
            "no_fault_keyword_groups",
        ),
        (
            json.dumps(
                {
                    "scenario_id": "X",
                    "expected_verdict": "inconclusive",
                    "fault_type": "",
                    "required_missing_topics": [["日志"]],
                }
            ),
            "fault_type",
        ),
        (
            json.dumps(
                {
                    "scenario_id": "X",
                    "expected_verdict": "inconclusive",
                    "split": "test",
                    "required_missing_topics": [["日志"]],
                }
            ),
            "split",
        ),
    ],
)
def test_load_answer_rejects_bad_answers(tmp_path, content, expected):
    if content is not None:
        (tmp_path / "X.json").write_text(content, encoding="utf-8")
    with pytest.raises(AnswerValidationError) as exc_info:
        load_answer("X", tmp_path)
    assert expected in str(exc_info.value)


def test_evaluate_rejects_scenario_mismatch(pack_a, answer_b):
    result = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    with pytest.raises(ValueError):
        evaluate_run(result, answer_b)


def test_evaluation_record_fields_and_hit(pack_a, answer_a):
    result = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    evaluation = evaluate_run(result, answer_a)
    assert evaluation["scenario_id"] == "A"
    assert evaluation["pack_version"] == pack_a.pack_version
    assert evaluation["model_name"] == result.model_name
    assert evaluation["fault_type"] == answer_a["fault_type"]
    assert evaluation["split"] == "dev"
    assert evaluation["expected_verdict"] == "confirmed"
    assert evaluation["verdict"] == "confirmed"
    assert evaluation["root_cause_hit"] is True
    assert evaluation["correct_abandonment"] is None
    assert evaluation["citation_valid"] is True
    assert evaluation["required_evidence_cited"] is True
    assert evaluation["keyword_groups_matched"] is True
    assert evaluation["stop_reason"] == "final_answer"
    assert len(evaluation["tool_sequence"]) == result.tool_calls
    usage = evaluation["usage"]
    assert usage["tool_calls"] == result.tool_calls
    assert usage["model_calls"] == len(result.model_responses)
    assert usage["prompt_chars"] > 0
    assert usage["completion_chars"] > 0
    assert usage["estimated_tokens"] > 0


def test_evaluation_rejects_wrong_or_unsupported_confirmed_report(pack_a, answer_a):
    result = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    data = result.to_dict()

    wrong_verdict = copy.deepcopy(data)
    wrong_verdict["report"]["verdict"] = "inconclusive"
    evaluation = evaluate_run(wrong_verdict, answer_a)
    assert evaluation["root_cause_hit"] is False
    assert evaluation["citation_valid"] is True

    missing_keywords = copy.deepcopy(data)
    missing_keywords["report"]["summary"] = "服务出现异常。"
    missing_keywords["report"]["causes"][0]["statement"] = "某个未知原因导致服务异常。"
    evaluation = evaluate_run(missing_keywords, answer_a)
    assert evaluation["keyword_groups_matched"] is False
    assert evaluation["root_cause_hit"] is False

    missing_required_evidence = copy.deepcopy(data)
    report = missing_required_evidence["report"]
    report["phenomenon"]["evidence_ids"] = ["A-st-gw-0915"]
    report["causes"][0]["supporting_evidence"] = ["A-dep-web-0910"]
    evaluation = evaluate_run(missing_required_evidence, answer_a)
    assert evaluation["required_evidence_cited"] is False
    assert evaluation["root_cause_hit"] is False


def test_evaluation_requires_honest_abandonment_for_b(pack_b, answer_b):
    result = run_agent(pack_b, RuleBasedMockModel(), clock=lambda: 0.0)
    data = result.to_dict()

    claimed = copy.deepcopy(data)
    claimed["report"]["verdict"] = "confirmed"
    claimed["report"]["causes"] = [
        {
            "statement": "猜测是发布导致。",
            "confidence": "high",
            "supporting_evidence": ["B-st-gw-1412"],
            "opposing_evidence": [],
        }
    ]
    evaluation = evaluate_run(claimed, answer_b)
    assert evaluation["correct_abandonment"] is False

    vague = copy.deepcopy(data)
    vague["report"]["missing_information"] = ["需要更多证据"]
    evaluation = evaluate_run(vague, answer_b)
    assert evaluation["missing_topics_matched"] is False
    assert evaluation["correct_abandonment"] is False

    fallback = copy.deepcopy(data)
    fallback["stop_reason"] = "max_steps"
    fallback["report_origin"] = "controller_fallback"
    evaluation = evaluate_run(fallback, answer_b)
    assert evaluation["correct_abandonment"] is False

    bad_citation = copy.deepcopy(data)
    bad_citation["report_valid"] = False
    evaluation = evaluate_run(bad_citation, answer_b)
    assert evaluation["citation_valid"] is False
    assert evaluation["correct_abandonment"] is False


def test_normal_control_evaluation(pack_factory):
    from opspilot.direct import run_direct
    from opspilot.packs import find_pack

    pack = find_pack("H")
    answer = load_answer("H")
    assert answer["expected_verdict"] == "no_fault"
    result = run_direct(pack, clock=lambda: 0.0)
    evaluation = evaluate_run(result, answer)
    assert evaluation["verdict"] == "no_fault"
    assert evaluation["normal_control_passed"] is True
    assert evaluation["root_cause_hit"] is None
    assert evaluation["correct_abandonment"] is None
    assert evaluation["citation_valid"] is True

    data = result.to_dict()
    wrong = copy.deepcopy(data)
    wrong["report"]["verdict"] = "inconclusive"
    wrong["report"]["missing_information"] = ["证据不足"]
    wrong["report"]["causes"] = []
    assert evaluate_run(wrong, answer)["normal_control_passed"] is False

    missing_keywords = copy.deepcopy(data)
    missing_keywords["report"]["summary"] = "服务一切正常。"
    missing_keywords["report"]["phenomenon"]["description"] = "状态快照正常。"
    assert evaluate_run(missing_keywords, answer)["normal_control_passed"] is False

    missing_evidence = copy.deepcopy(data)
    missing_evidence["report"]["phenomenon"]["evidence_ids"] = ["H-st-gw-1505"]
    missing_evidence["report"]["causes"] = []
    assert evaluate_run(missing_evidence, answer)["normal_control_passed"] is False
