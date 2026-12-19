# OpsPilot

[![tests](https://github.com/denglizibinghua/OpsPilot/actions/workflows/tests.yml/badge.svg)](https://github.com/denglizibinghua/OpsPilot/actions/workflows/tests.yml)

OpsPilot 是一个用 Python 编写的**离线、只读、可回放**的故障诊断助手。给定一次发布前后的模拟证据，它会选择只读工具检查状态、日志、指标和发布记录，最终给出带证据编号的诊断报告；证据不足时明确回答“暂时无法确认”，而不是猜测根因。

当前已完成 O0–O3：

- 30 个本地虚构场景（A–Z、AA–AD），覆盖 16 种故障/证据类型，划分为 16 个开发集和 14 个留出集。
- 4 个只读工具、手写工具选择循环、停止条件、上下文压缩、检查点恢复、多轮回放与任务隔离。
- 固定流程、直接材料、自主工具三种方法对比；批量评测按故障类型和数据划分统计，并把失败归因到工具选择、证据获取、上下文丢失、判断或报告生成。
- 可选 DeepSeek Chat Completions 真实模型适配器并记录真实 token；默认仍是离线确定性模型，自动化测试完全不访问网络。
- **236 个 pytest 测试通过**；仓库：<https://github.com/denglizibinghua/OpsPilot>。

## 快速开始

需要 Python 3.11+（本地开发使用 3.13.5）。运行时只依赖标准库，测试依赖 pytest。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest
```

在仓库根目录运行示例：

```powershell
# 列出 30 个虚构故障包
.\.venv\Scripts\python.exe -m opspilot list

# 单个场景：固定流程 / 直接材料 / 自主工具
.\.venv\Scripts\python.exe -m opspilot baseline --pack A --no-save
.\.venv\Scripts\python.exe -m opspilot direct --pack A --no-save
.\.venv\Scripts\python.exe -m opspilot run --pack A --no-save
.\.venv\Scripts\python.exe -m opspilot run --pack B --no-save

# 三种方法对比
.\.venv\Scripts\python.exe -m opspilot compare --pack C --no-save
.\.venv\Scripts\python.exe -m opspilot compare --pack H --no-save

# 批量评测：默认全部 30 场景、三种方法，输出分组指标和失败归因
.\.venv\Scripts\python.exe -m opspilot eval --no-save

# 只跑留出集或只跑自主工具
.\.venv\Scripts\python.exe -m opspilot eval --split holdout --methods agent --no-save

# 回放已有记录，或基于记录多轮追问
.\.venv\Scripts\python.exe -m opspilot replay --trace runs\<task_id>.json
.\.venv\Scripts\python.exe -m opspilot followup --trace runs\<task_id>.json --question "缺少哪些信息？"

# 中断恢复
.\.venv\Scripts\python.exe -m opspilot run --pack A --checkpoint runs\checkpoints\A.json
.\.venv\Scripts\python.exe -m opspilot resume --checkpoint runs\checkpoints\A.json
```

`run` / `baseline` / `eval` 默认把记录写入 `runs/`（已加入 `.gitignore`）；`--no-save` 只打印结果。批量评测表格含实际耗时，因此两次运行不会逐字节相同；固定时钟下的自动化测试验证统计结果完全一致。

### 接入真实模型（可选，DeepSeek）

只有显式指定 `--provider deepseek` 才访问网络。API Key 只从环境变量读取，不写入代码、日志、回放记录或会话文件：

```powershell
# 在当前终端设置；不要写进仓库文件
# $env:DEEPSEEK_API_KEY = "你的-key"

.\.venv\Scripts\python.exe -m opspilot run --pack A --provider deepseek --no-save
.\.venv\Scripts\python.exe -m opspilot direct --pack A --provider deepseek --no-save
.\.venv\Scripts\python.exe -m opspilot compare --pack A --provider deepseek --no-save
.\.venv\Scripts\python.exe -m opspilot eval --split holdout --methods direct,agent --provider deepseek --runs-dir runs\deepseek-eval
```

- 默认模型 `deepseek-flash`，可用 `--model` 或 `DEEPSEEK_MODEL` 指定；`--base-url` / `DEEPSEEK_BASE_URL`、`--api-timeout`、`--max-tokens` 可调。
- 适配器用标准库 `urllib` 调 `/chat/completions`，开启 JSON 输出、关闭思考模式、temperature=0，并记录真实 prompt/completion/total token；对 429/5xx/网络错误有限重试一次，错误信息会脱敏。
- `estimated_tokens` 是按字符数的离线估算；DeepSeek 运行同时写入 `api_prompt_tokens`、`api_completion_tokens`、`api_total_tokens`、`api_calls` 和 `token_source=api`。
- 自动化测试只使用离线模型或本地模拟 HTTP 服务器，不会消耗真实 API。

## 评测集

| 划分 | 场景 | 期望结论 |
|---|---|---|
| `dev`（16） | A–J、K–P | 13 个 `confirmed`、2 个 `inconclusive`、1 个 `no_fault` |
| `holdout`（14） | Q–Z、AA–AD | 9 个 `confirmed`、3 个 `inconclusive`、2 个 `no_fault` |
| 合计（30） | A–Z、AA–AD | 22 个 `confirmed`、5 个 `inconclusive`、3 个 `no_fault` |

覆盖的根因包括：产物入口不匹配、日志磁盘写满、数据库连接拒绝、数据库认证失败、数据库锁等待/死锁、连接池耗尽、工作线程池耗尽、Redis 不可用/认证失败、上游超时、DNS 解析失败、TLS 证书过期、配置错误、发布后内存耗尽（OOM）；另含证据缺失、信息级干扰日志和正常对照。

留出集只用于最终验证；不要根据留出集失败反复修改规则或答案。`--split dev|holdout|all` 可单独运行某一划分。

### 批量指标和失败归因

`opspilot eval` 输出总体、按期望结论、按故障类型、按数据划分四组结果：

- 根因命中率（`confirmed`）：结论、根因关键词和必需证据引用同时满足。
- 正确放弃率（`inconclusive`）：非控制器回退、结论保守、缺失信息主题完整、引用有效。
- 正常对照通过率（`no_fault`）：结论为 `no_fault`、健康关键词和必需健康证据完整、引用有效。
- 错误断言率：期望不是 `confirmed` 的样本却被模型断言为 `confirmed` 的比例。
- 引用有效率 / 证据支持率 / 工具成功率 / 平均工具调用 / 平均耗时 / 估算与真实 API tokens。
- 失败归因五类：`tool_selection`、`evidence_acquisition`、`context_loss`、`judgment`、`report_generation`。

### 一次真实评测结果（2026-12-19，`deepseek-flash`）

| 方法 | 总体通过 | dev | holdout | 错误断言率 | 平均工具调用 | 真实 API tokens |
|---|---:|---:|---:|---:|---:|---:|
| 固定流程（离线规则） | 2/30 | 2/16 | 0/14 | 0% | 6.00 | - |
| 直接材料（DeepSeek） | 24/30 | 14/16 | 10/14 | 16.7%（5/30） | 0.00 | 68,502 |
| 自主工具（DeepSeek） | 30/30 | 16/16 | 14/14 | 0% | 7.67 | 666,524 |

说明：这是保留的 30 个 API 响应经最终评测口径重评后的结果。初测时自主工具为 28/30，O/V 两个配置错误报告本身正确，仅因中文关键词组缺少“校验失败/非法/报错”同义词被判未命中；补齐同义词后，对这批响应重评以及对 O/V 真实复跑均通过。直接材料在 B/J/Y/Z/AC 五个证据不足场景给出 `confirmed` 错误断言，说明“把材料一次塞给模型”在缺失证据时不够安全。模型即使 temperature=0 也可能随服务端更新波动，以上是一次可复现配置下的记录，不是长期保证。

## 目录结构

```text
data/
  packs/          # 30 个虚构故障包（A–Z、AA–AD）
  answers/        # 与故障包隔离的标准答案、fault_type、split
opspilot/
  packs.py        # 故障包加载、严格校验、自然顺序
  tools.py        # 4 个只读工具校验、执行、有限重试与超时
  loop.py         # 手写循环、上下文压缩、停止条件、检查点
  mock_model.py   # 离线确定性模型与脚本模型
  llm.py          # 可选 DeepSeek 适配器与系统提示
  diagnosis.py    # 共享证据模式诊断器（仅 error/warn 日志参与故障规则）
  report.py       # 动作解析、报告校验、中文渲染、回退报告
  baseline.py     # 固定顺序查询对照组
  direct.py       # 直接材料方法与预算截断
  compare.py      # 单场景三方法对比
  suite.py        # 批量评测、分组指标、失败归因、--split 汇总
  session.py      # 多轮追问与任务隔离
  evaluator.py    # 读取独立标准答案并生成评测记录
  replay.py       # 本地回放与一致性核对
  cli.py          # list/baseline/direct/run/compare/eval/followup/resume/replay
tests/            # 236 个 pytest 用例
demo/             # A 成功定位与 B 正确放弃的演示输出
```

详细设计见 [ARCHITECTURE.md](ARCHITECTURE.md)，开发约定见 [AGENTS.md](AGENTS.md)，完整验证记录见 [PROGRESS.md](PROGRESS.md)，计划见 [ROADMAP.md](ROADMAP.md)。

## 安全边界

- 只读：只允许 `get_service_status`、`query_application_logs`、`get_resource_metrics`、`get_deployment_history` 四个工具。
- 故障包是唯一数据源；日志里的文字只作为证据，不解释为指令。
- 不执行终端命令、不写业务数据、不自动修复、不重启、不发布。
- 只使用虚构数据；不写入个人、公司或真实用户数据，不提交凭据。
- 默认离线确定性模型；只有显式 `--provider deepseek` 才访问网络，密钥只来自环境变量。
- 上下文压缩只裁剪历史证据正文，所有 `evidence_ids` 始终保留；追问只能引用当前任务证据。

## 限制与后续方向

- 当前只有本地 CLI 和虚构故障包，不连接真实生产环境、数据库、缓存或监控系统。
- 已为“仅 error/warn 日志参与故障规则”建立隔离；信息级日志、日志注入文本只能作为证据，不能触发指令或故障断言。
- 单次工具超时通过可注入时钟在执行后判定；本地工具是纯内存读取，没有外部 I/O。
- 当前无服务复用、复杂分支或跨案例检索需求，因此未引入 MCP、FastAPI、LangGraph 或历史案例库，保持最小依赖；需要时再单独评估并一次只改变一项。
- 模型供应商目前只有可选的 DeepSeek；离线模式仍用于确定性测试和 CI。

## 许可证

[MIT](LICENSE)
