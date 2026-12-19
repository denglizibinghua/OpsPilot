from __future__ import annotations

import copy
import json

import pytest

from opspilot.evaluator import evaluate_run
from opspilot.loop import (
    CheckpointError,
    LoopConfig,
    resume_agent,
    run_agent,
)
from opspilot.mock_model import RuleBasedMockModel
from opspilot.session import (
    SessionError,
    ask_followup,
    followup_from_trace,
)


class SpyRuleModel:
    name = "spy-rule-mock"

    def __init__(self):
        self.contexts: list[dict] = []
        self.inner = RuleBasedMockModel()

    def respond(self, context):
        self.contexts.append(copy.deepcopy(context))
        return self.inner.respond(context)


def test_context_compaction_preserves_all_evidence_ids(pack_a):
    model = SpyRuleModel()
    config = LoopConfig(context_max_chars=6000, recent_full_steps=1)
    result = run_agent(pack_a, model, config, clock=lambda: 0.0)
    assert result.stop_reason == "final_answer"
    assert result.report["verdict"] == "confirmed"
    assert result.report_valid is True
    assert any(event["compacted"] for event in result.model_events)
    for event in result.model_events:
        if event["compacted"]:
            assert event["sent_chars"] < event["input_chars"]

    compacted_contexts = [
        (context, event)
        for context, event in zip(model.contexts, result.model_events)
        if event["compacted"]
    ]
    assert compacted_contexts
    for context, _event in compacted_contexts:
        assert "context_note" in context
        observations = context["observations"]
        for observation, step in zip(observations, result.steps):
            assert observation["evidence_ids"] == step["evidence_ids"]
            assert observation.get("evidence_compacted") is True
            # 摘要仍保留模型判断状态所需的关键字段和证据编号
            for item in observation["evidence"]:
                assert isinstance(item.get("id"), str)
                if item.get("kind") == "status":
                    assert "state" in item


def test_long_logs_are_compacted_but_keep_decision_markers(pack_factory):
    marker = "upstream payments: request timeout after 3000ms "
    padding = "verbose-log-payload " * 120
    records = [
        {
            "id": "T-st-gw",
            "kind": "status",
            "timestamp": "2026-01-01T00:10:00Z",
            "source": "status-snapshot",
            "service": "gateway",
            "state": "degraded",
            "detail": "首页 502",
        },
        {
            "id": "T-log-gw",
            "kind": "log",
            "timestamp": "2026-01-01T00:10:01Z",
            "source": "gateway-log",
            "service": "gateway",
            "level": "error",
            "message": "upstream=web: timeout; GET / -> 502",
        },
        {
            "id": "T-st-web",
            "kind": "status",
            "timestamp": "2026-01-01T00:10:02Z",
            "source": "status-snapshot",
            "service": "web",
            "state": "degraded",
            "detail": "调用上游 payments 超时",
        },
    ]
    for index in range(15):
        records.append(
            {
                "id": f"T-log-web-{index:02d}",
                "kind": "log",
                "timestamp": f"2026-01-01T00:09:{index:02d}Z",
                "source": "web-app-log",
                "service": "web",
                "level": "error",
                "message": marker + padding + f" request_id={index}",
            }
        )
    records.extend(
        [
            {
                "id": "T-met-web",
                "kind": "metric",
                "timestamp": "2026-01-01T00:10:03Z",
                "source": "metrics-snapshot",
                "service": "web",
                "name": "error_rate",
                "value": 0.31,
                "unit": "ratio",
            },
            {
                "id": "T-dep-web",
                "kind": "deployment",
                "timestamp": "2026-01-01T00:02:00Z",
                "source": "deploy-record",
                "service": "web",
                "version": "web-1.0.0",
                "artifact": "web-1.0.0.tar.gz",
                "artifact_format": "tar.gz",
                "artifact_layout": "server.js",
                "entrypoint": "node server.js",
                "result": "deployed",
            },
        ]
    )
    pack = pack_factory(records)
    model = RuleBasedMockModel()
    config = LoopConfig(context_max_chars=6000, recent_full_steps=1)
    result = run_agent(pack, model, config, clock=lambda: 0.0)
    assert result.stop_reason == "final_answer"
    assert result.report["verdict"] == "confirmed"
    assert result.report_valid is True
    assert any(event["compacted"] for event in result.model_events)
    big_call = max(result.model_events, key=lambda event: event["input_chars"])
    assert big_call["input_chars"] > 20000
    assert big_call["sent_chars"] < big_call["input_chars"]
    long_log_step = next(
        step for step in result.steps if step["tool"] == "query_application_logs"
        and step["arguments"]["service"] == "web"
    )
    assert len(long_log_step["evidence_ids"]) == 15
    cited = {
        item
        for cause in result.report["causes"]
        for item in cause["supporting_evidence"]
    }
    assert any(item.startswith("T-log-web-") for item in cited)


class InterruptAfterFirstResponse:
    name = "rule-mock-v1"

    def __init__(self):
        self.calls = 0
        self.inner = RuleBasedMockModel()

    def respond(self, context):
        self.calls += 1
        if self.calls == 2:
            raise KeyboardInterrupt
        return self.inner.respond(context)


