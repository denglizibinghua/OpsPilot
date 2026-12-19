# OpsPilot

[![tests](https://github.com/denglizibinghua/OpsPilot/actions/workflows/tests.yml/badge.svg)](https://github.com/denglizibinghua/OpsPilot/actions/workflows/tests.yml)

OpsPilot 是一个用 Python 编写的**离线、只读、可回放**的故障诊断助手。给定一次发布前后的模拟证据，它会选择只读工具检查状态、日志、指标和发布记录，最终给出带证据编号的诊断报告；证据不足时明确回答“暂时无法确认”，而不是猜测根因。

当前已完成 O0（故障包、只读工具、固定流程对照组）、O1（手写工具调用循环、离线模拟模型、评测与回放）和 O2（三种方法对比、长日志/上下文压缩、多轮追问隔离、中断恢复、8 个模拟场景与演示记录），并提供可选的 DeepSeek 真实模型适配器；默认仍使用离线确定性模型，测试完全离线可重复。

## 快速开始

需要 Python 3.11+（本地开发使用 3.13.5）。运行时只依赖标准库，测试依赖 pytest。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest
```

在仓库根目录运行示例：

```powershell
# 列出虚构故障包
.\.venv\Scripts\python.exe -m opspilot list

# 固定顺序查询对照组
.\.venv\Scripts\python.exe -m opspilot baseline --pack A
.\.venv\Scripts\python.exe -m opspilot baseline --pack B

# 离线模拟模型 + 手写工具调用循环
.\.venv\Scripts\python.exe -m opspilot run --pack A
.\.venv\Scripts\python.exe -m opspilot run --pack B

# 不写回放记录
.\.venv\Scripts\python.exe -m opspilot run --pack A --no-save

# 回放并核对运行记录
.\.venv\Scripts\python.exe -m opspilot replay --trace runs\<task_id>.json

# 直接材料方法（不调用工具）
.\.venv\Scripts\python.exe -m opspilot direct --pack A

# 对比固定流程 / 直接材料 / 自主工具三种方法
.\.venv\Scripts\python.exe -m opspilot compare --pack A
.\.venv\Scripts\python.exe -m opspilot compare --pack H

# 基于运行记录的多轮追问（会话按任务隔离保存在 runs/sessions/）
.\.venv\Scripts\python.exe -m opspilot followup --trace runs\<task_id>.json --question "缺少哪些信息？"

# 从检查点恢复被中断的任务
.\.venv\Scripts\python.exe -m opspilot run --pack A --checkpoint runs\checkpoints\A.json
.\.venv\Scripts\python.exe -m opspilot resume --checkpoint runs\checkpoints\A.json
```

### 接入真实模型（可选，DeepSeek）

真实模型只在你显式指定 `--provider deepseek` 时才会访问网络，API Key 只从环境变量读取，不会写入代码、日志、回放记录或会话文件：

```powershell
# 先在当前终端或用户环境变量中设置（不要写进仓库文件）
# $env:DEEPSEEK_API_KEY = "你的-key"

# 真实模型 + 工具调用循环
.\.venv\Scripts\python.exe -m opspilot run --pack A --provider deepseek
.\.venv\Scripts\python.exe -m opspilot run --pack B --provider deepseek

# 真实模型 + 直接材料
.\.venv\Scripts\python.exe -m opspilot direct --pack A --provider deepseek

# 真实模型对比三种方法（输出真实 prompt/completion/total tokens）
.\.venv\Scripts\python.exe -m opspilot compare --pack A --provider deepseek

# 可选：指定模型、API 基地址或单次超时
.\.venv\Scripts\python.exe -m opspilot run --pack A --provider deepseek --model deepseek-v4-pro --api-timeout 60
```

- 默认模型 `deepseek-flash`，也可通过 `--model`、环境变量 `DEEPSEEK_MODEL` 指定；当前官方 `/models` 提供 `deepseek-flash`、`deepseek-v4-pro`。
- 环境变量：`DEEPSEEK_API_KEY`（必需）；`DEEPSEEK_BASE_URL`（可选，默认 `https://api.deepseek.com`）；`DEEPSEEK_MODEL`（可选）。
- 适配器使用标准库 `urllib` 调用 `/chat/completions`，开启 JSON 输出并记录真实 `usage`；对 429/5xx/网络错误有限重试一次，401/400 等错误直接返回并脱敏。
- `estimated_tokens` 仍保留为字符估算值；真实 API 用量写入 `usage.api_prompt_tokens`、`api_completion_tokens`、`api_total_tokens`，`token_source` 为 `api`。
- 自动化测试不调用真实 API，全部通过本地模拟 HTTP 服务器验证请求形状、重试、错误脱敏、token 统计和回放。

- 场景 A（发布后首页 502）：定位到构建产物入口与启动命令不匹配，引用启动日志 `A-log-web-0911-missing` 和发布记录 `A-dep-web-0910`。
- 场景 B（同样 502 但缺少后端证据）：明确返回“暂时无法确认”，列出还需要 web 状态、日志、指标和发布记录。
- 场景 C–G：日志磁盘写满、数据库连接被拒绝、Redis 缓存暂时不可用、上游 payments 超时、数据库连接池等待超时。
- 场景 H（正常对照）：所有状态健康、指标正常、无异常日志或发布记录，输出 `no_fault`，不把正常情况误报为故障。
- 重复运行同一场景的标准输出逐字节一致；每次运行的完整事件记录保存在 `runs/`（已加入 `.gitignore`）。
- 实际演示输出保存在 [demo/](demo/)：一次成功定位（A）和一次正确放弃（B），报告只含人工核查建议，没有任何写操作。

## 目录结构

```text
data/
  packs/       # 8 个虚构故障包（A–H）
  answers/     # 与故障包隔离的标准答案，仅评测器读取
opspilot/
  packs.py     # 故障包加载与格式校验
  tools.py     # 4 个只读工具的校验、执行与超时/重试
  loop.py      # 手写工具调用循环、停止条件和回退报告
  mock_model.py# 离线确定性模拟模型、脚本模型与工具选择策略
  llm.py       # 可选的 DeepSeek Chat Completions 适配器（密钥只读环境变量）
  diagnosis.py # 共享的证据模式诊断器（A–H 场景）
  report.py    # 模型动作解析、报告校验与文本渲染
  baseline.py  # 固定顺序查询对照组
  direct.py    # “直接看材料”对照方法与材料预算
  compare.py   # 三种方法对比与用量统计
  session.py   # 多轮追问与会话隔离
  evaluator.py # 读取标准答案并生成评测记录
  replay.py    # 本地回放与一致性核对
  cli.py       # list / baseline / direct / run / compare / followup / resume / replay 命令
tests/         # pytest 自动化测试
demo/          # 成功定位与正确放弃的演示记录
```

详细设计见 [ARCHITECTURE.md](ARCHITECTURE.md)，开发约定和命令见 [AGENTS.md](AGENTS.md)，进展与验证记录见 [PROGRESS.md](PROGRESS.md)，后续计划见 [ROADMAP.md](ROADMAP.md)。

## 安全边界

- 只读：只允许 `get_service_status`、`query_application_logs`、`get_resource_metrics`、`get_deployment_history` 四个工具。
- 故障包是唯一数据源；日志里的文字只作为不可信证据，不解释为指令。
- 不执行终端命令、不写业务数据、不自动修复、不重启、不发布。
- 默认使用离线确定性模拟模型，不需要 API 密钥或外部服务；只有显式 `--provider deepseek` 才访问 DeepSeek API。
- 仅包含虚构数据；不写入个人、公司或真实用户数据。
- 上下文压缩只裁剪历史证据正文，所有 `evidence_ids` 始终完整保留。
- 多轮追问只能引用当前任务自己的证据；检查点恢复不会改变任务 ID 或跨场景串用证据。
- API Key 只从 `DEEPSEEK_API_KEY` 等环境变量读取，不保存在配置、日志、回放记录、会话或错误信息里；`.env` 已加入 `.gitignore`。

## 限制与路线图

- 已接入可选 DeepSeek 适配器；尚未接入其他模型厂商、FastAPI、MCP、LangGraph、数据库或 Docker。离线模式的 token 是字符估算值，DeepSeek 模式记录真实 usage。
- 单次工具超时通过可注入时钟在执行后判定；本地工具是纯内存读取，没有外部 I/O。
- 真实 DeepSeek 验证发现：场景 A/B/C 可正确诊断，场景 H（正常对照）倾向于保守回答“无法确认”而不是 `no_fault`，因为材料中没有延迟指标；这是后续 O3 要统计和迭代的差异。
- 下一步（O3）：扩展评测集（10 例 → 30–50 例），按故障类型统计根因命中率、正确放弃率、错误断言比例和工具成功率，并归因失败；再评估 MCP / FastAPI 等接口。

## 许可证

[MIT](LICENSE)
