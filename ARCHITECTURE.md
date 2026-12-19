# OpsPilot 架构

OpsPilot 是一个离线可回放、只读的故障诊断助手。核心问题是：给定某次发布前后的模拟证据，助手能否解释服务为何不可用或变慢，并指出证据不足的地方；正常对照场景下能否不误报故障。O0–O3 已实现（见 [PROGRESS.md](PROGRESS.md)），使用 30 个本地虚构场景（16 个 `dev`、14 个 `holdout`），默认离线确定性模型，另提供可选的 DeepSeek 真实模型适配器。只使用虚构数据，不接入真实生产环境。

## 实际执行过程

1. 用户通过命令行选择场景 ID（A–Z、AA–AD）、运行模式和模型提供方（默认 `offline`，可选 `deepseek`）：`baseline` 固定流程、`direct` 直接材料、`run` 手写工具循环、`compare` 单场景三方法对比、`eval` 批量评测。只有显式指定 `provider=deepseek` 才会访问网络。
2. `packs.py` 按自然顺序加载 `data/packs/*.json`，严格校验顶层字段、时间窗、服务列表、证据类型和全包唯一 ID。标准答案位于 `data/answers/`，只由评测器读取，包含 `expected_verdict`、`fault_type`、`split` 和判定所需的必需证据/关键词/缺失主题，不进入模型上下文或工具可见数据。
3. `loop.py` 的 `run_agent` 建立任务状态：最大步数、总耗时、已收集证据编号、已请求过的工具调用签名、每步观察和模型调用事件。模型每轮只看到问题、症状、允许时间窗、服务列表、工具说明和已完成步骤的观察；返回一条 JSON：`call_tool` 或 `final`。上下文超过 `context_max_chars` 时压缩历史证据正文，但完整保留每条观察的 `evidence_ids`。
4. `tools.py` 的 `ToolExecutor` 校验工具名和参数：只允许 4 个只读工具；服务必须在当前故障包声明的列表中；时间必须带时区且落在 `allowed_time_range` 内；日志可按 `level`、`source`、`limit` 筛选；未知工具、未知字段、缺失字段、越界时间、非法参数一律拒绝。工具只读当前 `FaultPack.records`，日志文本不会被解释为指令。
5. 控制器记录每步工具名、参数、状态、摘要、证据 ID、完整证据、耗时和新增证据；检查重复请求、无新增证据、总耗时和最大步数。可选检查点文件在每个工具步骤后原子写入，`KeyboardInterrupt` 等中断后可用 `resume_agent` 从检查点继续。
6. 模型返回 `final` 时，`report.py` 校验报告结构与引用归属：每个证据 ID 必须来自本次任务已收集的证据。校验失败则拒绝该报告，最终输出控制器生成的保守“无法确认”报告。
7. `diagnosis.py` 是离线 Agent 与直接材料共用的证据模式诊断器，支持 13 类根因模式和正常对照/证据不足判定。故障模式只读取 `error`/`warn` 日志，`info` 日志不能作为故障断言依据；支持产物入口不匹配、磁盘写满、连接池耗尽、线程池耗尽、Redis 故障、数据库连接/认证/锁等待、OOM、上游超时、TLS 证书过期、DNS 失败、配置错误等。
8. `evaluator.py` 单独读取标准答案并生成评测记录；`suite.py` 运行 30 个场景，统计总体/按期望结论/按故障类型/按数据划分的指标，并给失败样本归因。`compare.py` 保留单场景三方法对比。`replay.py` 用记录中的模型响应和故障包重新执行并核对。
9. `session.py` 基于运行记录建立按任务隔离的会话，支持多轮追问；追问只能引用当前任务证据范围。
10. 可选 DeepSeek 提供方由 `llm.py` 实现：把模型上下文序列化为系统提示 + 用户 JSON，调用 `/chat/completions`（JSON 输出、关闭思考模式、temperature=0），返回模型原始 JSON 文本，并把 API 响应中的 `usage`、实际模型名、`finish_reason` 作为元数据交给循环记录。密钥只从 `DEEPSEEK_API_KEY` 读取，不进入请求之外的对象、回放或错误信息；错误信息会对密钥脱敏。

## 模块与文件

