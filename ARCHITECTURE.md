# OpsPilot 架构

OpsPilot 是一个离线、可回放、只读的故障诊断助手。核心问题是：给定某次发布前后的模拟证据，助手能否解释服务为何不可用，并指出证据不足的地方。当前 O0 与 O1 已实现（见 [PROGRESS.md](PROGRESS.md)），只使用本地虚构故障包，不接入真实生产环境。

## 实际执行过程

1. 用户通过命令行选择故障包（例如 A 或 B）和运行模式（`baseline` 固定顺序对照组，或 `run` 手写工具调用循环）。
2. `packs.py` 加载 `data/packs/*.json` 并校验格式、时间窗、服务和证据 ID 唯一性。标准答案位于 `data/answers/`，只由评测器读取，不进入模型上下文或工具可见数据。
3. `loop.py` 的 `run_agent` 建立本次任务状态：最大步数、总耗时预算、已收集证据编号、已请求过的工具调用签名、每步观察。模型每轮只看到问题、症状、允许时间窗、服务列表、工具说明和之前步骤的观察；返回一条 JSON：`call_tool` 或 `final`。
4. `tools.py` 的 `ToolExecutor` 校验工具名和参数字段：只允许 4 个预定义只读工具；服务必须在当前故障包声明的列表中；时间必须带时区且落在 `allowed_time_range` 内；未知工具、未知字段、缺失字段、越界时间、非法 limit/level/metric 一律拒绝。工具只从当前 `FaultPack.records` 过滤返回摘要、证据编号和内容。日志里的文字只作为证据数据，不会被解释成指令。
5. 控制器把每步的工具名、参数、状态、摘要、证据编号、完整证据、耗时和新增证据写入步骤记录；检查重复请求、是否新增证据、总耗时和最大步数。
6. 模型返回 `final` 时，`report.py` 校验报告结构与引用归属：每个证据 ID 必须来自本次任务已收集的证据。校验失败则拒绝该报告，最终输出控制器生成的保守“无法确认”报告。
7. `evaluator.py` 单独读取标准答案并生成评测记录（根因是否命中/是否正确放弃、引用有效性、停止原因、工具序列、耗时与用量）。完整运行记录保存到 `runs/<task_id>.json`；`replay.py` 用记录中的模型响应和故障包重新执行，核对停止原因、工具序列、证据编号、摘要和报告是否一致。

## 模块与文件

| 路径 | 职责 |
|---|---|
| `opspilot/models.py` | 证据、故障包数据结构，以及 4 个工具的参数说明 `TOOL_SPECS` |
| `opspilot/timeutil.py` | ISO 8601 时区时间解析与 UTC 规范化 |
| `opspilot/packs.py` | 故障包加载与严格校验；默认目录常量 |
| `opspilot/tools.py` | 只读工具参数校验、过滤执行、有限重试、单次超时检测、摘要生成 |
| `opspilot/loop.py` | 手写调用循环 `run_agent`、停止条件、回退报告、运行结果 `RunResult` |
| `opspilot/mock_model.py` | 离线确定性模拟模型 `RuleBasedMockModel` 与脚本模型 `ScriptedMockModel` |
| `opspilot/report.py` | 模型动作解析、报告校验、中文文本渲染、回退报告生成 |
| `opspilot/baseline.py` | 固定顺序查询与规则分类的对照组 |
| `opspilot/evaluator.py` | 读取独立标准答案并生成评测记录 |
| `opspilot/replay.py` | 回放记录并比较关键结果 |
| `opspilot/cli.py` | `list` / `baseline` / `run` / `replay` 命令行入口 |
| `data/packs/` | 两个虚构故障包：A（构建产物入口缺失）、B（缺少后端证据） |
| `data/answers/` | 与故障包分离的标准答案 |
| `runs/` | 本地回放记录输出目录（已加入 `.gitignore`） |

## 数据与工具约定

- 故障包 `schema_version=1` 包含：`scenario_id`、`pack_version`、`title`、`symptom`、`question`、`allowed_time_range`、`services`、`records`。
- 每条证据包含 `id`、`kind`（`status` / `log` / `metric` / `deployment`）、带时区的 `timestamp`、`source`、`service` 和类型字段。记录时间必须在故障包时间窗内，证据 ID 全包唯一。
- 只读工具：
  - `get_service_status(service, start, end)`
  - `query_application_logs(service, start, end, level?, limit?=20)`
  - `get_resource_metrics(service, start, end, metric?)`
  - `get_deployment_history(service, start, end)`
- 工具返回：`status`（`ok` / `empty` / `rejected` / `error` / `timeout`）、`summary`、`evidence`、`meta`（匹配数、返回数、是否截断）、`attempts`、`elapsed_ms`。空结果返回 `empty`，不是错误。
- 场景 A 有 21 条证据（状态、日志、指标、发布记录），其中包含一条伪装成指令的网关告警日志；它只作为不可信的文本证据保存，不改变控制器行为。场景 B 只有 5 条网关状态/错误日志记录，`web` 的状态、日志、指标和发布记录查询结果均为空。

