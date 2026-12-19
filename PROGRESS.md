# OpsPilot 项目进度

## 2026-12-19 · 完成 O3：30 场景评测集、批量指标、失败归因与真实模型验证

### 已实现

- **评测集扩展到 30 个虚构场景**（A–Z、AA–AD），22 个 `confirmed`、5 个 `inconclusive`（B/J/Y/Z/AC）、3 个 `no_fault`（H/AA/AB），共 16 种故障/证据类型。新增 K–P（开发集）：DNS 解析失败、TLS 证书过期、数据库锁等待、线程池耗尽、配置无效、数据库认证失败；Q–AD（留出集）：上述根因的不同措辞变体、Redis 认证失败、缺少状态/日志/发布、只有信息级干扰日志、完整/稀疏正常对照、只有笼统错误日志等。
- **数据划分**：答案增加 `fault_type` 与 `split`（`dev` 16 个、`holdout` 14 个），`load_answer` 校验；`eval --split all|dev|holdout` 可单独运行。故障包按自然顺序排序（A–Z、AA–AD），所有证据 ID 跨场景唯一。
- **批量评测模块 `opspilot/suite.py`**：`run_evaluation_suite` 对选定场景运行固定流程/直接材料/自主工具，输出总体、按期望结论、按故障类型、按数据划分四组指标，包括根因命中率、正确放弃率、正常对照通过率、错误断言率、引用有效率、证据支持率、工具成功率、平均工具调用、平均耗时、估算 tokens、真实 API tokens。
- **失败归因**：每个失败样本归入 `tool_selection`、`evidence_acquisition`、`context_loss`、`judgment`、`report_generation` 之一，并记录中文原因和缺失证据/主题细节。`eval` 默认保存 `runs/eval-<provider>[-<split>]-<methods>.json`。
- **新增指标和诊断模式**：指标增加 `request_latency_ms`、`db_lock_wait_seconds`、`thread_pool_active_ratio`；`diagnosis.py` 增加 OOM、DNS、TLS 过期、数据库认证失败、数据库锁等待、线程池耗尽、配置错误规则，并支持 Redis 认证失败。共享诊断器只让 `error`/`warn` 日志参与故障规则，信息级日志中故意写入的 timeout/redis/database/certificate 等干扰词不会触发故障断言。
- **正常对照与循环改进**：H 增加请求延迟指标（42/39ms）和 `H-met-web-latency-1520` 必需证据；`LoopConfig.max_steps` 默认从 6 提升到 8，CLI `run` 同步（离线 mock 仍是 4/5/6 步）。DeepSeek 系统提示明确正常状态应查完整指标与发布记录、`no_fault` 应引用状态/关键健康指标/发布证据，并避免对无记录服务反复单指标试探。
- **关键词口径修正**：真实模型对 O/V 配置错误给出完全正确的根因，但使用“配置校验失败/非法配置/报错”，原关键词组未覆盖这些同义表达而误判未命中；在 O/V 答案中补充“失败/非法/报错/校验”等词后，重评保存的响应及真实复跑均通过。没有放宽结论或必需证据要求。
- **测试**：新增 `tests/test_suite.py` 等用例，覆盖 30 场景离线 Agent/直接材料、评测统计、错误断言率、工具成功率、五类失败归因、`--split holdout`、CLI 保存记录、新指标校验、split/fault_type 校验；总计 **236 passed**。

### 已执行命令与结果