| 路径 | 职责 |
|---|---|
| `opspilot/models.py` | 证据、故障包数据结构，以及 4 个工具的参数说明 `TOOL_SPECS` |
| `opspilot/timeutil.py` | ISO 8601 时区时间解析与 UTC 规范化 |
| `opspilot/packs.py` | 故障包加载、严格校验与自然顺序排序（A–Z、AA–AD） |
| `opspilot/tools.py` | 只读工具参数校验、过滤执行、有限重试、单次超时检测、摘要生成 |
| `opspilot/loop.py` | 手写调用循环、上下文压缩、停止条件、回退报告、检查点、用量统计 |
| `opspilot/diagnosis.py` | 共享证据模式诊断器；区分 error/warn 日志与 info 干扰日志 |
| `opspilot/mock_model.py` | 离线确定性模型 `RuleBasedMockModel`、脚本模型 `ScriptedMockModel` |
| `opspilot/report.py` | 模型动作解析、报告校验、中文文本渲染、回退报告生成 |
| `opspilot/baseline.py` | 固定 6 步顺序查询与固定规则分类的对照组 |
| `opspilot/direct.py` | 直接材料方法：材料优先级筛选、字符预算、日志截断、一次性报告 |
| `opspilot/llm.py` | 可选 DeepSeek 适配器：请求构造、JSON 输出、有限重试、用量元数据、错误脱敏与系统提示 |
| `opspilot/compare.py` | 单场景三种方法对比与对比表 |
| `opspilot/suite.py` | 批量评测、分组指标、失败归因、`eval` 表格输出 |
| `opspilot/session.py` | 多轮追问、会话持久化、任务证据隔离 |
| `opspilot/evaluator.py` | 读取独立标准答案，校验 fault_type/split，生成评测记录 |
| `opspilot/replay.py` | 回放 Agent、固定流程、直接材料记录并比较关键结果 |
| `opspilot/cli.py` | `list` / `baseline` / `direct` / `run` / `compare` / `eval` / `followup` / `resume` / `replay` |
| `data/packs/` | 30 个虚构故障包（22 个含故障、5 个证据不足、3 个正常对照） |
| `data/answers/` | 与故障包分离的标准答案、`fault_type`、`split` |
| `demo/` | A 成功定位与 B 正确放弃的演示输出及复现命令 |
| `runs/` | 本地回放、对比、批量评测、会话与检查点默认目录（已忽略） |

## 数据与工具约定

- 故障包 `schema_version=1` 包含：`scenario_id`、`pack_version`、`title`、`symptom`、`question`、`allowed_time_range`、`services`、`records`。
- 每条证据包含 `id`、`kind`（`status` / `log` / `metric` / `deployment`）、带时区的 `timestamp`、`source`、`service` 和类型字段。记录时间必须在故障包时间窗内，证据 ID 全包唯一；不同场景之间不复用证据 ID。
- 只读工具：
  - `get_service_status(service, start, end)`
  - `query_application_logs(service, start, end, level?, limit?=20, source?)`
  - `get_resource_metrics(service, start, end, metric?)`
  - `get_deployment_history(service, start, end)`
- 可用指标名：`cpu_usage_ratio`、`memory_usage_mb`、`restart_count`、`error_rate`、`disk_usage_ratio`、`disk_free_mb`、`connection_pool_wait_ratio`、`db_pool_waiting`、`cache_miss_ratio`、`redis_error_rate`、`request_latency_ms`、`db_lock_wait_seconds`、`thread_pool_active_ratio`。
- 工具返回：`status`（`ok` / `empty` / `rejected` / `error` / `timeout`）、`summary`、`evidence`、`meta`（匹配数、返回数、是否截断）、`attempts`、`elapsed_ms`。空结果返回 `empty`，不是错误。
- 场景按数据划分：`dev` 16 个（A–P），`holdout` 14 个（Q–Z、AA–AD）。留出集只用于最终验证，不据此调规则或提示词。`eval --split dev|holdout|all` 可筛选。
- 场景分布：22 个 `confirmed`、5 个 `inconclusive`（B、J、Y、Z、AC）、3 个 `no_fault`（H、AA、AB）。`inconclusive` 覆盖完全缺后端证据、只有部分指标、只有信息级干扰日志、只有笼统错误日志等形态；`no_fault` 含完整健康证据与稀疏健康证据。
- 故障类型覆盖：产物入口不匹配、日志磁盘写满、数据库连接拒绝、数据库认证失败、数据库锁等待、连接池耗尽、线程池耗尽、Redis 不可用/认证失败、上游超时、DNS 解析失败、TLS 证书过期、配置错误、发布后 OOM，以及证据不足/部分证据/正常对照。

