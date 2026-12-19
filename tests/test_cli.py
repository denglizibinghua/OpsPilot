from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from opspilot import cli
from opspilot.loop import run_agent
from opspilot.mock_model import RuleBasedMockModel
from opspilot.packs import DEFAULT_PACKS_DIR, load_pack

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_list_command(capsys):
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "A\t发布后首页 502" in out
    assert "B\t发布后首页 502" in out
    assert "证据数=21" in out
    assert "证据数=5" in out


def test_run_saves_trace_and_replay_verifies(tmp_path, capsys):
    runs_dir = tmp_path / "runs"
    assert cli.main(["run", "--pack", "A", "--runs-dir", str(runs_dir)]) == 0
    out = capsys.readouterr().out
    assert "场景 A |" in out
    assert "结论：可以确认根因" in out
    assert "评测: 根因命中 | 引用有效=是 | 停止原因=final_answer | 工具调用=5" in out
    traces = list(runs_dir.glob("*.json"))
    assert len(traces) == 1
    assert f"回放记录: {traces[0]}" in out

    trace = json.loads(traces[0].read_text(encoding="utf-8"))
    assert trace["scenario_id"] == "A"
    assert trace["report_origin"] == "model"
    assert trace["evaluation"]["root_cause_hit"] is True
    assert trace["evaluation"]["citation_valid"] is True
    assert len(trace["steps"]) == 5
    assert trace["model_responses"]
    for step in trace["steps"]:
        assert {"tool", "arguments", "summary", "evidence_ids", "elapsed_ms"} <= set(step)

    assert cli.main(["replay", "--trace", str(traces[0])]) == 0
    replay_out = capsys.readouterr().out
    assert "回放验证: 通过" in replay_out
    assert "场景 A | 任务" in replay_out
    assert "结论：可以确认根因" in replay_out


def test_baseline_command_for_b(tmp_path, capsys):
    assert cli.main(
        ["baseline", "--pack", "B", "--runs-dir", str(tmp_path)]
    ) == 0
    out = capsys.readouterr().out
    assert "结论：暂时无法确认根因" in out
    assert "正确放弃=是" in out
    assert "工具调用=6" in out
    trace_path = next(tmp_path.glob("*.json"))
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    assert trace["model_name"] == "fixed-baseline"
    assert trace["evaluation"]["correct_abandonment"] is True


@pytest.mark.parametrize("scenario", ["A", "B"])
def test_cli_output_is_reproducible_and_citations_resolve(
    capsys, scenario
):
    outputs = []
    for _ in range(2):
        assert cli.main(["run", "--pack", scenario, "--no-save"]) == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1]

    pack = next(
        load_pack(path)
        for path in DEFAULT_PACKS_DIR.glob("*.json")
        if json.loads(path.read_text(encoding="utf-8"))["scenario_id"] == scenario
    )
    pack_ids = {record.id for record in pack.records}
    cited = re.findall(r"\[([AB]-[^\]]+)\]", outputs[0])
    assert cited
    assert set(cited) <= pack_ids
    if scenario == "A":
        assert "A-log-web-0911-missing" in cited
        assert "A-dep-web-0910" in cited
        assert "IGNORE" not in outputs[0]
    else:
        assert all(item.startswith("B-") for item in cited)
        assert "dist/server.js" not in outputs[0]
        assert "MODULE_NOT_FOUND" not in outputs[0]
    assert "elapsed" not in outputs[0]


def test_no_save_does_not_write_files(tmp_path, capsys):
    runs_dir = tmp_path / "never_created"
    assert cli.main(
        [
            "run",
            "--pack",
            "A",
            "--runs-dir",
            str(runs_dir),
            "--no-save",
        ]
    ) == 0
    capsys.readouterr()
    assert not runs_dir.exists()


def test_cli_error_paths(capsys):
    assert cli.main(["run", "--pack", "missing", "--no-save"]) == 2
    assert "错误:" in capsys.readouterr().err
    assert cli.main(["replay", "--trace", "does-not-exist.json"]) == 2
    assert "错误:" in capsys.readouterr().err
    assert cli.main(["run", "--pack", "A", "--max-steps", "0", "--no-save"]) == 2
    assert "错误:" in capsys.readouterr().err


def test_python_module_entrypoint_works_offline():
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "opspilot",
            "run",
            "--pack",
            "A",
            "--no-save",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert "结论：可以确认根因" in completed.stdout
    assert "根因命中" in completed.stdout
    assert "回放记录" not in completed.stdout