def test_checkpoint_interrupt_and_resume(pack_a, answer_a, tmp_path, fake_clock):
    checkpoint = tmp_path / "task-A.ckpt.json"
    with pytest.raises(KeyboardInterrupt):
        run_agent(
            pack_a,
            InterruptAfterFirstResponse(),
            clock=fake_clock,
            checkpoint_path=checkpoint,
        )
    running = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert running["checkpoint_status"] == "running"
    assert len(running["steps"]) == 1
    assert running["steps"][0]["tool"] == "get_service_status"
    assert len(running["model_responses"]) == 1

    resumed = resume_agent(
        checkpoint,
        RuleBasedMockModel(),
        pack=pack_a,
        clock=fake_clock,
    )
    assert resumed.stop_reason == "final_answer"
    assert resumed.report_origin == "model"
    assert resumed.tool_calls == 5
    assert len(resumed.steps) == 5
    assert resumed.report["verdict"] == "confirmed"
    assert evaluate_run(resumed, answer_a)["root_cause_hit"] is True
    assert resumed.model_events[0]["call"] == 1
    assert len(resumed.model_events) == 6

    done = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert done["checkpoint_status"] == "done"
    assert done["report"] == resumed.report
    with pytest.raises(CheckpointError):
        resume_agent(checkpoint, RuleBasedMockModel(), pack=pack_a, clock=fake_clock)

    uninterrupted = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    assert resumed.report == uninterrupted.report
    assert [
        (step["tool"], step["arguments"], step["evidence_ids"])
        for step in resumed.steps
    ] == [
        (step["tool"], step["arguments"], step["evidence_ids"])
        for step in uninterrupted.steps
    ]


def test_resume_rejects_bad_or_mismatched_checkpoints(pack_a, tmp_path):
    with pytest.raises(CheckpointError):
        resume_agent(tmp_path / "missing.json", RuleBasedMockModel(), pack=pack_a)
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(CheckpointError):
        resume_agent(broken, RuleBasedMockModel(), pack=pack_a)
    bad_status = tmp_path / "bad_status.json"
    bad_status.write_text(
        json.dumps({"checkpoint_status": "weird"}), encoding="utf-8"
    )
    with pytest.raises(CheckpointError):
        resume_agent(bad_status, RuleBasedMockModel(), pack=pack_a)
    wrong_pack = tmp_path / "wrong_pack.json"
    wrong_pack.write_text(
        json.dumps(
            {
                "checkpoint_status": "running",
                "scenario_id": "B",
                "pack_version": pack_a.pack_version,
                "config": LoopConfig().to_dict(),
                "steps": [],
                "model_responses": [],
                "model_events": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CheckpointError):
        resume_agent(wrong_pack, RuleBasedMockModel(), pack=pack_a)


def test_followup_multi_turn_and_task_isolation(tmp_path, pack_a, pack_b):
    run_a = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    run_b = run_agent(pack_b, RuleBasedMockModel(), clock=lambda: 0.0)
    assert run_a.task_id != run_b.task_id
    trace_a = tmp_path / "trace_a.json"
    trace_b = tmp_path / "trace_b.json"
    trace_a.write_text(
        json.dumps(run_a.to_dict(), ensure_ascii=False), encoding="utf-8"
    )
    trace_b.write_text(
        json.dumps(run_b.to_dict(), ensure_ascii=False), encoding="utf-8"
    )
    sessions = tmp_path / "sessions"

    path_a1, _session_a1, ans1 = followup_from_trace(
        trace_a, "还需要哪些人工核查？", sessions_dir=sessions
    )
    assert path_a1.name == f"{run_a.task_id}.json"
    assert ans1["turn"] == 1
    assert ans1["scenario_id"] == "A"
    assert "核对发布制品" in ans1["answer"]
    assert "回退" in ans1["answer"]

    _, session_a2, ans2 = followup_from_trace(
        trace_a, "还缺什么信息？", sessions_dir=sessions
    )
    assert ans2["turn"] == 2
    assert "没有列出缺失信息" in ans2["answer"]
    assert len(session_a2["turns"]) == 2

    _, _, ans3 = followup_from_trace(
        trace_a, "引用了哪些证据？", sessions_dir=sessions
    )
    assert ans3["turn"] == 3
    assert "A-log-web-0911-missing" in ans3["answer"]
    assert "A-dep-web-0910" in ans3["answer"]
    assert set(ans3["cited_evidence_ids"]) <= set(run_a.evidence_ids)
    assert all(item.startswith("A-") for item in ans3["cited_evidence_ids"])

    path_b, _session_b, ans_b = followup_from_trace(
        trace_b, "缺少哪些信息？", sessions_dir=sessions
    )
    assert path_b.name == f"{run_b.task_id}.json"
    assert path_b != path_a1
    assert "web" in ans_b["answer"]
    assert "日志" in ans_b["answer"]
    assert "构建产物" not in ans_b["answer"]
    assert "A-" not in ans_b["answer"]

    _, _, ans_b2 = followup_from_trace(
        trace_b, "引用了哪些证据？", sessions_dir=sessions
    )
    assert ans_b2["cited_evidence_ids"]
    assert all(item.startswith("B-") for item in ans_b2["cited_evidence_ids"])
    assert "A-" not in ans_b2["answer"]

    session_a_after = json.loads(path_a1.read_text(encoding="utf-8"))
    assert len(session_a_after["turns"]) == 3
    assert all(turn["scenario_id"] == "A" for turn in session_a_after["turns"])

    with pytest.raises(SessionError):
        ask_followup(session_a_after, "   ")

    mismatched = json.loads(trace_a.read_text(encoding="utf-8"))
    mismatched["scenario_id"] = "B"
    mismatched_path = tmp_path / "mismatched.json"
    mismatched_path.write_text(
        json.dumps(mismatched, ensure_ascii=False), encoding="utf-8"
    )
    with pytest.raises(SessionError):
        followup_from_trace(
            mismatched_path, "引用了哪些证据？", sessions_dir=sessions
        )