## 控制器、停止条件与安全边界

- 默认配置 `LoopConfig`：`max_steps=8`（真实模型需要更完整的跨服务证据收集；离线模拟模型仍只用 4/5/6 步）、`total_timeout_s=10.0`（CLI 的 DeepSeek 模式默认 180 秒）、`call_timeout_s=2.0`、`max_retries=1`（暂时性工具错误最多尝试 2 次）、`context_max_chars=16000`、`recent_full_steps=2`。
- 上下文压缩：一次组装的上下文超过 `context_max_chars` 时，较旧观察的证据改为最小摘要，最近 `recent_full_steps` 个观察保留截断后的记录；若仍超限则进一步压缩并截断单步证据条数。所有观察的 `evidence_ids` 始终完整保留，压缩后的实际发送字符数记录在 `model_events`。
- 停止原因：`final_answer`（模型报告通过校验，可能是 `confirmed`、`inconclusive` 或 `no_fault`）、`max_steps`、`total_timeout`、`no_new_evidence`（相同工具+参数重复请求，或只返回已收集过的证据）、`invalid_model_output`、`invalid_report`、`model_error`。非 `final_answer` 停止时生成 `controller_fallback` 保守报告。
- 报告字段：`verdict`、`summary`、`phenomenon{description, evidence_ids}`、`causes[{statement, confidence, supporting_evidence, opposing_evidence}]`、`missing_information`、`manual_checks`。`confirmed` 至少需要一条有支持证据且中/高置信度的原因；`inconclusive` 不允许高置信度原因且必须列出缺失信息；`no_fault` 不允许原因断言；所有引用 ID 必须来自本次任务收集到的证据。
- 模型上下文不包含标准答案或未来观察。模型不能调用任意终端命令、写文件、重启或发布；工具白名单只有 4 个只读函数。日志内容只作为不可信证据数据。
- 单次调用超时通过可注入时钟测量执行耗时；本地工具是纯内存读取，没有外部 I/O。超过单次超时的结果会被丢弃且不自动重试；只有 `ToolTransientError` 才会有限重试。
- 模型调用事件 `model_events` 额外记录 DeepSeek 的 `api_usage`、`response_model`、`finish_reason`；`usage` 增加 `api_prompt_tokens`、`api_completion_tokens`、`api_total_tokens`、`api_calls`、`token_source`（`api` 或 `estimated`）。429/5xx/网络错误最多重试一次；401/400 等不重试；错误文本会移除密钥。

## 方法、适配器与提示规则

