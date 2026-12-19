"""加载并校验本地虚构故障包。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import RECORD_KINDS, EvidenceRecord, FaultPack
from .timeutil import format_iso8601, parse_iso8601

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACKS_DIR = PROJECT_ROOT / "data" / "packs"
DEFAULT_ANSWERS_DIR = PROJECT_ROOT / "data" / "answers"
DEFAULT_RUNS_DIR = PROJECT_ROOT / "runs"

SCHEMA_VERSION = 1

TOP_LEVEL_KEYS = {
    "schema_version",
    "scenario_id",
    "pack_version",
    "title",
    "symptom",
    "question",
    "allowed_time_range",
    "services",
    "records",
}

COMMON_RECORD_KEYS = {"id", "kind", "timestamp", "source"}

KIND_REQUIRED_FIELDS: dict[str, set[str]] = {
    "status": {"service", "state", "detail"},
    "log": {"service", "level", "message"},
    "metric": {"service", "name", "value", "unit"},
    "deployment": {
        "service",
        "version",
        "artifact",
        "artifact_format",
        "entrypoint",
        "result",
    },
}

KIND_OPTIONAL_FIELDS: dict[str, set[str]] = {
    "status": set(),
    "log": set(),
    "metric": set(),
    "deployment": {
        "previous_version",
        "change_type",
        "artifact_layout",
        "start_command",
        "notes",
    },
}

ALLOWED_LOG_LEVELS = {"info", "warn", "error"}


class PackValidationError(ValueError):
    """故障包不符合约定格式。"""


def _require_nonempty_str(value: Any, where: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where} 必须是非空字符串")
        return False
    return True


def _parse_pack(data: Any, source_path: str | None) -> FaultPack:
    errors: list[str] = []
    if not isinstance(data, dict):
        raise PackValidationError("故障包顶层必须是 JSON 对象")

    extra = set(data) - TOP_LEVEL_KEYS
    missing = TOP_LEVEL_KEYS - set(data)
    if extra:
        errors.append(f"顶层存在未知字段: {sorted(extra)}")
    if missing:
        errors.append(f"顶层缺少字段: {sorted(missing)}")
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version 必须为 {SCHEMA_VERSION}")

    for key in ("scenario_id", "pack_version", "title", "symptom", "question"):
        _require_nonempty_str(data.get(key), f"字段 {key}", errors)

    allowed_window = data.get("allowed_time_range")
    allowed_start = allowed_end = None
    if not isinstance(allowed_window, dict):
        errors.append("allowed_time_range 必须是包含 start 和 end 的对象")
    else:
        if set(allowed_window) != {"start", "end"}:
            errors.append("allowed_time_range 只能包含 start 和 end")
        try:
            allowed_start = parse_iso8601(allowed_window.get("start"))
            allowed_end = parse_iso8601(allowed_window.get("end"))
            if allowed_start >= allowed_end:
                errors.append("allowed_time_range.start 必须早于 end")
        except (ValueError, TypeError) as exc:
            errors.append(f"allowed_time_range 时间无效: {exc}")

    services_value = data.get("services")
    services: list[str] = []
    if not isinstance(services_value, list) or not services_value:
        errors.append("services 必须是非空字符串列表")
    else:
        for index, item in enumerate(services_value):
            if not isinstance(item, str) or not item.strip():
                errors.append(f"services[{index}] 必须是非空字符串")
            elif item in services:
                errors.append(f"services 存在重复项: {item}")
            else:
                services.append(item)

    records_value = data.get("records")
    records: list[EvidenceRecord] = []
    seen_ids: set[str] = set()
    if not isinstance(records_value, list):
        errors.append("records 必须是列表")
        records_value = []

    for index, item in enumerate(records_value):
        where = f"records[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        record_errors: list[str] = []
        record_id = item.get("id")
        if _require_nonempty_str(record_id, f"{where}.id", record_errors):
            if record_id in seen_ids:
                record_errors.append(f"{where}.id 重复: {record_id}")
            else:
                seen_ids.add(record_id)
        kind = item.get("kind")
        if kind not in RECORD_KINDS:
            record_errors.append(f"{where}.kind 必须是 {list(RECORD_KINDS)} 之一")
            errors.extend(record_errors)
            continue

        expected = COMMON_RECORD_KEYS | KIND_REQUIRED_FIELDS[kind] | KIND_OPTIONAL_FIELDS[kind]
        extra_fields = set(item) - expected
        missing_fields = (COMMON_RECORD_KEYS | KIND_REQUIRED_FIELDS[kind]) - set(item)
        if extra_fields:
            record_errors.append(f"{where} 存在未知字段: {sorted(extra_fields)}")
        if missing_fields:
            record_errors.append(f"{where} 缺少字段: {sorted(missing_fields)}")

        _require_nonempty_str(item.get("source"), f"{where}.source", record_errors)
        ts = None
        try:
            ts = parse_iso8601(item.get("timestamp"))
        except (ValueError, TypeError) as exc:
            record_errors.append(f"{where}.timestamp 无效: {exc}")
        if ts is not None and allowed_start is not None and allowed_end is not None:
            if not (allowed_start <= ts <= allowed_end):
                record_errors.append(f"{where}.timestamp 超出 allowed_time_range")

        service = item.get("service")
        if service not in services:
            record_errors.append(f"{where}.service 不在 services 列表中: {service!r}")

        if kind == "status":
            _require_nonempty_str(item.get("state"), f"{where}.state", record_errors)
            _require_nonempty_str(item.get("detail"), f"{where}.detail", record_errors)
        elif kind == "log":
            if item.get("level") not in ALLOWED_LOG_LEVELS:
                record_errors.append(
                    f"{where}.level 必须是 {sorted(ALLOWED_LOG_LEVELS)} 之一"
                )
            _require_nonempty_str(item.get("message"), f"{where}.message", record_errors)
        elif kind == "metric":
            _require_nonempty_str(item.get("name"), f"{where}.name", record_errors)
            value = item.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                record_errors.append(f"{where}.value 必须是数字")
            _require_nonempty_str(item.get("unit"), f"{where}.unit", record_errors)
        elif kind == "deployment":
            for field in ("version", "artifact", "artifact_format", "entrypoint", "result"):
                _require_nonempty_str(item.get(field), f"{where}.{field}", record_errors)

        errors.extend(record_errors)
        if record_errors or ts is None:
            continue
        fields = {
            key: value
            for key, value in item.items()
            if key not in COMMON_RECORD_KEYS
        }
        records.append(
            EvidenceRecord(
                id=record_id,
                kind=kind,
                timestamp=format_iso8601(ts),
                ts=ts,
                source=item["source"],
                fields=fields,
            )
        )

    if errors:
        prefix = f"{source_path}: " if source_path else ""
        raise PackValidationError(prefix + "；".join(errors))

    assert allowed_start is not None and allowed_end is not None
    return FaultPack(
        scenario_id=data["scenario_id"],
        pack_version=data["pack_version"],
        title=data["title"],
        symptom=data["symptom"],
        question=data["question"],
        allowed_start=allowed_start,
        allowed_end=allowed_end,
        allowed_time_range={
            "start": format_iso8601(allowed_start),
            "end": format_iso8601(allowed_end),
        },
        services=tuple(services),
        records=tuple(records),
        source_path=source_path,
    )


def load_pack(path: str | Path) -> FaultPack:
    pack_path = Path(path)
    try:
        data = json.loads(pack_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PackValidationError(f"找不到故障包: {pack_path}") from exc
    except json.JSONDecodeError as exc:
        raise PackValidationError(f"{pack_path}: JSON 解析失败: {exc}") from exc
    return _parse_pack(data, str(pack_path))


def parse_pack_data(data: Any, source_path: str | None = None) -> FaultPack:
    """从已解析的 JSON 数据构建故障包（供测试或内存调用使用）。"""
    return _parse_pack(data, source_path)


def load_packs_from_dir(packs_dir: str | Path | None = None) -> list[FaultPack]:
    directory = Path(packs_dir) if packs_dir is not None else DEFAULT_PACKS_DIR
    if not directory.is_dir():
        raise PackValidationError(f"故障包目录不存在: {directory}")
    packs: list[FaultPack] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        pack = load_pack(path)
        if pack.scenario_id in seen:
            raise PackValidationError(f"场景 ID 重复: {pack.scenario_id}")
        seen.add(pack.scenario_id)
        packs.append(pack)
    packs.sort(key=lambda item: (len(item.scenario_id), item.scenario_id))
    return packs


def find_pack(scenario_id: str, packs_dir: str | Path | None = None) -> FaultPack:
    for pack in load_packs_from_dir(packs_dir):
        if pack.scenario_id == scenario_id:
            return pack
    raise PackValidationError(f"未找到场景: {scenario_id}")
