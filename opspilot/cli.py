"""OpsPilot 命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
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
from .llm import DeepSeekChatModel, DeepSeekConfig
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
from .suite import (
    format_suite_summary,
    normalize_methods,
    run_evaluation_suite,
)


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
    usage = run_data.get("usage") or {}
    if int(usage.get("api_calls", 0) or 0) > 0:
        print(
            "API 用量: "
            f"调用={usage.get('api_calls')} | "
            f"prompt_tokens={usage.get('api_prompt_tokens')} | "
            f"completion_tokens={usage.get('api_completion_tokens')} | "
            f"total_tokens={usage.get('api_total_tokens')}"
        )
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


def _add_provider_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        choices=("offline", "deepseek"),
        default="offline",
        help="模型提供方：offline 离线模拟（默认）或 deepseek 真实 API",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="DeepSeek 模型名（默认读取 DEEPSEEK_MODEL 或 deepseek-flash）",
    )
    parser.add_argument(
        "--api-timeout",
        type=float,
        default=60.0,
        help="DeepSeek 单次 HTTP 请求超时秒数（默认 60）",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=2048,
        help="DeepSeek 单次响应 max_tokens（默认 2048）",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="DeepSeek API 基地址（默认读取 DEEPSEEK_BASE_URL 或官方地址）",
    )


def _build_provider_model(args: argparse.Namespace):
    if getattr(args, "provider", "offline") != "deepseek":
        return None
    base_url = (
        getattr(args, "base_url", None)
        or os.environ.get("DEEPSEEK_BASE_URL")
        or "https://api.deepseek.com"
    )
    model_name = (
        getattr(args, "model", None)
        or os.environ.get("DEEPSEEK_MODEL")
        or "deepseek-flash"
    )
    config = DeepSeekConfig(
        model=model_name,
        base_url=base_url,
        timeout_s=args.api_timeout,
        max_tokens=args.max_tokens,
    )
    return DeepSeekChatModel(config)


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
            sub.add_argument("--max-steps", type=int, default=8)
            sub.add_argument(
                "--total-timeout",
                type=float,
                default=None,
                help="总耗时预算秒数（离线默认 10；DeepSeek 默认 180）",
            )
            sub.add_argument("--call-timeout", type=float, default=2.0)
            sub.add_argument("--max-retries", type=int, default=1)
            sub.add_argument(
                "--checkpoint",
                default=None,
                help="可选：把任务状态写入检查点文件，便于中断后恢复",
            )
        if name == "direct":
            sub.add_argument("--material-max-chars", type=int, default=12000)
        if name in {"run", "direct"}:
            _add_provider_args(sub)

    compare_parser = subparsers.add_parser(
        "compare", help="对比固定流程、直接材料和自主工具三种方法"
    )
    _add_common(compare_parser)
    compare_parser.add_argument("--pack", required=True, help="场景 ID")
    compare_parser.add_argument("--material-max-chars", type=int, default=12000)
    _add_provider_args(compare_parser)
    compare_parser.add_argument(
        "--no-save", action="store_true", help="不写方法对比记录"
    )

    eval_parser = subparsers.add_parser(
        "eval", help="批量评测场景并输出分组指标与失败归因"
    )
    _add_common(eval_parser)
    eval_parser.add_argument(
        "--packs",
        default="",
        help="逗号分隔的场景 ID（例如 A,B,H）；默认全部场景",
    )
    eval_parser.add_argument(
        "--methods",
        default="fixed,direct,agent",
        help="逗号分隔的方法: fixed,direct,agent（默认全部）",
    )
    eval_parser.add_argument(
        "--split",
        choices=("all", "dev", "holdout"),
        default="all",
        help="按数据划分筛选场景: all、dev 或 holdout（默认 all）",
    )
    eval_parser.add_argument("--material-max-chars", type=int, default=12000)
    _add_provider_args(eval_parser)
    eval_parser.add_argument(
        "--no-save", action="store_true", help="不写批量评测记录"
    )

    resume_parser = subparsers.add_parser(
        "resume", help="从检查点恢复被中断的任务"
    )
    _add_common(resume_parser)
    resume_parser.add_argument("--checkpoint", required=True, help="检查点 JSON 文件")
    resume_parser.add_argument("--no-save", action="store_true")
    _add_provider_args(resume_parser)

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
            model = _build_provider_model(args) or RuleBasedMockModel()
            result = resume_agent(
                args.checkpoint,
                model,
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

        if args.command == "eval":
            all_packs = load_packs_from_dir(args.packs_dir)
            if args.packs.strip():
                requested: list[str] = []
                for item in args.packs.split(","):
                    name = item.strip()
                    if name and name not in requested:
                        requested.append(name)
                if not requested:
                    raise ValueError("--packs 至少需要一个场景 ID")
                by_id = {pack.scenario_id: pack for pack in all_packs}
                missing_ids = [name for name in requested if name not in by_id]
                if missing_ids:
                    raise ValueError(f"未找到场景: {', '.join(missing_ids)}")
                packs = [by_id[name] for name in requested]
            else:
                packs = all_packs

            all_answers = {
                pack.scenario_id: load_answer(pack.scenario_id, args.answers_dir)
                for pack in packs
            }
            if args.split != "all":
                packs = [
                    pack
                    for pack in packs
                    if all_answers[pack.scenario_id].get("split") == args.split
                ]
                if not packs:
                    raise ValueError(
                        f"--split {args.split} 没有匹配的场景"
                    )
            answers = {
                pack.scenario_id: all_answers[pack.scenario_id] for pack in packs
            }
            methods = normalize_methods(args.methods.split(","))
            provider_is_deepseek = args.provider == "deepseek"
            provider_model = _build_provider_model(args)
            ledger = run_evaluation_suite(
                packs,
                answers,
                methods=methods,
                agent_config=LoopConfig(
                    total_timeout_s=180.0 if provider_is_deepseek else 10.0
                ),
                direct_config=DirectConfig(
                    material_max_chars=args.material_max_chars
                ),
                agent_model=provider_model,
                direct_model=provider_model,
            )
            print(format_suite_summary(ledger))
            if not args.no_save:
                runs_dir = Path(args.runs_dir)
                runs_dir.mkdir(parents=True, exist_ok=True)
                path = (
                    runs_dir
                    / (
                        f"eval-{args.provider}"
                        + (f"-{args.split}" if args.split != "all" else "")
                        + f"-{'-'.join(methods)}.json"
                    )
                )
                record = {"provider": args.provider, **ledger}
                path.write_text(
                    json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                print(f"评测记录: {path}")
            return 0

        pack = find_pack(args.pack, args.packs_dir)
        answer = load_answer(args.pack, args.answers_dir)

        if args.command == "compare":
            provider_is_deepseek = args.provider == "deepseek"
            ledger = compare_methods(
                pack,
                answer,
                agent_config=LoopConfig(
                    total_timeout_s=180.0 if provider_is_deepseek else 10.0
                ),
                direct_config=DirectConfig(
                    material_max_chars=args.material_max_chars
                ),
                agent_model=_build_provider_model(args),
                direct_model=_build_provider_model(args),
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
                model=_build_provider_model(args),
            )
        else:
            provider_is_deepseek = args.provider == "deepseek"
            total_timeout = (
                args.total_timeout
                if args.total_timeout is not None
                else (180.0 if provider_is_deepseek else 10.0)
            )
            config = LoopConfig(
                max_steps=args.max_steps,
                total_timeout_s=total_timeout,
                call_timeout_s=args.call_timeout,
                max_retries=args.max_retries,
            )
            result = run_agent(
                pack,
                _build_provider_model(args) or RuleBasedMockModel(),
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