- `RuleBasedMockModel`（`rule-mock-v1`）离线确定性决策：先查 gateway 状态；异常时查 gateway 错误日志；再查 web 状态。若 web 状态健康，则查完整指标和发布记录；否则查 web 错误日志。入口缺失时查发布记录；否则查指标，再按诊断器结果决定是否补查发布记录。离线自主工具在所有含故障场景用 5 步，证据不足用 6 步，正常对照用 4 步。
- `baseline.py` 固定按 6 步顺序查询 gateway 状态/错误日志、web 状态/错误日志、web 指标、web 发布记录，再用固定规则分类。它只对 A/B 通过（2/30），用于衡量自主工具是否更有效。
- `direct.py` 不调用工具：按优先级（异常状态 → 错误/告警日志 → 发布记录 → 指标 → 健康状态 → 信息日志）在 `material_max_chars=12000`、`max_records=40` 的预算内挑选证据，把日志截断到 `max_log_chars=400`，一次性交给模型。预算过小时可能缺少关键证据。
- `llm.py` 的系统提示分别用于 Agent 和直接材料模式，规定 JSON 动作/报告 Schema、只读边界、无证据时保守放弃、正常对照的 `no_fault` 判定和引用要求。真实模型在健康状态下应查询完整指标与发布记录；`no_fault` 的 phenomenon 应引用状态、关键健康指标（含 error_rate/request_latency_ms）和发布证据。提示规则同时写入 JSON mode 报告约束，不暴露任何标准答案。
- DeepSeek 配置支持 `DEEPSEEK_API_KEY`（必需）、`DEEPSEEK_MODEL`（默认 `deepseek-flash`）、`DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）；CLI 也接受 `--model`、`--base-url`、`--api-timeout`、`--max-tokens`。测试只使用本地模拟 HTTP 服务器。
- `ScriptedMockModel` 用于测试非法模型输出、重复请求、预算耗尽、参数拒绝、工具失败、报告引用错误、检查点中断等边界路径。

## 多轮追问与中断恢复

- `session.py` 从运行记录生成会话，默认保存到 `runs/sessions/<task_id>.json`。`ask_followup` 基于本会话报告与证据回答缺失信息、人工核查建议、引用证据、原因/结论等问题；追问只能引用本会话证据范围，按 `task_id` 隔离。
- 检查点：`run_agent(..., checkpoint_path=...)` 开始时与每个工具步骤后写入 `checkpoint_status="running"` 的 JSON（含步骤、模型响应、模型事件和已消耗毫秒数），完成时写入 `checkpoint_status="done"` 的完整运行结果。`resume_agent` 只接受 `running` 且场景/版本匹配的检查点，恢复步骤、模型响应、已请求签名与已消耗时间预算；已完成检查点再次恢复会报错。

## 评测、指标与回放

- 标准答案含 `scenario_id`、`expected_verdict`、`fault_type`、`split`；`confirmed` 需要必需证据 ID 与根因关键词组，`inconclusive` 需要缺失主题组，`no_fault` 需要必需健康证据与健康关键词组。
- 单样本评测记录：场景与包版本、模型名、`fault_type`、`split`、期望/实际结论、`root_cause_hit`、`correct_abandonment`、`normal_control_passed`、引用有效性、必需证据是否引用、关键词/缺失主题匹配、停止原因、工具序列、工具调用数、耗时和 `usage`。
- 批量评测 `suite.py` 输出：
  - 综合通过率、根因命中率（仅 `confirmed`）、正确放弃率（仅 `inconclusive`）、正常对照通过率（仅 `no_fault`）。
  - 错误断言率：期望不是 `confirmed` 却被断言为 `confirmed` 的比例。
  - 引用有效率、证据支持率（引用有效且没有漏掉必需证据）、工具成功率（`ok`/`empty` 占工具调用、无调用时为 `-`）、平均工具调用、平均耗时。
  - 估算 tokens（4 字符/token）和真实 API tokens（`api_total_tokens`）。
  - 分组维度：总体、期望结论、故障类型、数据划分。
- 失败归因五类：
  - `tool_selection`：因重复请求、步数/总超时等控制器停止原因提前结束。
  - `evidence_acquisition`：最终未收集到必需证据 ID。
  - `context_loss`：已收集必需证据但报告未引用，且调用期间发生过上下文压缩。
  - `judgment`：证据/引用可用但结论错误，例如应放弃却错误断言、正常对照过度保守或误报、根因判断错误。
  - `report_generation`：非法模型输出/报告校验失败/引用无效，或 `inconclusive` 未覆盖要求主题、已收集必需证据但报告未引用。
- 回放记录保存 `task_id`、场景、包版本、模型名、配置、停止原因、报告、报告来源、每步完整观察、模型原始响应、模型事件（含 API usage 元数据，不含密钥）、证据 ID、耗时与用量。`replay` 支持 Agent、固定流程和直接材料轨迹；真实模型轨迹回放使用保存的响应，不再访问网络。

## 技术路线与边界

- 运行时只依赖 Python 标准库（测试依赖 `pytest`），可选 DeepSeek 通过标准库 `urllib` 调用。未引入 FastAPI、MCP、LangGraph、数据库、Redis、Docker、向量检索或其他模型厂商，因为当前 30 个本地只读场景没有服务复用、复杂分支或跨案例检索需求；后续确有需求时再单项引入。
- O0–O3 已完成。真实 DeepSeek 在 30 场景的完整评测、错误归因与限制见 [PROGRESS.md](PROGRESS.md)；模型输出可能随服务端变化而波动，自动评测用于发现差异，不靠放宽答案掩盖错误。
- 已建立本地 Git 版本管理并推送到 GitHub 公开仓库；GitHub Actions 运行 `python -m pytest`。
- 公开材料仅含虚构数据；不写入个人、公司或真实用户数据，不提交凭据，不执行日志里的指令，不自动修复、重启或发布。
