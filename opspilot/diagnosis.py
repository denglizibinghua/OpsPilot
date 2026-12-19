"""基于证据模式的确定性诊断器。

离线模拟 Agent 与“直接看材料”方法共用同一套证据判定逻辑，
便于公平比较两种方法；它只依赖传入的证据记录，不访问文件或网络。
"""

from __future__ import annotations

from typing import Any, Iterable

HEALTHY_STATES = {"healthy", "running", "ready", "ok"}
ENTRYPOINT_FAILURE_MARKERS = (
    "cannot find module",
    "module_not_found",
    "entrypoint",
    "no such file or directory",
)
HEALTHY_DEPLOY_RESULTS = {"success", "deployed", "completed", "ok"}


def _ids(records: Iterable[dict[str, Any]]) -> list[str]:
    return list(
        dict.fromkeys(
            record["id"]
            for record in records
            if isinstance(record, dict) and isinstance(record.get("id"), str)
        )
    )


def _dedup_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        record_id = record.get("id")
        if not isinstance(record_id, str) or record_id in seen:
            continue
        seen.add(record_id)
        result.append(record)
    return result


def _short(text: Any, limit: int = 150) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _pick_services(services: list[str] | None, records: list[dict[str, Any]]) -> tuple[str, str]:
    names = [name for name in (services or []) if isinstance(name, str) and name]
    if not names:
        names = list(
            dict.fromkeys(
                record.get("service")
                for record in records
                if isinstance(record.get("service"), str)
            )
        )
    if not names:
        names = ["gateway", "web"]
    gateway = "gateway" if "gateway" in names else names[0]
    candidates = [name for name in names if name != gateway]
    backend = "web" if "web" in candidates else (candidates[0] if candidates else gateway)
    return gateway, backend


def _artifact_layout_mismatch(record: dict[str, Any]) -> bool:
    layout = record.get("artifact_layout")
    command = record.get("start_command") or record.get("entrypoint")
    if not isinstance(layout, str) or not isinstance(command, str):
        return False
    return bool(layout.strip()) and layout not in command


def _metric_is_healthy(record: dict[str, Any]) -> bool:
    name = record.get("name")
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if name == "cpu_usage_ratio":
        return value <= 0.85
    if name == "memory_usage_mb":
        return value <= 2048
    if name == "restart_count":
        return value == 0
    if name == "error_rate":
        return value <= 0.05
    if name == "disk_usage_ratio":
        return value <= 0.85
    if name == "disk_free_mb":
        return value >= 256
    if name == "connection_pool_wait_ratio":
        return value <= 0.2
    if name == "db_pool_waiting":
        return value == 0
    if name == "cache_miss_ratio":
        return value <= 0.2
    if name == "redis_error_rate":
        return value <= 0.05
    if name == "request_latency_ms":
        return value <= 1000
    if name == "db_lock_wait_seconds":
        return value <= 2
    if name == "thread_pool_active_ratio":
        return value <= 0.85
    return True


def _format_metric(record: dict[str, Any]) -> str:
    name = record.get("name")
    value = record.get("value")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if name == "request_latency_ms":
            return f"{name}={value}ms"
        if name == "db_lock_wait_seconds":
            return f"{name}={value}s"
        if name in {
            "cpu_usage_ratio",
            "error_rate",
            "disk_usage_ratio",
            "connection_pool_wait_ratio",
            "cache_miss_ratio",
            "redis_error_rate",
            "thread_pool_active_ratio",
        }:
            return f"{name}={round(value * 100)}%"
        return f"{name}={value}"
    return str(name)


def _confirmed_report(
    *,
    gateway: str,
    backend: str,
    statement: str,
    summary: str,
    phenomenon_description: str,
    supporting_ids: list[str],
    phenomenon_ids: list[str],
    manual_checks: list[str],
) -> dict[str, Any]:
    supporting = list(dict.fromkeys(supporting_ids))
    phenomenon = list(dict.fromkeys(phenomenon_ids)) or supporting
    return {
        "verdict": "confirmed",
        "summary": summary,
        "phenomenon": {
            "description": phenomenon_description,
            "evidence_ids": phenomenon,
        },
        "causes": [
            {
                "statement": statement,
                "confidence": "high",
                "supporting_evidence": supporting,
                "opposing_evidence": [],
            }
        ],
        "missing_information": [],
        "manual_checks": manual_checks,
    }


