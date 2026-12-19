# OpsPilot 离线演示记录

本目录保存两次本地离线运行的实际输出，用于演示“成功定位”和“正确放弃”。

- `success_A.txt`：场景 A，助手定位到构建产物入口与启动命令不匹配，引用启动日志和发布记录，并给出人工核查步骤。
- `give_up_B.txt`：场景 B，只有网关侧证据时，助手明确说明暂时无法确认根因，并列出还需要补齐的证据。

复现命令（在仓库根目录执行）：

```powershell
.\.venv\Scripts\python.exe -m opspilot run --pack A --no-save
.\.venv\Scripts\python.exe -m opspilot run --pack B --no-save
```

两份报告都只有人工核查建议，没有任何写操作；工具列表中不存在终端执行、修改配置、重启或发布能力。