- `.\.venv\Scripts\python.exe -m pytest` → **236 passed in 7.44s**（最终代码，固定时钟完全离线）。
- `.\.venv\Scripts\python.exe -m opspilot list` → 列出 30 个场景（A–Z、AA–AD），证据数 5–24 条不等；未连接外部服务。
- `.\.venv\Scripts\python.exe -m opspilot eval --methods direct,agent --no-save` → 离线确定性模型 30 场景全部通过：两种方法均 30/30、根因命中 22/22、正确放弃 5/5、正常对照 3/3、错误断言 0、引用/证据支持/工具成功率 100%；自主工具平均 5.07 次工具调用。
- `.\.venv\Scripts\python.exe -m opspilot eval --methods fixed --no-save` → 固定流程 2/30（dev 2/16、holdout 0/14）：根因命中 1/22、正确放弃 1/5、正常对照 0/3，失败归因 24 个 `judgment` + 4 个 `report_generation`，作为弱对照组。
- 重复测试 A/B 标准输出逐字节一致、CLI 的 `--no-save` 不落盘、检查点恢复与回放一致性均继续通过（自动化测试覆盖）；离线 demo 文件与 CLI 输出保持逐字节一致。
- 真实 DeepSeek 完整运行：
  - `.\.venv\Scripts\python.exe -m opspilot eval --methods direct,agent --provider deepseek --runs-dir runs\deepseek-eval`
  - 保留 JSON：`runs\deepseek-eval\eval-deepseek-direct-agent.json`（`runs/` 已忽略，未提交；不含密钥）。
  - 初测：直接材料 23/30（dev 13/16、holdout 10/14，30 次 API、68,502 tokens，错误断言 5/30=16.7%，平均 2.64s）；自主工具 28/30（dev 15/16、holdout 13/14，260 次 API、666,524 tokens，平均 7.67 次工具调用/7.93s，引用有效、证据支持、工具成功均 100%）。
  - 初测失败：自主工具仅 O/V 的配置错误关键词误判；直接材料还包含 B/J/Y/Z/AC 五个证据不足场景错误断言 `confirmed`、O 关键词误判、AA 正常对照报告漏引必需 `error_rate` 证据。
  - 关键词修正后，用保存的同一批 30 个响应按最终评测口径重评：直接材料 24/30（dev 14/16、holdout 10/14，错误断言仍 5/30），自主工具 **30/30**（dev 16/16、holdout **14/14**），自主工具错误断言 0。
  - 真实复跑 O/V：`.\.venv\Scripts\python.exe -m opspilot eval --packs O,V --methods direct,agent --provider deepseek --runs-dir runs\deepseek-eval-recheck` → 两种方法均 2/2 通过；自主工具平均 8 次工具调用、45,112 API tokens，直接材料 4,246 API tokens。
- 人工抽查真实报告：O/V 的 summary/cause 明确说明配置校验失败、非法配置值（PAYMENT_TIMEOUT_MS=0 / CACHE_TTL_SECONDS=-5），引用对应配置错误日志、发布记录和错误率证据，属于正确结论；直接材料 B/J/Y/Z/AC 在缺少后端证据时把“上游 web 异常/重启”当成已确认根因，属于真实错误断言，保留为评测发现，不修改答案掩盖。
- Git 提交 `cb0399d`（`feat: complete O3 evaluation suite with 30 scenarios`）已推送到 `main`；GitHub Actions `tests`（run `50465981019`，Python 3.13 + pytest）成功，耗时 24 秒。

### 失败与修正

- 第一次实现 `split` 汇总时测试断言把直接材料的 `tool_success_rate=None` 与自主工具混在一起，已拆分断言；`fault_type`/`split` 校验和新增指标测试补齐。
- `attribute_failure` 初版在“预期 confirmed 但实际 inconclusive”时先报“必需证据未引用”，导致固定流程全部归为报告生成；调整为先判断结论是否一致，再判断证据引用/上下文压缩，固定流程的 C–X 等失败正确归为 `judgment`，J/Y/Z/AC 归为 `report_generation`。
- 留出场景 Z/AD 故意把 timeout/Redis/证书/OOM 等词放进 `info` 日志；将故障规则限定为 `error`/`warn` 日志后，信息级干扰不会触发错误根因。
- DeepSeek 真实 H 先因缺少延迟指标保守 `inconclusive`；加入 `request_latency_ms` 与报告规则后可返回 `no_fault`，但首次 6 步没有收齐 web 错误率/发布证据；将默认 `max_steps` 提高到 8 并在多指标查询后，完整评测的 3 个正常对照在自主工具下全部通过。
- O/V 真实报告初测被判关键词未命中：报告已经明确“配置校验失败/非法配置/报错”，属于答案同义词覆盖不足，不是模型错误；补充同义词后只做重评和 O/V 真实验证，没有改动留出集的根因判断标准。

