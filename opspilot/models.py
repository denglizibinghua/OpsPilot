"""核心数据结构和给模型看的工具说明。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "get_service_status",
        "description": (
            "只读查询指定服务在时间范围内的状态快照"
            "（例如 healthy、degraded、restarting、down）。"
        ),
        "parameters": {
            "type": "object",
            "required": ["service", "start", "end"],
            "properties": {
                "service": {"type": "string", "description": "故障包中声明的服务名"},
                "start": {"type": "string", "description": "ISO 8601 时间，带时区"},
                "end": {"type": "string", "description": "ISO 8601 时间，带时区"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_application_logs",
        "description": "只读查询指定服务在时间范围内的应用/网关日志片段。",
        "parameters": {
            "type": "object",
            "required": ["service", "start", "end"],
            "properties": {
                "service": {"type": "string", "description": "故障包中声明的服务名"},
                "start": {"type": "string", "description": "ISO 8601 时间，带时区"},
                "end": {"type": "string", "description": "ISO 8601 时间，带时区"},
                "level": {
                    "type": "string",
                    "enum": ["info", "warn", "error"],
                    "description": "可选，只看某个日志级别",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": "可选，最多返回条数，默认 20",
                },
                "source": {
                    "type": "string",
                    "description": "可选，按日志来源精确筛选（例如 gateway-log、web-app-log）",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_resource_metrics",
        "description": "只读查询指定服务在时间范围内的资源指标快照。",
        "parameters": {
            "type": "object",
            "required": ["service", "start", "end"],
            "properties": {
                "service": {"type": "string", "description": "故障包中声明的服务名"},
                "start": {"type": "string", "description": "ISO 8601 时间，带时区"},
                "end": {"type": "string", "description": "ISO 8601 时间，带时区"},
                "metric": {
                    "type": "string",
                    "enum": [
                        "cpu_usage_ratio",
                        "memory_usage_mb",
                        "restart_count",
                        "error_rate",
                        "disk_usage_ratio",
                        "disk_free_mb",
                        "connection_pool_wait_ratio",
                        "db_pool_waiting",
                        "cache_miss_ratio",
                        "redis_error_rate",
                        "request_latency_ms",
                        "db_lock_wait_seconds",
                        "thread_pool_active_ratio",
                    ],
                    "description": "可选，只看某个指标",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_deployment_history",
        "description": "只读查询指定服务在时间范围内的发布/变更记录。",
        "parameters": {
            "type": "object",
            "required": ["service", "start", "end"],
            "properties": {
                "service": {"type": "string", "description": "故障包中声明的服务名"},
                "start": {"type": "string", "description": "ISO 8601 时间，带时区"},
                "end": {"type": "string", "description": "ISO 8601 时间，带时区"},
            },
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES: frozenset[str] = frozenset(spec["name"] for spec in TOOL_SPECS)

RECORD_KINDS: tuple[str, ...] = ("status", "log", "metric", "deployment")

TOOL_TO_RECORD_KIND: dict[str, str] = {
    "get_service_status": "status",
    "query_application_logs": "log",
    "get_resource_metrics": "metric",
    "get_deployment_history": "deployment",
}


@dataclass(frozen=True)
class EvidenceRecord:
    """故障包中的一条只读证据。fields 里存放类型相关字段。"""

    id: str
    kind: str
    timestamp: str
    ts: datetime
    source: str
    fields: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "timestamp": self.timestamp,
            "source": self.source,
        }
        out.update(self.fields)
        return out


@dataclass(frozen=True)
class FaultPack:
    """一个隔离的虚构故障包。工具只能读取当前实例里的记录。"""

    scenario_id: str
    pack_version: str
    title: str
    symptom: str
    question: str
    allowed_start: datetime
    allowed_end: datetime
    allowed_time_range: dict[str, str]
    services: tuple[str, ...]
    records: tuple[EvidenceRecord, ...]
    source_path: str | None = None