def _inconclusive_report(
    records: list[dict[str, Any]],
    services: list[str],
    gateway: str,
    backend: str,
) -> dict[str, Any]:
    gateway_status = [
        record
        for record in records
        if record.get("kind") == "status" and record.get("service") == gateway
    ]
    gateway_abnormal = [
        record
        for record in gateway_status
        if record.get("state") not in HEALTHY_STATES
    ]
    gateway_logs = [
        record
        for record in records
        if record.get("kind") == "log"
        and record.get("service") == gateway
        and record.get("level") in {"error", "warn"}
    ]
    gateway_anomaly_ids = _ids(gateway_abnormal + gateway_logs)

    focus_services = [name for name in services if name != gateway]
    if not focus_services:
        focus_services = [backend]
    focus_status = [
        record
        for record in records
        if record.get("kind") == "status" and record.get("service") in focus_services
    ]
    focus_abnormal = [
        record
        for record in focus_status
        if record.get("state") not in HEALTHY_STATES
    ]
    focus_logs = [
        record
        for record in records
        if record.get("kind") == "log" and record.get("service") in focus_services
    ]
    focus_error_logs = [
        record
        for record in focus_logs
        if record.get("level") in {"error", "warn"}
    ]
    focus_metrics = [
        record
        for record in records
        if record.get("kind") == "metric" and record.get("service") in focus_services
    ]
    focus_deploys = [
        record
        for record in records
        if record.get("kind") == "deployment"
        and record.get("service") in focus_services
    ]
    has_focus_evidence = bool(
        focus_status or focus_logs or focus_metrics or focus_deploys
    )
    phenomenon_ids = list(
        dict.fromkeys(gateway_anomaly_ids + _ids(focus_abnormal))
    )
    if not phenomenon_ids:
        phenomenon_ids = _ids(records)

    if gateway_anomaly_ids:
        description = (
            f"{gateway} 在故障时段对首页 / 与 /home 返回异常，失败请求集中在上游 {backend}。"
        )
        if has_focus_evidence:
            description += f" 已收集到部分 {backend} 证据，但不足以确认根因。"
        else:
            description += (
                f" 目前没有任何 {backend} 侧证据，暂时无法确认根因，"
                "也不能套用其他场景的结论。"
            )
        summary = (
            f"暂时无法确认首页异常的根因：当前只观察到网关异常"
            f"（失败集中在上游 {backend}），缺少定位根因所需的 {backend} 侧证据。"
            if not has_focus_evidence
            else "暂时无法确认首页异常的根因：现有证据不足以排除其他可能。"
        )
    else:
        description = "已收集到部分证据，但不足以确认根因。"
        summary = "暂时无法确认根因：现有证据不足以支持确定结论。"

    missing: list[str] = []
    covered_services = {
        record.get("service")
        for record in records
        if record.get("kind") == "status"
    }
    for service in services:
        if service not in covered_services:
            missing.append(
                f"{service} 服务在故障时段的状态快照（是否重启、退出或不可用）"
            )
    if not focus_logs:
        missing.append(f"{backend} 应用启动日志与错误日志")
    elif not focus_error_logs:
        missing.append(
            f"{backend} 故障时段的错误/告警日志"
            "（当前只有信息级日志，无法解释异常）"
        )
    if not focus_metrics:
        missing.append(f"{backend} 资源指标（重启次数、CPU、内存）")
    if not focus_deploys:
        missing.append(
            f"{backend} 最近的发布/变更记录（部署版本、制品与配置变化）"
        )
    if not missing:
        missing.append(
            "能够进一步区分根因的关键证据（更完整的错误日志、资源指标或变更记录）"
        )

    return {
        "verdict": "inconclusive",
        "summary": summary,
        "phenomenon": {
            "description": description,
            "evidence_ids": phenomenon_ids,
        },
        "causes": [],
        "missing_information": missing,
        "manual_checks": [
            f"在不改动服务的前提下，查看 {backend} 实例状态与最近退出记录。",
            f"收集 {backend} 在故障时段的启动日志与错误日志。",
            f"查看 {backend} 资源指标（重启次数、CPU、内存）及最近发布/变更记录。",
            "补齐证据后重新运行诊断。",
        ],
    }


