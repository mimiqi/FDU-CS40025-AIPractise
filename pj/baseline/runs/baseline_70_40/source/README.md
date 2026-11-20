# 本地表格识别 baseline

基于老师提供的代码，直接读取 `../multimodal_table_recognition/tests.xlsx` 和 `files/`。数据不复制、不改写。上游版本和本地适配范围见 [UPSTREAM.md](UPSTREAM.md)。

## 当前状态

已接入 908 道题、89 份引用文档（97 页）。数据读取时通过上游修正配置处理三个文件名别名和第 63 题的题型。

当前可以完成离线集成验证。尚未配置百炼 API，尚未验证真实模型调用或模型答案正确率。离线验证使用明确标注的手写测试响应，临时答案文件会自动清理，不作为比赛提交。

## Windows 运行

在本目录打开 PowerShell。已创建 `.venv` 后可直接运行：

```powershell
.\run.ps1 inspect   # 检查全部题目、文档和数据修正，不调用 API
.\run.ps1 offline   # 真实文档 + 测试响应的离线流程验证，不调用 API
.\run.ps1 test      # 本地入口的回归检查
```

也可以在仓库根目录运行 `& .\pj\baseline\run.ps1 offline`。如系统策略阻止脚本执行，可直接使用 `.\pj\baseline\.venv\Scripts\python.exe .\pj\baseline\manage.py offline`，无需改动系统执行策略。

新机器需要 Python 3.11 或更高版本，在本目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

依赖使用上游固定版本：openpyxl 3.1.5、Pillow 12.3.0、PyMuPDF 1.28.2。当前机器的虚拟环境基于随应用提供的 Python 3.12。不要提交 `.venv`。

## 配置后跑 3 题

在本机 `.env` 填写 `DASHSCOPE_API_KEY` 和 `DASHSCOPE_BASE_URL`。服务地址应从百炼控制台复制，形如 `https://<控制台提供的主机>/compatible-mode/v1`，地域和业务空间必须与密钥匹配。`.env.example` 是可分享模板，真实 `.env` 已被 Git 忽略。

启动器只读取这两个变量，不执行 `.env` 中的命令。现有非空环境变量优先于文件内容。不要将密钥发送到聊天或提交到 Git。

```powershell
.\run.ps1 smoke
```

默认固定为前 3 题（结构恢复、内容提取、内容推理各一题），单并发，每次最多 10 个实际 HTTP 请求，单请求超时 60 秒。原始模型为 `qwen3.8-flash`。这一步会向百炼发送相应题目和页面，产生实际 API 用量。

成功后查看 `runs/smoke/run_report.json` 和 `runs/smoke/submission.xlsx`。后者仍包含全部 908 个题号，少量试跑仅填写 3 题，其余 905 题为空，不能作为完整作业提交。

```powershell
.\run.ps1 validate --submission runs/smoke/submission.xlsx
```

`format_valid=true` 仅表示格式合法；还需要检查 `nonempty`、`blank` 和逐题状态。它不表示模型答案正确，也不表示全量完成。

## 后续全量运行

确认少量真实调用正常后，再明确执行：

```powershell
.\run.ps1 run --workers 2 --max-requests 2000
.\run.ps1 validate
```

完整结果写入 `runs/full/`。仅当全量运行 908 题且每题非空、没有失败，上游程序才更新本目录的 `submission.xlsx`。成功答案按题目、文档、参数和提示词指纹缓存，可再次运行继续处理失败题；`--refresh` 会重新请求成功题，应谨慎使用。

## 输出与离线验证范围

- `runs/offline/verification.json`：离线检查报告，明确记录 `model_inference_verified=false` 和 `api_calls=0`。
- 离线检查涵盖：全部数据映射、PDF 多页与 PNG/JPG/WEBP 渲染、三种题型、错误 JSON 重试、十进制重算、Excel 题号和空白行、断点缓存、源题单未被改写。
- 离线测试响应不是模型返回，不用于衡量正确率，相关临时预测文件不会保留。
- 真实调用会在 `runs/smoke/` 或 `runs/full/` 保存页面缓存、逐题结果、原始响应和运行统计。
- `.env`、`.venv`、缓存及输出均已加入本目录 `.gitignore`。