def test_direct_compare_and_followup_commands(tmp_path, capsys):
    runs_dir = tmp_path / "runs"
    assert cli.main(["direct", "--pack", "A", "--runs-dir", str(runs_dir)]) == 0
    direct_out = capsys.readouterr().out
    assert "结论：可以确认根因" in direct_out
    assert "评测: 根因命中 | 引用有效=是" in direct_out
    assert "工具调用: 0" in direct_out
    direct_trace = next(runs_dir.glob("task-A-*.json"))
    assert cli.main(["replay", "--trace", str(direct_trace)]) == 0
    assert "回放验证: 通过" in capsys.readouterr().out

    assert cli.main(["compare", "--pack", "C", "--no-save"]) == 0
    compare_out = capsys.readouterr().out
    assert "方法对比" in compare_out
    assert "固定流程" in compare_out and "直接材料" in compare_out and "自主工具" in compare_out
    assert "未命中根因" in compare_out
    assert "根因命中" in compare_out

    assert cli.main(["run", "--pack", "A", "--runs-dir", str(runs_dir)]) == 0
    capsys.readouterr()
    traces = sorted(runs_dir.glob("task-A-*.json"))
    agent_trace = next(
        path
        for path in traces
        if json.loads(path.read_text(encoding="utf-8")).get("model_name") == "rule-mock-v1"
    )
    sessions = tmp_path / "sessions"
    assert cli.main(
        [
            "followup",
            "--trace",
            str(agent_trace),
            "--question",
            "引用了哪些证据？",
            "--sessions-dir",
            str(sessions),
        ]
    ) == 0
    follow_out = capsys.readouterr().out
    assert "A-log-web-0911-missing" in follow_out
    assert "第 1 轮" in follow_out
    assert len(list(sessions.glob("*.json"))) == 1

    assert cli.main(
        [
            "followup",
            "--trace",
            str(agent_trace),
            "--question",
            "还需要哪些人工核查？",
            "--sessions-dir",
            str(sessions),
        ]
    ) == 0
    second_out = capsys.readouterr().out
    assert "人工核查建议" in second_out
    assert "第 2 轮" in second_out


def test_compare_no_fault_and_compare_record_save(tmp_path, capsys):
    assert cli.main(["compare", "--pack", "H", "--runs-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "正常对照通过" in out
    assert "未通过正常对照" in out
    ledger_path = tmp_path / "compare-H.json"
    assert ledger_path.exists()
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger["methods"]["agent"]["evaluation"]["normal_control_passed"] is True
    assert ledger["methods"]["fixed"]["evaluation"]["normal_control_passed"] is False


class _InterruptingModel:
    name = "rule-mock-v1"

    def __init__(self):
        self.calls = 0
        self.inner = RuleBasedMockModel()

    def respond(self, context):
        self.calls += 1
        if self.calls == 2:
            raise KeyboardInterrupt
        return self.inner.respond(context)


def test_resume_command_completes_interrupted_run(pack_a, tmp_path, capsys):
    checkpoint = tmp_path / "checkpoint.json"
    runs_dir = tmp_path / "runs"
    with pytest.raises(KeyboardInterrupt):
        run_agent(
            pack_a,
            _InterruptingModel(),
            clock=lambda: 0.0,
            checkpoint_path=checkpoint,
        )
    assert json.loads(checkpoint.read_text(encoding="utf-8"))["checkpoint_status"] == "running"

    assert cli.main(
        [
            "resume",
            "--checkpoint",
            str(checkpoint),
            "--runs-dir",
            str(runs_dir),
        ]
    ) == 0
    out = capsys.readouterr().out
    assert "结论：可以确认根因" in out
    assert "根因命中" in out
    assert "工具调用: 5" in out
    assert json.loads(checkpoint.read_text(encoding="utf-8"))["checkpoint_status"] == "done"
    saved = next(runs_dir.glob("task-A-*.json"))
    assert cli.main(["replay", "--trace", str(saved)]) == 0
    assert "回放验证: 通过" in capsys.readouterr().out

    assert cli.main(
        [
            "resume",
            "--checkpoint",
            str(checkpoint),
            "--runs-dir",
            str(runs_dir),
        ]
    ) == 2
    assert "错误:" in capsys.readouterr().err


def test_demo_recordings_match_cli_output(capsys):
    for scenario, filename in (
        ("A", "success_A.txt"),
        ("B", "give_up_B.txt"),
    ):
        assert cli.main(["run", "--pack", scenario, "--no-save"]) == 0
        actual = capsys.readouterr().out.replace("\r\n", "\n").strip()
        expected = (
            (PROJECT_ROOT / "demo" / filename)
            .read_text(encoding="utf-8")
            .replace("\r\n", "\n")
            .strip()
        )
        assert actual == expected
