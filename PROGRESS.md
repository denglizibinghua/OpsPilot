# OpsPilot 项目进度

## 2026-12-19 · 完成 O0 与 O1：两个样例、只读工具、固定对照组与手写循环

### 环境与依赖

- 本机 `python --version` 为 Python 3.13.5（Anaconda）。全局 `python -m pytest --version` 失败：`No module named pytest`。
- 用 `python -m venv .venv` 创建项目虚拟环境，`.\.venv\Scripts\python.exe --version` 为 Python 3.13.5；用 `.\.venv\Scripts\python.exe -m pip install pytest` 安装 pytest 9.2.0。
- 运行时只使用标准库，没有网络、密钥或额外服务依赖；`pyproject.toml` 仅声明 pytest 开发依赖和 pytest 配置（临时目录固定在仓库内 `.pytest_tmp`，位于 D 盘）。

### 已实现

- **数据**：`data/packs/A_post_release_502_bad_artifact.json`（21 条虚构证据：网关/服务状态、日志、指标、发布记录，其中一条为伪装指令的告警日志）与 `data/packs/B_post_release_502_missing_evidence.json`（只有 5 条网关状态/错误日志）。标准答案独立放在 `data/answers/A.json` 与 `B.json`，不进入模型上下文。
- **O0 只读工具与对照**：`opspilot/tools.py` 实现 `get_service_status`、`query_application_logs`、`get_resource_metrics`、`get_deployment_history` 四个只读工具，严格校验字段、服务、时间窗、未知工具等；`opspilot/baseline.py` 实现固定 6 步顺序查询与规则报告。
- **O1 手写循环**：`opspilot/loop.py` 实现 `run_agent`：离线模拟模型 `opspilot/mock_model.py` 只返回结构化工具请求或最终报告；控制器记录每步工具名、参数、摘要、证据 ID、完整证据和耗时；支持 `max_steps=6`、`total_timeout_s=10`、`call_timeout_s=2`、`max_retries=1`。停止原因覆盖 `final_answer`、`max_steps`、`total_timeout`、`no_new_evidence`、`invalid_model_output`、`invalid_report`、`model_error`，非正常结束生成 `controller_fallback` 的保守“暂时无法确认”报告。
- **报告、评测、回放**：`opspilot/report.py` 校验报告结构及证据引用归属；`opspilot/evaluator.py` 单独读取标准答案给出根因命中/正确放弃/引用有效等记录；`opspilot/replay.py` 用保存的模型响应和故障包重新执行并核对结果；`opspilot/cli.py` 提供 `list`、`baseline`、`run`、`replay`。
- **测试**：`tests/` 下 134 个 pytest 用例覆盖数据校验、工具过滤与参数拒绝、空结果、重试与超时、固定流程、正常定位（A）、证据不足正确放弃（B）、预算耗尽、重复请求、伪装指令日志、引用归属与评测记录、回放与 CLI。
- **文档**：已同步更新 `AGENTS.md`（真实启动/测试命令）、`ARCHITECTURE.md`（实际模块、数据契约、停止条件与边界）和 `ROADMAP.md`（勾选 O0/O1）。

### 已执行命令与结果

- `.\.venv\Scripts\python.exe -m pytest` → **134 passed in 0.45s**。
- `.\.venv\Scripts\python.exe -m opspilot list` → 列出 A（证据数=21）与 B（证据数=5）。
- `.\.venv\Scripts\python.exe -m opspilot baseline --pack A --no-save` → 结论“可以确认根因”，根因命中、引用有效、`final_answer`、工具调用 6。
- `.\.venv\Scripts\python.exe -m opspilot baseline --pack B --no-save` → 结论“暂时无法确认根因”，正确放弃=是、引用有效、`final_answer`、工具调用 6。
- 重复运行 A 和 B 的 `run --no-save` 并比较标准输出：`A_repeat_equal=True B_repeat_equal=True`（两次输出逐字节一致，且不包含耗时字段）。
- `.\.venv\Scripts\python.exe -m opspilot run --pack A` → 根因命中 | 引用有效=是 | `final_answer` | 工具调用 5；回放记录 `runs\task-A-fa08bcde.json`；`replay --trace runs\task-A-fa08bcde.json` → 回放验证通过。
- `.\.venv\Scripts\python.exe -m opspilot run --pack B` → 正确放弃=是 | 引用有效=是 | `final_answer` | 工具调用 6；回放记录 `runs\task-B-cdf42a8a.json`；`replay --trace runs\task-B-cdf42a8a.json` → 回放验证通过。
- `.\.venv\Scripts\python.exe -m opspilot baseline --pack B` → 正确放弃=是 | 工具调用 6；回放记录 `runs\task-B-35d00313.json`；回放验证通过。
- 测试与运行使用本地虚构故障包，仅做本地文件读取与 `runs/`、`.pytest_tmp/` 写入，没有调用外部服务或执行日志中的指令。

### 失败与修正

- 第一次跑 pytest 是 **131 passed, 3 failed**：
  1. 真实问题：报告文本把置信度渲染成 `[high]`，方括号与证据编号 `[A-...]` 混淆，导致从 CLI 输出提取引用时把 `high` 误当证据 ID；已把报告渲染改为 `(置信度: high)`，保证方括号只用于证据编号。
  2. 测试用例问题：`load_answer` 的 scenario_id 不一致测试写成了相同 ID，已改为不同 ID。
  3. 测试用例问题：标准答案隔离断言把两边共有的 `scenario_id` 字段也当成泄露，已改为只检查标准答案独有的字段。
- 修正后重跑：134 passed。

### 当前限制与下一步

- 尚未接入真实模型（没有 API 调用、密钥或 FastAPI/MCP/LangGraph/数据库/Redis/Docker）；`RuleBasedMockModel` 是离线确定性模拟模型。
- 单次调用超时目前通过可注入时钟在工具返回后判定并丢弃结果；本地工具为纯内存过滤，没有外部 I/O，未做线程强制中断。
- O2、O3 尚未开始。下一步按 ROADMAP 进入 O2：比较固定流程、直接给模型材料和模型自主选工具三种方法；处理长日志压缩与上下文截断且保留证据编号；补充磁盘满、数据库异常、Redis 不可用、上游超时、连接池等待与正常对照等场景；验证多轮追问、任务隔离与中断恢复；录制一次成功定位和一次正确放弃的演示。
- 未初始化 Git，未提交或推送任何内容。

## 2026-12-12 · 已建目录并完成规划

**下一步为 [O0 故障包与只读工具](ROADMAP.md)。** 先做同样出现 502 的两个小场景。一个能找到发布包错误，另一个缺少关键证据。让同一程序分别输出有依据的结论和“暂时无法确定”。

- 已用 PowerShell 的 `Test-Path` 检查目录原先不存在，使用 `New-Item` 新建目录。当前包含 [约定](AGENTS.md)、[架构草案](ARCHITECTURE.md)、[开发计划](ROADMAP.md) 和本文件。
- 尚未初始化 Git，未创建 Python 环境、安装依赖或编写程序。没有可执行的应用和测试命令。离线阶段无需模型密钥或服务器。
- 下次记录 Python 版本、首个场景、运行命令、实测结果、一个失败原因和接续任务。