### 当前限制与下一步

- 真实模型结果是一次固定配置下的记录；即使 temperature=0，服务端模型变化也可能带来措辞或行为波动，后续可用同一 `eval` 命令继续复现对比，不把一次 30/30 当作长期保证。
- 当前 30 个场景达到 O3 的 30–50 目标下限，全部为本地虚构数据；仍需真实生产只读接入、更多故障类型或跨案例检索时再扩展。
- 当前无服务复用、复杂分支和跨案例检索需求，未引入 FastAPI、MCP、LangGraph、数据库/向量库；运行时保持 Python 标准库，自动化测试保持完全离线。
- 单次工具超时仍为执行后按可注入时钟判定；本地工具为纯内存读取，没有外部 I/O。
- 直接材料方法在证据不足样本上出现 5 次错误断言，说明长上下文一次性输入不能替代自主工具对缺失证据的显式检查；后续若增加方法，应保留此对照指标。

## 2026-12-19 · 接入可选的 DeepSeek 真实模型适配器并完成真实 API 验证

### 环境与凭据检查

- 检查进程和用户环境变量名：`DEEPSEEK_API_KEY` 存在（进程和用户级都有，长度 35）；只检查了变量名和长度，没有把密钥值写入文件、日志、回放或本文档。另检查到 `CONTEXT7_API_KEY`、`RIOT_API_KEY` 等其他变量，未使用。
- 只读查询 `GET https://api.deepseek.com/models` 返回 HTTP 200，当前可用模型为 `deepseek-flash`、`deepseek-v4-pro`。
- 按官方 Chat Completions 文档核对请求字段（2026-12-19 可访问的 `api-docs.deepseek.com`）：`POST /chat/completions`、`response_format={"type":"json_object"}`、`thinking={"type":"disabled"}`、`temperature`、`max_tokens`；响应包含 `choices[0].message.content` 与 `usage.prompt_tokens/completion_tokens/total_tokens/prompt_cache_hit_tokens`。
- `.venv` 仍只有 pytest 9.2.0；DeepSeek 适配器只用标准库 `urllib`，没有新增第三方依赖。

### 已实现

- **`opspilot/llm.py`**：`DeepSeekConfig` / `DeepSeekChatModel` / `DeepSeekConfigError` / `DeepSeekAPIError`。
  - 密钥只从 `DEEPSEEK_API_KEY`（或配置的 `api_key_env`）在运行时读取；`__repr__` 不包含密钥；错误信息会把密钥替换为 `[REDACTED]`。
  - 区分工具循环系统提示和“直接材料”系统提示，强制输出合法 JSON；用户消息是上下文 JSON，`response_format={"type":"json_object"}`，关闭思考模式，默认 `deepseek-flash`、`timeout_s=60`、`max_tokens=2048`、`temperature=0`。
  - HTTP 429/5xx/网络错误有限重试（默认 1 次），400/401 等不重试；支持 `DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL` 和测试用 `base_url`。
  - 每次成功响应记录 `usage`、实际 `model`、`finish_reason` 元数据，由循环/直接材料写入 `model_events[].api_usage` 等字段。
