"""多轮追问与会话持久化。

每个任务独立保存自己的报告与证据范围；追问只能引用本任务证据，
避免不同场景之间串用结论或证据编号。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .report import collect_cited_ids


class SessionError(ValueError):
    """会话文件缺失、损坏或场景不匹配。"""


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temp_path.replace(path)


def session_from_trace(trace: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(trace, dict):
        raise SessionError("运行记录必须是 JSON 对象")
    task_id = trace.get("task_id")
    scenario_id = trace.get("scenario_id")
    report = trace.get("report")
    if not isinstance(task_id, str) or not task_id:
        raise SessionError("运行记录缺少 task_id")
    if not isinstance(scenario_id, str) or not scenario_id:
        raise SessionError("运行记录缺少 scenario_id")
    if not isinstance(report, dict):
        raise SessionError("运行记录缺少最终报告")

    evidence_by_id: dict[str, dict[str, Any]] = {}
    for step in trace.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for item in step.get("evidence") or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                evidence_by_id.setdefault(item["id"], copy.deepcopy(item))
    scope_ids = list(
        dict.fromkeys(
            [str(item) for item in trace.get("evidence_ids") or []]
            + list(evidence_by_id.keys())
            + collect_cited_ids(report)
        )
    )
    return {
        "session_version": 1,
        "task_id": task_id,
        "scenario_id": scenario_id,
        "pack_version": trace.get("pack_version"),
        "model_name": trace.get("model_name"),
        "report": copy.deepcopy(report),
        "evidence_ids": scope_ids,
        "evidence": list(evidence_by_id.values()),
        "turns": [],
    }


def load_session(path: str | Path) -> dict[str, Any]:
    session_path = Path(path)
    try:
        session = json.loads(session_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SessionError(f"找不到会话文件: {session_path}") from exc
    except json.JSONDecodeError as exc:
        raise SessionError(f"{session_path}: JSON 解析失败: {exc}") from exc
    if not isinstance(session, dict) or session.get("session_version") != 1:
        raise SessionError("会话文件格式无效")
    return session


def save_session(session: dict[str, Any], path: str | Path) -> Path:
    session_path = Path(path)
    _atomic_write(session_path, session)
    return session_path


def _evidence_brief(item: dict[str, Any]) -> str:
    kind = item.get("kind")
    if kind == "status":
        return f"status {item.get('service')}={item.get('state')}"
    if kind == "log":
        message = str(item.get("message", ""))
        if len(message) > 90:
            message = message[:89] + "…"
        return f"log {item.get('service')} [{item.get('level')}]: {message}"
    if kind == "metric":
        return (
            f"metric {item.get('service')} {item.get('name')}="
            f"{item.get('value')} {item.get('unit', '')}".strip()
        )
    if kind == "deployment":
        return (
            f"deployment {item.get('service')} version={item.get('version')} "
            f"result={item.get('result')}"
        )
    return f"{kind} {item.get('id')}"


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{index}. {item}" for index, item in enumerate(items, start=1))


def ask_followup(session: dict[str, Any], question: str) -> dict[str, Any]:
    """基于本会话报告与证据回答一次追问，并把问答追加到会话记录。"""
    if not isinstance(question, str) or not question.strip():
        raise SessionError("追问内容不能为空")
    question = question.strip()
    report = session.get("report") or {}
    scope_ids = set(str(item) for item in session.get("evidence_ids") or [])
    evidence_by_id = {
        item["id"]: item
        for item in session.get("evidence") or []
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    lowered = question.lower()
    cited: list[str] = []

    if any(
        word in lowered
        for word in ("核查", "人工", "建议", "下一步", "怎么做", "步骤", "处置")
    ):
        checks = [str(item) for item in report.get("manual_checks") or []]
        if checks:
            answer = "本任务报告的人工核查建议（助手不会执行任何变更）：\n" + _numbered(checks)
        else:
            answer = "本任务报告没有人工核查建议。"
    elif any(
        word in lowered
        for word in ("缺失", "缺少", "还缺", "还需要", "补充什么", "哪些信息")
    ):
        missing = [str(item) for item in report.get("missing_information") or []]
        if missing:
            answer = "本任务报告列出的缺失信息：\n" + _numbered(missing)
        else:
            answer = "本任务报告没有列出缺失信息。"
    elif any(word in lowered for word in ("证据", "引用", "依据", "编号", "id")):
        cited = collect_cited_ids(report)
        if cited:
            lines = []
            for item in cited:
                brief = (
                    _evidence_brief(evidence_by_id[item])
                    if item in evidence_by_id
                    else "本次任务报告引用的证据"
                )
                lines.append(f"[{item}] {brief}")
            answer = "本任务报告引用的证据：\n" + "\n".join(lines)
        else:
            answer = "本任务报告没有引用证据。"
    elif any(word in lowered for word in ("原因", "根因", "为什么", "怎么回事", "结论")):
        summary = str(report.get("summary", "")).strip()
        causes = [
            cause
            for cause in report.get("causes") or []
            if isinstance(cause, dict) and isinstance(cause.get("statement"), str)
        ]
        if causes:
            cited = list(
                dict.fromkeys(
                    evidence_id
                    for cause in causes
                    for evidence_id in cause.get("supporting_evidence") or []
                    if isinstance(evidence_id, str)
                )
            )
            causes_text = "\n".join(
                f"- {cause['statement']}"
                + (
                    " 证据：" + " ".join(f"[{eid}]" for eid in cause.get("supporting_evidence") or [])
                    if cause.get("supporting_evidence")
                    else ""
                )
                for cause in causes
            )
            answer = f"{summary}\n可能原因/根因：\n{causes_text}"
        else:
            answer = summary or "本任务报告没有给出确定根因。"
    else:
        summary = str(report.get("summary", "")).strip()
        answer = (
            f"{summary}\n可以继续追问：缺失信息、人工核查建议、引用了哪些证据。"
        )

    unknown = [item for item in cited if item not in scope_ids]
    if unknown:
        raise SessionError(
            "追问回答试图引用不属于本任务的证据: " + ", ".join(unknown)
        )
    turn = {
        "turn": len(session.get("turns") or []) + 1,
        "question": question,
        "answer": answer,
        "cited_evidence_ids": cited,
        "task_id": session.get("task_id"),
        "scenario_id": session.get("scenario_id"),
    }
    session.setdefault("turns", []).append(turn)
    return copy.deepcopy(turn)


def followup_from_trace(
    trace_path: str | Path,
    question: str,
    *,
    sessions_dir: str | Path,
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    """从运行记录创建或继续会话；同一 task_id 复用同一会话文件。"""
    path = Path(trace_path)
    try:
        trace = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SessionError(f"找不到运行记录: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SessionError(f"{path}: JSON 解析失败: {exc}") from exc
    task_id = trace.get("task_id") if isinstance(trace, dict) else None
    scenario_id = trace.get("scenario_id") if isinstance(trace, dict) else None
    if not isinstance(task_id, str) or not task_id:
        raise SessionError("运行记录缺少 task_id")
    session_path = Path(sessions_dir) / f"{task_id}.json"
    if session_path.exists():
        session = load_session(session_path)
        if session.get("task_id") != task_id or session.get("scenario_id") != scenario_id:
            raise SessionError("会话文件与运行记录的任务或场景不一致")
    else:
        session = session_from_trace(trace)
    answer = ask_followup(session, question)
    save_session(session, session_path)
    return session_path, session, answer
