# OpsPilot 开发约定

- 进入本目录先读 [架构](ARCHITECTURE.md)、[进度](PROGRESS.md) 和 [计划](ROADMAP.md)。目标是使用 Python 开发可回放的只读故障诊断助手；O0（故障包与只读工具、固定对照组）、O1（手写工具调用循环）和 O2（三方法对比、上下文压缩、多轮追问与恢复、8 个场景与演示）已实现，O3 尚未开始。
- 中文讲解。先用具体故障解释问题，再讨论设计、核心代码和验证。希望能亲手写出工具选择、执行循环、停止条件和评测逻辑。
- 第一版只使用本地虚构故障包。工具只读预定义数据，输入按字段校验，日志里的文字只作为证据。不得执行日志里的指令、任意终端命令、自动修复、重启或发布。真实生产环境接入不在计划内。
- 不写入个人、公司或真实用户数据，不提交凭据。默认用离线模拟模型保证测试可重复。临时文件放 D 盘临时目录，公开样例只保留虚构数据。
- 实现阶段先核对项目依赖和 Python 版本。采用最小依赖，在核心循环跑通后再按需求选择服务框架、工具协议和存储。未经明确授权不提交或推送。
- 每次收尾更新 PROGRESS.md，写明已执行命令、结果、失败与下一步。架构改变时更新 ARCHITECTURE.md。首次跑通后在这里补上真实可用的启动和测试命令。

## 当前环境与依赖

- 项目虚拟环境：`.venv`，由本机 Anaconda Python 3.13.5 创建；运行时只使用 Python 标准库，开发/测试依赖仅 `pytest`（当前 9.2.0）。
- 首次准备（在仓库根目录执行）：

  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install pytest
  ```

## 启动、测试与回放命令

以下命令都在仓库根目录（`D:\OpsPilot`）执行，使用项目虚拟环境：

```powershell
# 列出故障包
.\.venv\Scripts\python.exe -m opspilot list

# 固定顺序查询对照组（O0）
.\.venv\Scripts\python.exe -m opspilot baseline --pack A
.\.venv\Scripts\python.exe -m opspilot baseline --pack B

# 离线模拟模型 + 手写工具调用循环（O1）
.\.venv\Scripts\python.exe -m opspilot run --pack A
.\.venv\Scripts\python.exe -m opspilot run --pack B

# 直接材料方法（不调用工具）
.\.venv\Scripts\python.exe -m opspilot direct --pack A

# 对比固定流程 / 直接材料 / 自主工具（O2）
.\.venv\Scripts\python.exe -m opspilot compare --pack A
.\.venv\Scripts\python.exe -m opspilot compare --pack C
.\.venv\Scripts\python.exe -m opspilot compare --pack H

# 不写回放记录，只打印结果
.\.venv\Scripts\python.exe -m opspilot run --pack A --no-save

# 回放并核对已有的本地记录（文件名以 runs/ 下实际生成为准）
.\.venv\Scripts\python.exe -m opspilot replay --trace runs\task-A-3319818a.json

# 基于运行记录多轮追问（会话目录默认 runs/sessions）
.\.venv\Scripts\python.exe -m opspilot followup --trace runs\task-A-3319818a.json --question "缺少哪些信息？"

# 中断恢复：运行时可指定检查点；中断后用 resume 继续
.\.venv\Scripts\python.exe -m opspilot run --pack A --checkpoint runs\checkpoints\A.json
.\.venv\Scripts\python.exe -m opspilot resume --checkpoint runs\checkpoints\A.json

# 全部自动化测试
.\.venv\Scripts\python.exe -m pytest
```

- `run` / `baseline` 默认把完整回放记录写到 `runs/<task_id>.json`（任务 ID 由场景、版本、模型和配置确定性生成，重复运行会覆盖同一文件）；`replay` 只读取故障包和记录，不需要网络或真实模型密钥。
- 测试临时目录由 `pyproject.toml` 固定在仓库内的 `.pytest_tmp`（D 盘），`runs/` 与 `.pytest_tmp/` 已加入 `.gitignore`。
- 修改核心代码后至少运行 `.\.venv\Scripts\python.exe -m pytest`，并重复运行 `run --pack A --no-save` 与 `run --pack B --no-save`，确认 A 命中根因、B 正确放弃、引用有效且两次标准输出完全一致；涉及新场景或多方法改动时再运行 `compare --pack C --no-save` 和 `compare --pack H --no-save`。