def diagnose_evidence(
    records_in: Iterable[dict[str, Any]],
    services: list[str] | None = None,
) -> dict[str, Any]:
    """根据给定证据生成完整诊断报告（只引用传入证据的 ID）。"""
    records = _dedup_records(records_in)
    listed_services = [
        name for name in (services or []) if isinstance(name, str) and name
    ]
    if not listed_services:
        listed_services = list(
            dict.fromkeys(
                record.get("service")
                for record in records
                if isinstance(record.get("service"), str)
            )
        )
    gateway, backend = _pick_services(listed_services, records)
    if not listed_services:
        listed_services = [gateway, backend]

    focus_services = [name for name in listed_services if name != gateway]
    if not focus_services:
        focus_services = [backend]

    gateway_status = [
        record
        for record in records
        if record.get("kind") == "status" and record.get("service") == gateway
    ]
    gateway_abnormal = [
        record
        for record in gateway_status
        if record.get("state") not in HEALTHY_STATES
    ]
    gateway_error_logs = [
        record
        for record in records
        if record.get("kind") == "log"
        and record.get("service") == gateway
        and record.get("level") == "error"
    ]
    gateway_anomaly_ids = _ids(gateway_abnormal + gateway_error_logs)

    focus_status = [
        record
        for record in records
        if record.get("kind") == "status" and record.get("service") in focus_services
    ]
    focus_abnormal = [
        record
        for record in focus_status
        if record.get("state") not in HEALTHY_STATES
    ]
    focus_abnormal_ids = _ids(focus_abnormal)
    focus_logs = [
        record
        for record in records
        if record.get("kind") == "log" and record.get("service") in focus_services
    ]
    focus_metrics = [
        record
        for record in records
        if record.get("kind") == "metric"
        and record.get("service") in focus_services
    ]
    focus_deploys = [
        record
        for record in records
        if record.get("kind") == "deployment"
        and record.get("service") in focus_services
    ]

    phenomenon_ids = list(
        dict.fromkeys(gateway_anomaly_ids + focus_abnormal_ids)
    )
    phenomenon_description = (
        f"{gateway} 在故障时段对首页 / 与 /home 返回异常，失败请求集中在上游 {backend}；"
        f"{backend} 没有就绪实例或处于异常状态。"
    )

    def logs_matching(predicate) -> list[dict[str, Any]]:
        return [
            record
            for record in focus_logs
            if record.get("level") in {"error", "warn"} and predicate(record)
        ]

    def log_text(record: dict[str, Any]) -> str:
        return str(record.get("message", "")).lower()

    def high_error_metrics(threshold: float = 0.1) -> list[dict[str, Any]]:
        return [
            record
            for record in focus_metrics
            if record.get("name") == "error_rate"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= threshold
        ]

    # 1. 构建产物入口与启动命令不匹配
    fatal_logs = logs_matching(
        lambda record: any(
            marker in log_text(record) for marker in ENTRYPOINT_FAILURE_MARKERS
        )
    )
    mismatch_deploys = [
        record for record in focus_deploys if _artifact_layout_mismatch(record)
    ]
    if fatal_logs and focus_abnormal and mismatch_deploys:
        target = str(fatal_logs[0].get("service", backend))
        launch = mismatch_deploys[-1]
        artifact = launch.get("artifact", "构建产物")
        layout = launch.get("artifact_layout", "与启动命令不一致的目录")
        command = launch.get("start_command") or launch.get("entrypoint", "原启动命令")
        previous = launch.get("previous_version", "上一个稳定版本")
        supporting = _ids(fatal_logs) + _ids(mismatch_deploys) + focus_abnormal_ids
        statement = (
            f"发布构建产物入口与启动命令不匹配：{artifact} 的入口位于 {layout}，"
            f"而服务仍按 {command} 启动，导致 {target} 启动日志报入口文件缺失"
            f"（MODULE_NOT_FOUND）并反复退出；{gateway} 因此返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向发布构建产物入口与启动命令不匹配：{target} "
                f"启动时报入口模块缺失并反复退出，{gateway} 因没有可用的 {target} 实例而返回 502。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=supporting,
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                (
                    f"核对发布制品 {artifact} 解压后的目录结构，确认入口 {layout} "
                    f"与启动命令 {command} 是否一致。"
                ),
                (
                    "在隔离环境用同一制品复现一次启动，验证是否出现相同的入口缺失错误"
                    "（仅人工验证，助手不执行变更）。"
                ),
                (
                    f"人工评估后按变更流程回退到 {previous}，并观察 {gateway} 的 502 是否恢复。"
                ),
                "修复打包布局或启动命令后，先在预发环境验证再发布。",
            ],
        )

    # 2. 日志磁盘写满
    disk_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in ("no space left", "enospc", "disk full", "磁盘空间不足", "磁盘已满")
        )
    )
    disk_metrics = [
        record
        for record in focus_metrics
        if (
            record.get("name") == "disk_usage_ratio"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= 0.9
        )
        or (
            record.get("name") == "disk_free_mb"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] <= 100
        )
    ]
    if disk_logs and disk_metrics and focus_abnormal:
        target = str(disk_logs[0].get("service", backend))
        usage_metric = next(
            (m for m in disk_metrics if m.get("name") == "disk_usage_ratio"), None
        )
        free_metric = next(
            (m for m in disk_metrics if m.get("name") == "disk_free_mb"), None
        )
        metric_part = ""
        if usage_metric is not None:
            metric_part = f"磁盘使用率达到 {round(usage_metric['value'] * 100)}%"
        elif free_metric is not None:
            metric_part = f"可用磁盘仅剩 {free_metric['value']} MB"
        statement = (
            f"{target} 主机日志磁盘已写满：应用日志显示 {_short(disk_logs[0].get('message'))}，"
            f"{metric_part}，导致 {target} 健康检查失败并退出，{gateway} 因此返回 502/500。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页异常的根因指向 {target} 的日志磁盘写满：日志写入报 ENOSPC，"
                f"磁盘空间耗尽导致实例健康检查失败，{gateway} 因而返回 502/500。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=_ids(disk_logs) + _ids(disk_metrics) + focus_abnormal_ids,
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                f"只读检查 {target} 主机磁盘使用率和 /var/log 目录占用，确认是否日志增长过快。",
                "人工评估轮转或清理日志、扩容磁盘；助手不执行删除或任何变更。",
                "复核日志级别与保留策略，避免日志再次写满磁盘。",
            ],
        )

    # 3. 线程池耗尽
    thread_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in ("thread pool", "worker pool", "线程池")
        )
        and any(
            marker in log_text(record)
            for marker in (
                "exhausted",
                "rejected",
                "queue full",
                "耗尽",
                "拒绝",
            )
        )
    )
    thread_metrics = [
        record
        for record in focus_metrics
        if record.get("name") == "thread_pool_active_ratio"
        and isinstance(record.get("value"), (int, float))
        and not isinstance(record.get("value"), bool)
        and record["value"] >= 0.85
    ]
    error_metrics = high_error_metrics()
    if thread_logs and thread_metrics and focus_abnormal:
        target = str(thread_logs[0].get("service", backend))
        active = thread_metrics[0].get("value")
        error_part = (
            f"，{_format_metric(error_metrics[0])}" if error_metrics else ""
        )
        statement = (
            f"{target} 的 Web 工作线程池耗尽：应用日志显示 "
            f"{_short(thread_logs[0].get('message'))}，"
            f"thread_pool_active_ratio 达到 {active}{error_part}，"
            f"新请求被拒绝，{gateway} 因此返回 502/503。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页异常的根因指向 {target} 的线程池耗尽："
                "工作线程占满且队列无法继续接收请求。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(thread_logs)
                + _ids(thread_metrics)
                + _ids(error_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                f"只读检查 {target} 的线程池大小、活动线程数和队列长度。",
                "排查是否有慢依赖调用占住工作线程，或是否存在同步阻塞操作。",
                "人工评估超时与线程池配置；助手不修改配置或重启服务。",
            ],
        )

    # 4. 连接池等待/耗尽
    pool_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in (
                "connection pool",
                "hikaripool",
                "connection is not available",
                "连接池",
            )
        )
        and any(
            marker in log_text(record)
            for marker in (
                "exhausted",
                "waiting",
                "waiters",
                "wait timeout",
                "timed out",
                "not available",
                "耗尽",
                "等待",
            )
        )
    )
    pool_metrics = [
        record
        for record in focus_metrics
        if (
            record.get("name") == "connection_pool_wait_ratio"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= 0.5
        )
        or (
            record.get("name") == "db_pool_waiting"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= 10
        )
    ]
    if pool_logs and pool_metrics and focus_abnormal:
        target = str(pool_logs[0].get("service", backend))
        wait_metric = next(
            (
                m
                for m in pool_metrics
                if m.get("name") == "connection_pool_wait_ratio"
            ),
            None,
        )
        waiter_metric = next(
            (m for m in pool_metrics if m.get("name") == "db_pool_waiting"),
            None,
        )
        metric_parts = []
        if wait_metric is not None:
            metric_parts.append(f"连接池等待比例达到 {round(wait_metric['value'] * 100)}%")
        if waiter_metric is not None:
            metric_parts.append(f"等待连接数 {waiter_metric['value']}")
        statement = (
            f"{target} 的数据库连接池耗尽并持续等待：应用日志显示 "
            f"{_short(pool_logs[0].get('message'))}，{'、'.join(metric_parts)}，"
            f"请求因等待超时而失败，{gateway} 因此返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向 {target} 的数据库连接池耗尽/等待超时："
                "连接池没有空闲连接，请求排队超时。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=_ids(pool_logs) + _ids(pool_metrics) + focus_abnormal_ids,
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读查看数据库当前连接数、慢查询和连接池配置（最大连接数、等待超时）。",
                "确认是否存在长事务或连接泄漏导致连接池耗尽。",
                "按人工变更流程调整连接池或排查慢查询；助手不修改任何配置。",
            ],
        )

    # 5. Redis / 缓存暂时不可用
    redis_logs = logs_matching(
        lambda record: any(
            marker in log_text(record) for marker in ("redis", "缓存", "cache")
        )
        and any(
            marker in log_text(record)
            for marker in (
                "connection refused",
                "refused",
                "connection timeout",
                "timeout",
                "timed out",
                "unavailable",
                "readonly",
                "不可用",
                "被拒绝",
                "noauth",
                "authentication required",
                "noperm",
                "认证失败",
            )
        )
    )
    redis_metrics = [
        record
        for record in focus_metrics
        if (
            record.get("name") == "cache_miss_ratio"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= 0.5
        )
        or (
            record.get("name") == "redis_error_rate"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= 0.1
        )
        or (
            record.get("name") == "error_rate"
            and isinstance(record.get("value"), (int, float))
            and not isinstance(record.get("value"), bool)
            and record["value"] >= 0.1
        )
    ]
    if redis_logs and redis_metrics and focus_abnormal:
        target = str(redis_logs[0].get("service", backend))
        metric_text = "、".join(_format_metric(item) for item in redis_metrics[:3])
        redis_message = " ".join(
            log_text(item) for item in redis_logs
        )
        auth_failure = any(
            marker in redis_message
            for marker in (
                "noauth",
                "authentication required",
                "noperm",
                "认证失败",
            )
        )
        if auth_failure:
            statement = (
                f"{target} 访问 Redis 缓存认证失败：应用日志显示 "
                f"{_short(redis_logs[0].get('message'))}，{metric_text}，"
                f"导致 {target} 请求失败、{gateway} 返回 502。"
            )
            summary = (
                f"首页 502 的根因指向 {target} 的 Redis 缓存认证失败："
                "连接建立或命令执行被 NOAUTH/权限错误拒绝，缓存未命中率与错误率升高。"
            )
        else:
            statement = (
                f"{target} 依赖的 Redis 缓存暂时不可用：应用日志显示 "
                f"{_short(redis_logs[0].get('message'))}，{metric_text}，"
                f"导致 {target} 请求失败、{gateway} 返回 502。"
            )
            summary = (
                f"首页 502 的根因指向 {target} 依赖的 Redis 缓存暂时不可用："
                "连接 redis-cache 被拒绝或超时，缓存未命中率与错误率升高。"
            )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=summary,
            phenomenon_description=phenomenon_description,
            supporting_ids=_ids(redis_logs) + _ids(redis_metrics) + focus_abnormal_ids,
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读核对 redis-cache 实例状态、主从角色、连接数与网络连通性。",
                "确认是否发生故障切换或只读副本切换导致连接被拒绝。",
                "在缓存恢复或按预案降级后，再观察错误率与首页 502 是否恢复。",
            ],
        )

    # 6. 数据库认证失败
    db_auth_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in ("database", "mysql", "postgres", "mariadb", "数据库")
        )
        and any(
            marker in log_text(record)
            for marker in (
                "access denied",
                "authentication failed",
                "password authentication failed",
                "认证失败",
            )
        )
    )
    error_metrics = high_error_metrics()
    if db_auth_logs and error_metrics and focus_abnormal:
        target = str(db_auth_logs[0].get("service", backend))
        statement = (
            f"{target} 连接数据库认证失败：应用日志显示 "
            f"{_short(db_auth_logs[0].get('message'))}，"
            f"{_format_metric(error_metrics[0])}，请求持续失败，"
            f"{gateway} 因上游 {target} 错误返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向数据库认证失败：{target} 日志显示 "
                "Access denied/authentication failed，数据库拒绝了应用凭据。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(db_auth_logs)
                + _ids(error_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读核对数据库账号、权限和最近凭据轮换记录，确认是否密码过期或权限被收回。",
                "检查密钥管理系统中连接凭据的版本与加载状态（仅人工核对）。",
                "凭据修正后观察应用错误率和 gateway 502 是否恢复；助手不修改密钥。",
            ],
        )

    # 7. 数据库锁等待/死锁
    lock_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in (
                "lock wait",
                "deadlock",
                "row lock",
                "锁等待",
                "死锁",
            )
        )
    )
    lock_metrics = [
        record
        for record in focus_metrics
        if record.get("name") == "db_lock_wait_seconds"
        and isinstance(record.get("value"), (int, float))
        and not isinstance(record.get("value"), bool)
        and record["value"] >= 5
    ]
    error_metrics = high_error_metrics()
    if lock_logs and lock_metrics and focus_abnormal:
        target = str(lock_logs[0].get("service", backend))
        error_part = (
            f"，{_format_metric(error_metrics[0])}" if error_metrics else ""
        )
        statement = (
            f"{target} 的数据库事务锁等待超时/死锁：应用日志显示 "
            f"{_short(lock_logs[0].get('message'))}，"
            f"db_lock_wait_seconds 达到 {lock_metrics[0].get('value')}"
            f"{error_part}，请求长时间阻塞并失败，{gateway} 返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向数据库锁等待/死锁：{target} 事务长时间持锁，"
                "后续请求等待锁超时并失败。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(lock_logs)
                + _ids(lock_metrics)
                + _ids(error_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读查看数据库当前锁等待、长事务和死锁日志，定位持锁语句。",
                "核对最近的批量更新或迁移任务是否在高峰时段运行。",
                "人工评估终止异常事务或调整批处理窗口；助手不执行数据库变更。",
            ],
        )

    # 8. 数据库连接被拒绝/失败
    db_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in ("database", "mysql", "postgres", "mariadb", "数据库")
        )
        and any(
            marker in log_text(record)
            for marker in (
                "connection refused",
                "connection failed",
                "could not connect",
                "too many connections",
                "连接被拒绝",
                "拒绝连接",
            )
        )
    )
    if db_logs and focus_abnormal:
        target = str(db_logs[0].get("service", backend))
        err_metrics = [
            record
            for record in focus_metrics
            if record.get("name") == "error_rate"
        ]
        metric_ids = _ids(err_metrics)
        metric_text = (
            f"，{_format_metric(err_metrics[0])}" if err_metrics else ""
        )
        statement = (
            f"{target} 无法连接数据库：应用日志显示 {_short(db_logs[0].get('message'))}"
            f"{metric_text}，请求持续失败，{gateway} 因上游 {target} 错误返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向数据库连接异常：{target} 日志显示连接数据库"
                "被拒绝/失败，请求错误率升高。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=_ids(db_logs) + metric_ids + focus_abnormal_ids,
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读核对数据库实例状态、监听端口、连接数上限与是否正在重启。",
                "检查网络策略、凭据或连接串是否发生变更（仅人工核查）。",
                "数据库恢复后观察应用错误率与 gateway 502 是否恢复。",
            ],
        )

    # 9. 发布后内存增长/耗尽（OOM）
    oom_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in (
                "out of memory",
                "outofmemory",
                "oomkilled",
                "oom-kill",
                "oom killed",
                "killed process",
                "exit code 137",
                "heap limit",
                "内存耗尽",
                "内存溢出",
            )
        )
    )
    oom_memory_metrics = [
        record
        for record in focus_metrics
        if record.get("name") == "memory_usage_mb"
        and isinstance(record.get("value"), (int, float))
        and not isinstance(record.get("value"), bool)
        and record["value"] >= 1500
    ]
    if oom_logs and oom_memory_metrics and focus_abnormal:
        target = str(oom_logs[0].get("service", backend))
        peak = max(oom_memory_metrics, key=lambda item: float(item["value"]))
        restart_metrics = [
            record
            for record in focus_metrics
            if record.get("name") == "restart_count"
        ]
        restart_part = ""
        if restart_metrics:
            restart_part = f"，重启次数达到 {restart_metrics[-1].get('value')}"
        statement = (
            f"{target} 发布后内存持续增长并触发 OOM：应用日志显示 "
            f"{_short(oom_logs[0].get('message'))}，memory_usage_mb 达到 "
            f"{peak.get('value')}{restart_part}，容器因内存超限被杀死并反复重启，"
            f"{gateway} 因此返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向 {target} 的内存耗尽（OOM）：发布后堆内存持续增长，"
                "日志出现 heap out of memory/OOMKilled，实例被杀死并反复重启。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(oom_logs)
                + _ids(oom_memory_metrics)
                + _ids(restart_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                f"只读检查 {target} 发布后新增的内存缓存或导出逻辑，核对内存增长曲线与堆限制。",
                "确认是否存在缓存未设上限、对象未释放或导出任务一次性加载过多数据。",
                "人工评估回退或限制缓存/批量大小，在隔离环境验证后再恢复流量；助手不执行变更。",
            ],
        )

    # 10. TLS 证书过期/校验失败
    tls_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in (
                "certificate has expired",
                "certificate expired",
                "x509: certificate",
                "tls handshake",
                "证书已过期",
                "证书过期",
            )
        )
    )
    error_metrics = high_error_metrics()
    if tls_logs and error_metrics and focus_abnormal:
        target = str(tls_logs[0].get("service", backend))
        statement = (
            f"{target} 调用依赖时 TLS 证书过期或校验失败：应用日志显示 "
            f"{_short(tls_logs[0].get('message'))}，"
            f"{_format_metric(error_metrics[0])}，请求在握手阶段失败，"
            f"{gateway} 对首页返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向 TLS 证书过期/校验失败：{target} "
                "对依赖的 HTTPS 握手报 certificate has expired 或 x509 错误。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(tls_logs)
                + _ids(error_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读核对目标域名的证书有效期、证书链和 SNI 配置。",
                "确认最近是否轮换过证书或信任库但未同步更新。",
                "由人工按变更流程更新证书后，再在隔离环境验证 TLS 握手。",
            ],
        )

    # 11. DNS 域名解析失败
    dns_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in (
                "no such host",
                "nxdomain",
                "servfail",
                "dns resolution",
                "lookup failed",
                "getaddrinfo",
                "dns 解析失败",
                "域名解析失败",
            )
        )
    )
    error_metrics = high_error_metrics()
    if dns_logs and error_metrics and focus_abnormal:
        target = str(dns_logs[0].get("service", backend))
        statement = (
            f"{target} 依赖域名解析失败：应用日志显示 "
            f"{_short(dns_logs[0].get('message'))}，"
            f"{_format_metric(error_metrics[0])}，依赖请求无法建立连接，"
            f"{gateway} 因此返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向 DNS 域名解析失败：{target} 日志显示 "
                "no such host/NXDOMAIN/SERVFAIL 或解析超时。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(dns_logs)
                + _ids(error_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读检查应用使用的 DNS 解析器和搜索域配置，核对目标服务域名。",
                "确认最近是否变更过服务发现记录或 DNS 记录。",
                "人工修复 DNS 记录或解析配置后，再观察错误率是否恢复；助手不修改配置。",
            ],
        )

    # 12. 配置错误
    config_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in (
                "invalid configuration",
                "config validation",
                "configuration error",
                "unknown config",
                "failed to parse config",
                "配置无效",
                "配置校验失败",
            )
        )
    )
    error_metrics = high_error_metrics()
    if config_logs and error_metrics and focus_abnormal:
        target = str(config_logs[0].get("service", backend))
        statement = (
            f"{target} 的运行配置无效：应用日志显示 "
            f"{_short(config_logs[0].get('message'))}，"
            f"{_format_metric(error_metrics[0])}，请求处理持续失败，"
            f"{gateway} 因此返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向配置错误：{target} 日志显示配置校验失败"
                "（invalid configuration / unknown config）。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=(
                _ids(config_logs)
                + _ids(error_metrics)
                + focus_abnormal_ids
            ),
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读核对最近变更的配置项、环境变量和配置中心版本。",
                "在隔离环境复现配置解析，确认字段名、类型或取值范围是否正确。",
                "由人工按变更流程回退或修正配置并验证；助手不修改任何配置。",
            ],
        )

    # 13. 上游调用超时
    timeout_logs = logs_matching(
        lambda record: any(
            marker in log_text(record)
            for marker in ("upstream", "payments", "上游")
        )
        and any(
            marker in log_text(record)
            for marker in ("timeout", "timed out", "deadline exceeded", "超时")
        )
    )
    if timeout_logs and focus_abnormal:
        target = str(timeout_logs[0].get("service", backend))
        err_metrics = [
            record
            for record in focus_metrics
            if record.get("name") == "error_rate"
        ]
        metric_ids = _ids(err_metrics)
        metric_text = (
            f"，{_format_metric(err_metrics[0])}" if err_metrics else ""
        )
        statement = (
            f"{target} 调用上游服务超时：应用日志显示 "
            f"{_short(timeout_logs[0].get('message'))}{metric_text}，"
            f"{target} 响应变慢并引发 {gateway} 对首页返回 502。"
        )
        return _confirmed_report(
            gateway=gateway,
            backend=target,
            statement=statement,
            summary=(
                f"首页 502 的根因指向上游服务超时：{target} 日志显示调用上游 "
                "payments 超时，请求错误率升高。"
            ),
            phenomenon_description=phenomenon_description,
            supporting_ids=_ids(timeout_logs) + metric_ids + focus_abnormal_ids,
            phenomenon_ids=phenomenon_ids,
            manual_checks=[
                "只读查看上游 payments-api 的延迟、错误率与健康状态。",
                "核对应用调用上游的超时与重试配置是否合理。",
                "上游恢复或扩容后，先在隔离环境验证再恢复流量。",
            ],
        )

    # 14. 正常对照：所有已声明服务都有健康状态，且没有错误日志/异常指标/异常发布
    status_records = [
        record for record in records if record.get("kind") == "status"
    ]
    covered_healthy = {
        record.get("service")
        for record in status_records
        if record.get("state") in HEALTHY_STATES
    }
    all_status_healthy = bool(status_records) and all(
        record.get("state") in HEALTHY_STATES for record in status_records
    )
    services_covered = set(listed_services) <= covered_healthy
    no_bad_logs = not any(
        record.get("kind") == "log" and record.get("level") in {"error", "warn"}
        for record in records
    )
    metrics_healthy = all(
        _metric_is_healthy(record)
        for record in records
        if record.get("kind") == "metric"
    )
    deploys_healthy = all(
        record.get("result") in HEALTHY_DEPLOY_RESULTS
        and not _artifact_layout_mismatch(record)
        for record in records
        if record.get("kind") == "deployment"
    )
    if (
        all_status_healthy
        and services_covered
        and no_bad_logs
        and metrics_healthy
        and deploys_healthy
    ):
        all_ids = _ids(records)
        return {
            "verdict": "no_fault",
            "summary": (
                f"未发现故障证据：故障时段 {gateway} 与 {backend} 的状态均健康，"
                "资源指标（含请求延迟）正常，且未发现错误日志或异常发布记录。"
            ),
            "phenomenon": {
                "description": (
                    f"{gateway} 与 {backend} 的状态快照均为健康，"
                    "已检查的资源指标（含请求延迟）和发布记录未显示异常。"
                ),
                "evidence_ids": all_ids,
            },
            "causes": [],
            "missing_information": [],
            "manual_checks": [
                "现有只读证据未发现故障；如用户仍有反馈，可收集具体请求样本、时间点和追踪 ID 后再诊断。"
            ],
        }

    return _inconclusive_report(records, listed_services, gateway, backend)