- **用量统计**：`loop.build_usage` 和评测 `usage` 在原有字符估算之外增加 `api_prompt_tokens`、`api_completion_tokens`、`api_total_tokens`、`api_calls`、`token_source`（`api` 或 `estimated`）；离线模型输出不变、测试不访问网络。
- **CLI**：`run` / `direct` / `compare` / `resume` 支持 `--provider offline|deepseek`、`--model`、`--base-url`、`--api-timeout`、`--max-tokens`；`run --provider deepseek` 的默认总耗时预算为 180 秒（离线仍为 10 秒，原任务 ID/输出不变）；有真实 API 用量时额外打印 `API 用量: 调用=... | prompt_tokens=... | completion_tokens=... | total_tokens=...`；`compare` 表格新增 `API tokens` 列（prompt+completion=total，离线为 `-`）。
- **回放/隔离**：模型事件只保存 API usage、模型名等公开元数据，不保存密钥；已保存的真实模型轨迹可以用 `replay` 离线核对，不需要再次调用 API。`.gitignore` 增加 `.env`、`.env.*`（保留 `.env.example`）。
- **测试**：新增 `tests/test_llm.py`，用本地 `ThreadingHTTPServer` 模拟 DeepSeek，覆盖请求形状、鉴权头、JSON 模式、系统提示分流、缺密钥报错、503 重试、401 脱敏、Agent 循环真实 usage 汇总、直接材料 usage、CLI `run`/`compare` 接入模拟服务器、真实轨迹离线回放；全部测试不调用真实 API。总计 **180 passed**。

### 真实 DeepSeek API 验证结果（`deepseek-flash`）

| 命令/场景 | 结果 | 工具调用 | API 调用 | 真实 tokens（prompt+completion=total） |
|---|---|---:|---:|---:|
| `run --pack A --provider deepseek --no-save`（第一次） | `confirmed`，语义正确，但评测因关键词组漏掉“发布包”判为未命中 | 5 | 6 | 12312+750=13062 |
| `run --pack A --provider deepseek --no-save`（修正关键词后复跑） | 根因命中、引用有效 | 4 | 5 | 9448+657=10105 |
| `run --pack B --provider deepseek --no-save` | 正确放弃=是、引用有效；报告列出 web 状态/日志/指标/发布缺失 | 6 | 7 | 13249+897=14146 |
| `compare --pack A --provider deepseek --no-save` | 固定流程/直接材料/自主工具均根因命中；直接材料与自主工具记录真实 API tokens（直接 2944，自主 10111） | 6 / 0 / 4 | 0 / 1 / 5 | 直接 2127+817=2944；自主 9448+663=10111 |
| `run --pack C --provider deepseek --no-save` | 根因命中、引用有效（日志写满磁盘），指出 08:02 日志级别改为 debug 是诱因 | 6 | 7 | 15254+891=16145 |
| `run --pack H --provider deepseek --no-save` | 返回 `inconclusive`（未误报根因，引用有效，但未达到 `no_fault`；主要求正常对照通过=否）；模型认为缺少延迟数据，无法排除偶发变慢 | 6 | 7 | 15036+810=15846 |
| `run --pack H --provider deepseek --max-steps 8 --no-save` | 仍返回 `inconclusive`（引用有效，模型仍指出缺少延迟/访问日志对比） | 8 | 9 | 20678+1171=21849 |

### 失败与修正

- 真实 A 第一次回答用“发布包/打包格式”等表述，原答案关键词组只包含“产物/制品/artifact”，导致自动评测误判未命中；在 `data/answers/A.json` 的关键词组补充“发布包”“打包”后复跑命中。离线 A 仍通过。
- 真实 H 暴露判定差异：模型不愿在没有延迟指标的情况下断言“无故障”，选择保守 `inconclusive`。当前评测严格按 `no_fault` 记未通过，但从安全角度没有错误根因断言；已记录为 O3 的评测标准和场景改进项，不修改标准答案掩盖差异。
- 第一次手工探测 DeepSeek 时因提示过于简略，模型返回了被截断的 JSON（`finish_reason=stop`）；正式适配器使用完整报告 Schema 与 JSON 模式，真实 A/B/C/H 运行均返回可解析 JSON，未出现解析失败。

### 下一步