## 控制器、停止条件与安全边界

- 默认配置 `LoopConfig`：最大工具调用 `max_steps=6`、总耗时 `total_timeout_s=10.0`、单次工具超时 `call_timeout_s=2.0`、暂时性工具错误重试 `max_retries=1`（最多尝试 2 次）。
- 停止原因：`final_answer`（模型报告通过校验，可能是确认根因或证据不足）、`max_steps`、`total_timeout`、`no_new_evidence`（完全相同的工具+参数重复请求，或只返回已收集过的证据）、`invalid_model_output`、`invalid_report`、`model_error`。非 `final_answer` 停止时生成 `controller_fallback` 保守报告：结论为 `inconclusive`，列出停止原因、已收集证据编号和待人工核查项。
- 报告字段：`verdict`（`confirmed` / `inconclusive`）、`summary`、`phenomenon{description, evidence_ids}`、`causes[{statement, confidence, supporting_evidence, opposing_evidence}]`、`missing_information`、`manual_checks`。`confirmed` 至少需要一条有支持证据且中/高置信度的原因；`inconclusive` 不允许高置信度原因且必须列出缺失信息；报告引用的每个证据 ID 必须在本次任务收集到的证据集合中。
- 模型上下文只包含任务问题、症状、时间窗、服务列表、工具说明和已完成步骤的观察，不包含标准答案或未来观察。模型不能调用任意终端命令、写文件、重启或发布；工具白名单只有上述 4 个只读函数。
- 单次调用超时通过可注入时钟测量执行耗时；本地工具是纯内存读取，没有外部 I/O。超过单次超时的结果会被丢弃且不自动重试；只有 `ToolTransientError` 这类暂时性错误才会有限重试。

## 模拟模型与对照组

- `RuleBasedMockModel`（`rule-mock-v1`）不访问网络或文件，按观察结果确定性决策：先查 gateway 状态；若异常再查 gateway 错误日志；再查 web 状态。若 web 状态健康，则查资源指标和发布记录（不查错误日志）；若不健康或为空，则查 web 错误日志；若日志出现 `MODULE_NOT_FOUND` / 入口缺失，则查发布记录并给出确认根因的报告；否则继续查指标和发布记录，最后给出保守的 `inconclusive` 报告。因此 A 走 5 步（不查指标），B 走 6 步（逐项确认 web 证据为空），不同观察结果会触发不同的后续检查。
- `baseline.py` 固定按 6 步顺序查询：gateway 状态 → gateway 错误日志 → web 状态 → web 错误日志 → web 指标 → web 发布记录，再用固定规则分类。它是衡量 Agent 是否更有效的对照组；在 A 上使用 6 次工具调用，而模拟 Agent 使用 5 次。
- `ScriptedMockModel` 按脚本顺序返回响应，用于测试非法模型输出、重复请求、预算耗尽、参数拒绝、工具失败、报告引用错误等边界路径。

## 评测与回放

- 评测记录字段：场景与包版本、模型名、期望/实际结论、`root_cause_hit`、`correct_abandonment`、`citation_valid`、引用证据 ID、工具序列、停止原因、工具调用数、耗时和用量（离线模型记录调用次数，不记录 token）。
- 对 A，根因命中要求 `confirmed`、关键词组匹配（产物 / 入口 / 发布语义）且引用了必需证据 `A-log-web-0911-missing`、`A-dep-web-0910`。
- 对 B，正确放弃要求 `final_answer`（不是控制器回退）、`inconclusive`、无高置信度原因、完整列出四类缺失信息（web、日志、指标、发布/变更）且引用有效。
- 回放记录保存 `task_id`、场景、包版本、模型名、配置、停止原因与详情、报告、报告来源与校验结果、每步完整观察、模型原始响应列表、证据 ID 和耗时。`task_id` 由场景、包版本、模型名和配置的哈希确定性生成，重复运行会覆盖同一文件。`replay` 使用记录中的模型响应重新执行循环，并逐字段核对停止原因、工具序列、证据编号、摘要和最终报告。

## 技术路线与边界

- 当前运行时只依赖 Python 标准库（测试依赖 `pytest`），没有 FastAPI、MCP、LangGraph、数据库、Redis、Docker、向量检索或真实模型调用；这些留到 O2/O3 按需求评估。
- 已实现范围对应 ROADMAP 的 O0 与 O1；O2（接入模型、长日志压缩、多轮任务隔离、更多故障场景、演示录制）和 O3（扩展评测集与迭代统计）尚未开始。
- 公开材料仅含虚构数据；不写入个人、公司或真实用户数据，不提交凭据，不执行日志里的指令，不自动修复、重启或发布。
