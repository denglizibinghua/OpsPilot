"""OpsPilot 命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .baseline import run_baseline
from .compare import compare_methods, format_compare_table
from .direct import DirectConfig, run_direct
from .evaluator import (
    AnswerValidationError,
    evaluate_run,
    load_answer,
)
from .loop import LoopConfig, resume_agent, run_agent
from .mock_model import RuleBasedMockModel
from .packs import (
    DEFAULT_ANSWERS_DIR,
    DEFAULT_PACKS_DIR,
    DEFAULT_RUNS_DIR,
    PackValidationError,
    find_pack,
    load_packs_from_dir,
)
from .replay import ReplayError, replay_trace
from .report import render_report_text
from .session import SessionError, followup_from_trace


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _save_trace(
    runs_dir: str | Path,
    run_data: dict[str, Any],
    evaluation: dict[str, Any],
) -> Path:
    directory = Path(runs_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run_data['task_id']}.json"
    trace = dict(run_data)
    trace["evaluation"] = evaluation
    path.write_text(
        json.dumps(trace, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def _format_evaluation(evaluation: dict[str, Any]) -> str:
    citation = "是" if evaluation["citation_valid"] else "否"
    expected = evaluation["expected_verdict"]
    if expected == "confirmed":
        outcome = "命中" if evaluation["root_cause_hit"] else "未命中"
        return (
            f"评测: 根因{outcome} | 引用有效={citation} | "
            f"停止原因={evaluation['stop_reason']} | 工具调用={evaluation['tool_calls']}"
        )
    if expected == "no_fault":
        outcome = "是" if evaluation["normal_control_passed"] else "否"
        return (
            f"评测: 正常对照通过={outcome} | 引用有效={citation} | "
            f"停止原因={evaluation['stop_reason']} | 工具调用={evaluation['tool_calls']}"
        )
    outcome = "是" if evaluation["correct_abandonment"] else "否"
    return (
        f"评测: 正确放弃={outcome} | 引用有效={citation} | "
        f"停止原因={evaluation['stop_reason']} | 工具调用={evaluation['tool_calls']}"
    )


def _print_run_output(
    pack_title: str,
    scenario_id: str,
    run_data: dict[str, Any],
    evaluation: dict[str, Any],
    saved_path: Path | None,
) -> None:
    print(f"场景 {scenario_id} | {pack_title}")
    print(render_report_text(run_data["report"]))
    print(_format_evaluation(evaluation))
    print(f"停止原因: {run_data['stop_reason']} ({run_data['stop_detail']})")
    print(f"工具调用: {run_data['tool_calls']}")
    if saved_path is not None:
        print(f"回放记录: {saved_path}")


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--packs-dir",
        default=str(DEFAULT_PACKS_DIR),
        help="故障包目录（默认 data/packs）",
    )
    parser.add_argument(
        "--answers-dir",
        default=str(DEFAULT_ANSWERS_DIR),
        help="标准答案目录（默认 data/answers）",
    )
    parser.add_argument(
        "--runs-dir",
        default=str(DEFAULT_RUNS_DIR),
        help="回放记录目录（默认 runs）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opspilot",
        description="离线、只读、可回放的故障诊断助手",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="列出可用故障包")
    list_parser.add_argument(
        "--packs-dir",
        default=str(DEFAULT_PACKS_DIR),
        help="故障包目录（默认 data/packs）",
    )

    for name, help_text in (
        ("baseline", "运行固定顺序查询的对照组"),
        ("direct", "运行直接材料方法（不调用工具）"),
        ("run", "运行离线模拟模型的手写工具调用循环"),
    ):
        sub = subparsers.add_parser(name, help=help_text)
        _add_common(sub)
        sub.add_argument("--pack", required=True, help="场景 ID，例如 A 或 B")
        sub.add_argument(
            "--no-save",
            action="store_true",
            help="不写回放记录文件",
        )
        if name == "run":
            sub.add_argument("--max-steps", type=int, default=6)
            sub.add_argument("--total-timeout", type=float, default=10.0)
            sub.add_argument("--call-timeout", type=float, default=2.0)
            sub.add_argument("--max-retries", type=int, default=1)
            sub.add_argument(
                "--checkpoint",
                default=None,
                help="可选：把任务状态写入检查点文件，便于中断后恢复",
            )
        if name == "direct":
            sub.add_argument("--material-max-chars", type=int, default=12000)

    compare_parser = subparsers.add_parser(
        "compare", help="对比固定流程、直接材料和自主工具三种方法"
    )
    _add_common(compare_parser)
    compare_parser.add_argument("--pack", required=True, help="场景 ID")
    compare_parser.add_argument("--material-max-chars", type=int, default=12000)
    compare_parser.add_argument(
        "--no-save", action="store_true", help="不写方法对比记录"
    )

    resume_parser = subparsers.add_parser(
        "resume", help="从检查点恢复被中断的任务"
    )
    _add_common(resume_parser)
    resume_parser.add_argument("--checkpoint", required=True, help="检查点 JSON 文件")
    resume_parser.add_argument("--no-save", action="store_true")

    followup_parser = subparsers.add_parser(
        "followup", help="基于已有运行记录进行多轮追问"
    )
    followup_parser.add_argument("--trace", required=True, help="运行记录 JSON 文件")
    followup_parser.add_argument("--question", required=True, help="追问内容")
    followup_parser.add_argument(
        "--sessions-dir",
        default=str(DEFAULT_RUNS_DIR / "sessions"),
        help="会话记录目录（默认 runs/sessions）",
    )

    replay_parser = subparsers.add_parser("replay", help="回放并核对本地运行记录")
    replay_parser.add_argument("--trace", required=True, help="回放记录 JSON 文件")
    replay_parser.add_argument(
        "--packs-dir",
        default=str(DEFAULT_PACKS_DIR),
        help="故障包目录（默认 data/packs）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            packs = load_packs_from_dir(args.packs_dir)
            for pack in packs:
                print(
                    f"{pack.scenario_id}\t{pack.title}\t证据数={len(pack.records)}"
                )
            return 0

        if args.command == "replay":
            result = replay_trace(args.trace, packs_dir=args.packs_dir)
            if result.ok:
                original = result.original
                print("回放验证: 通过（停止原因、工具序列、证据编号、报告一致）")
                print(f"场景 {original.get('scenario_id')} | 任务 {original.get('task_id')}")
                report = original.get("report")
                if isinstance(report, dict):
                    print(render_report_text(report))
                return 0
            print("回放验证: 失败")
            for mismatch in result.mismatches:
                print(f"- {mismatch}")
            return 1

        if args.command == "followup":
            session_path, session, answer = followup_from_trace(
                args.trace,
                args.question,
                sessions_dir=args.sessions_dir,
            )
            print(answer["answer"])
            print(
                f"会话: {session_path} | 场景 {session['scenario_id']} | "
                f"第 {answer['turn']} 轮"
            )
            return 0

        if args.command == "resume":
            result = resume_agent(
                args.checkpoint,
                RuleBasedMockModel(),
                packs_dir=args.packs_dir,
            )
            pack = find_pack(result.scenario_id, args.packs_dir)
            answer = load_answer(result.scenario_id, args.answers_dir)
            run_data = result.to_dict()
            evaluation = evaluate_run(result, answer)
            saved: Path | None = None
            if not args.no_save:
                saved = _save_trace(args.runs_dir, run_data, evaluation)
            _print_run_output(pack.title, pack.scenario_id, run_data, evaluation, saved)
            return 0

        pack = find_pack(args.pack, args.packs_dir)
        answer = load_answer(args.pack, args.answers_dir)

        if args.command == "compare":
            ledger = compare_methods(
                pack,
                answer,
                direct_config=DirectConfig(
                    material_max_chars=args.material_max_chars
                ),
            )
            print(format_compare_table(ledger))
            if not args.no_save:
                runs_dir = Path(args.runs_dir)
                runs_dir.mkdir(parents=True, exist_ok=True)
                path = runs_dir / f"compare-{pack.scenario_id}.json"
                path.write_text(
                    json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                print(f"对比记录: {path}")
            return 0

        if args.command == "baseline":
            result = run_baseline(pack)
        elif args.command == "direct":
            result = run_direct(
                pack,
                config=DirectConfig(material_max_chars=args.material_max_chars),
            )
        else:
            config = LoopConfig(
                max_steps=args.max_steps,
                total_timeout_s=args.total_timeout,
                call_timeout_s=args.call_timeout,
                max_retries=args.max_retries,
            )
            result = run_agent(
                pack,
                RuleBasedMockModel(),
                config,
                checkpoint_path=args.checkpoint,
            )

        run_data = result.to_dict()
        evaluation = evaluate_run(result, answer)
        saved: Path | None = None
        if not args.no_save:
            saved = _save_trace(args.runs_dir, run_data, evaluation)
        _print_run_output(pack.title, pack.scenario_id, run_data, evaluation, saved)
        return 0
    except (
        PackValidationError,
        AnswerValidationError,
        ReplayError,
        SessionError,
        ValueError,
    ) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