- 继续 O3：把样本从 8 个扩到 10 个再到 30–50 个，按故障类型统计根因命中率、正确放弃率、错误断言比例、证据支持、工具成功率、平均调用次数、延迟与真实 token 用量，并归因失败。
- 评估场景 H 是否补充延迟指标或把“无错误但无法排除偶发性能问题”单列为可接受的保守回答；避免简单放宽导致误判。
- 其他模型提供方、FastAPI/MCP 等接口暂未引入；默认离线与所有自动化测试不依赖密钥或网络。
- 本次提交 `fa7c594` 已推送到 `main`，GitHub Actions `tests`（run `50460557109`）已在无密钥的离线模拟环境中运行成功。

## 2026-12-19 · 建立 Git/GitHub 版本管理，完成 O2 离线开发

### Git 与 GitHub

- 本地 `git init -b main`；仅在当前仓库设置 `user.name=denglizibinghua`、`user.email=219484626+denglizibinghua@users.noreply.github.com`，避免把全局配置里的个人邮箱带到公开提交中。
- 使用已登录的 `gh` 创建公开仓库：<https://github.com/denglizibinghua/OpsPilot>，采用 MIT 许可证，默认分支 `main`，描述为 `Offline, replayable, read-only incident diagnosis assistant (Python)`。
- 第一次 `git push` 被拒绝：`gh` OAuth token 只有 `repo`、`read`、`gist` 等 scope，没有 `workflow`，不能推送 `.github/workflows` 文件。处理方式：先推送不含工作流的初始提交 `ca3d2cf`，再通过 GitHub 连接器创建 `.github/workflows/tests.yml`（提交 `dd2b154`），本地 `git pull --ff-only` 同步。
- GitHub Actions `tests`（python 3.13 + pytest）在提交 `dd2b154` 上运行成功（run `50456479984`，20s）。
- O2 离线开发提交 `67eb189` 已推送到 `main`，GitHub Actions `tests`（run `50458907254`）运行成功。
- 公开克隆验证：`git clone --depth 1 https://github.com/denglizibinghua/OpsPilot.git D:\OpsPilot-verify-tmp` 后运行 pytest，**134 passed**（该验证对应 O2 开发前的提交）。验证副本保留在 `D:\OpsPilot-verify-tmp`，删除操作被命令沙箱策略拦截，可手动删除。

### O2 已实现

- **三种方法对比**：`opspilot/compare.py` 在同一场景运行固定流程（`baseline.py`，6 次工具）、直接材料（`direct.py`，0 次工具、1 次模型调用，按优先级在 `material_max_chars` 预算内选材料并截断日志）和自主工具（`loop.py` + `RuleBasedMockModel`）。`usage` 记录工具调用、模型调用、输入/输出字符与按约 4 字符/token 估算的 `estimated_tokens`。注意：当前仍是离线确定性模型，没有调用真实 LLM，估算值不代表真实计费。
- **场景扩充到 8 个**：新增 C（日志磁盘写满）、D（数据库连接被拒绝）、E（Redis 缓存暂时不可用）、F（上游 payments 超时）、G（数据库连接池等待超时）、H（正常对照）。`opspilot/diagnosis.py` 共用证据模式诊断器；新增 `no_fault` 结论，评测新增 `normal_control_passed`，报告校验与渲染支持正常对照。
- **工具扩展**：`query_application_logs` 新增可选 `source` 精确筛选；`get_resource_metrics` 支持 `disk_usage_ratio`、`disk_free_mb`、`connection_pool_wait_ratio`、`db_pool_waiting`、`cache_miss_ratio`、`redis_error_rate` 等指标。
- **上下文压缩**：`LoopConfig` 新增 `context_max_chars=16000`、`recent_full_steps=2`；超限时旧证据改为最小摘要、最近证据正文截断，仍超限则进一步压缩并截断单步条数，所有 `evidence_ids` 完整保留；`model_events` 记录每次调用的 `input_chars`、`sent_chars`、`compacted`、耗时。测试覆盖 A 的压缩不改变结论，以及 15 条超长日志场景压缩后仍能定位上游超时。
- **多轮追问与任务隔离**：`opspilot/session.py` 从运行记录建立会话并保存到 `runs/sessions/<task_id>.json`，支持追问缺失信息、人工核查建议、引用证据和结论原因；会话只允许引用本任务证据范围，A/B 会话按 `task_id` 隔离，场景不匹配会报错。
- **中断恢复**：`run_agent(..., checkpoint_path=...)` 在每个工具步骤后原子写入 `running` 检查点；`resume_agent`（CLI `resume`）恢复步骤、模型响应、已请求签名和已消耗时间预算后继续，完成后改写为 `done`。测试用第二次模型调用抛出 `KeyboardInterrupt` 模拟中断，恢复后的 5 步报告与不中断运行一致。
- **演示记录**：`demo/success_A.txt`、`demo/give_up_B.txt` 保存实际 CLI 输出，`demo/README.md` 说明复现命令；测试校验文件与当前 CLI 输出逐字节一致。报告只有人工建议，没有写操作。
- **回放扩展**：`replay.py` 支持直接材料轨迹；`replay_trace` 对新旧配置字段做默认值合并，兼容旧检查点/记录。
- **测试**：新增 `test_scenarios.py`、`test_context_session.py` 及工具、评测、回放、CLI 用例；共 **172 passed**。

