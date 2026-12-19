# OpsPilot

OpsPilot 是一个用 Python 编写的**离线、只读、可回放**的故障诊断助手。给定一次发布前后的模拟证据，它会选择只读工具检查状态、日志、指标和发布记录，最终给出带证据编号的诊断报告；证据不足时明确回答“暂时无法确认”，而不是猜测根因。

当前已完成 O0（故障包、只读工具、固定流程对照组）和 O1（手写工具调用循环、离线模拟模型、评测与回放），正在进入 O2。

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
```

- 场景 A（发布后首页 502）：定位到构建产物入口与启动命令不匹配，引用启动日志 `A-log-web-0911-missing` 和发布记录 `A-dep-web-0910`。
- 场景 B（同样 502 但缺少后端证据）：明确返回“暂时无法确认”，列出还需要 web 状态、日志、指标和发布记录。
- 重复运行同一场景的标准输出逐字节一致；每次运行的完整事件记录保存在 `runs/`（已加入 `.gitignore`）。

## 目录结构

```text
data/
  packs/       # 虚构故障包（A：21 条证据；B：5 条网关证据）
  answers/     # 与故障包隔离的标准答案，仅评测器读取
opspilot/
  packs.py     # 故障包加载与格式校验
  tools.py     # 4 个只读工具的校验、执行与超时/重试
  loop.py      # 手写工具调用循环、停止条件和回退报告
  mock_model.py# 离线确定性模拟模型与脚本模型
  report.py    # 模型动作解析、报告校验与文本渲染
  baseline.py  # 固定顺序查询对照组
  evaluator.py # 读取标准答案并生成评测记录
  replay.py    # 本地回放与一致性核对
  cli.py       # list / baseline / run / replay 命令
tests/         # pytest 自动化测试
```

详细设计见 [ARCHITECTURE.md](ARCHITECTURE.md)，开发约定和命令见 [AGENTS.md](AGENTS.md)，进展与验证记录见 [PROGRESS.md](PROGRESS.md)，后续计划见 [ROADMAP.md](ROADMAP.md)。

## 安全边界

- 只读：只允许 `get_service_status`、`query_application_logs`、`get_resource_metrics`、`get_deployment_history` 四个工具。
- 故障包是唯一数据源；日志里的文字只作为不可信证据，不解释为指令。
- 不执行终端命令、不写业务数据、不自动修复、不重启、不发布。
- 默认使用离线确定性模拟模型，不需要 API 密钥或外部服务。
- 仅包含虚构数据；不写入个人、公司或真实用户数据。

## 限制与路线图

- 目前没有接入真实大模型、FastAPI、MCP、LangGraph、数据库或 Docker。
- 单次工具超时通过可注入时钟在执行后判定；本地工具是纯内存读取，没有外部 I/O。
- 下一步（O2）：对比固定流程、直接看材料和模型自主选工具三种方法；长日志压缩与上下文裁剪；扩充磁盘满、数据库连接异常、Redis 不可用、上游超时、连接池等待和正常对照等场景；验证多轮任务隔离与中断恢复。

## 许可证

[MIT](LICENSE)