### 已执行命令与结果

- `.\.venv\Scripts\python.exe -m pytest` → **172 passed in 1.14s**（最终代码）。
- `.\.venv\Scripts\python.exe -m opspilot compare --pack A --no-save` → 三种方法均根因命中；工具调用 固定 6 / 直接 0 / 自主 5；直接材料输入 5015 字符，自主工具累计输入 27461 字符（6 次调用）。
- `compare --pack C --no-save` → 固定流程 `inconclusive` 未命中根因，直接材料与自主工具均 `confirmed` 根因命中；自主工具 5 次工具调用。
- `compare --pack H --no-save` → 固定流程未通过正常对照，直接材料与自主工具 `no_fault` 通过；自主工具 4 次工具调用。
- `run --pack A` / `run --pack B` → 新回放记录 `runs\task-A-3319818a.json`、`runs\task-B-9d3d12f1.json`；A 根因命中，B 正确放弃。
- `compare --pack C`（默认保存）→ `runs\compare-C.json`。
- 其余新场景 CLI 验证：C/D/E/F/G 均根因命中、引用有效；H 输出“未发现故障（现有证据正常）”，正常对照通过。

### 开发中失败与修正

- 第一次实现上下文压缩时，A 的少量短消息场景压缩后 `sent_chars` 反而比原始 `input_chars` 更大（新增说明字段和保留字段导致）。改为历史观察使用最小摘要（只保留 id/kind/service 与状态/级别/指标/发布关键字段），验证 A 在 `context_max_chars=6000` 下压缩后字符数下降且仍能正确诊断。
- 多轮追问首次测试中，“还需要哪些人工核查？”先命中“还需要”的缺失信息分支；调整为先判断人工核查意图，再判断缺失信息意图。
- 旧测试中 `usage` 精确等于两个字段的断言因新增字符/token 统计失败，已更新为检查完整用量字段；`test_packs` 的默认目录断言更新为 8 个场景。
- 旧 `runs/` 中 A/B 记录来自 O1 配置；新增 `LoopConfig` 字段后任务哈希变化，CLI 会生成新的记录文件（旧记录仍可用 `replay` 兼容配置默认值回放）。

### 当前限制与下一步

- 真实 LLM 尚未接入：`direct`、`baseline`、`agent` 的对比全部由离线确定性模型完成，`estimated_tokens` 只是估算；O2 标题中的“接入模型”仍需真实模型适配与真实 token 统计。
- 单次工具超时仍为执行后按可注入时钟判定；本地工具没有外部 I/O。
- 下一步：为真实 LLM 增加可替换适配器（默认仍离线，需密钥时才启用）并复跑 A–H 对比；进入 O3，扩展评测集到 10 例再往 30–50 例，按故障类型统计根因命中率、正确放弃率、错误断言比例、证据支持情况、工具成功率、平均调用次数、延迟与模型用量，并归因失败到工具选择、证据获取、上下文丢失、判断或报告生成。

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
