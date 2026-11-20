# 本地表格识别 baseline

基于老师提供的代码，直接读取 `../multimodal_table_recognition/tests.xlsx` 和 `files/`。数据不复制、不改写。上游版本和本地适配范围见 [UPSTREAM.md](UPSTREAM.md)。

## 当前状态

已接入 908 道题、89 份引用文档（97 页）。数据读取时通过上游修正配置处理三个文件名别名和第 63 题的题型。

原始 baseline 已完成真实调用，用户反馈天池总分为 **70.40**。原始结果有 904 题非空、4 题空白；平台没有逐题答案或分项成绩。此分数来自用户反馈，不是本地计算的准确率。

## 第二轮：保留 71.10 分版本，只重跑失败的 13 题

第一轮用户反馈平台总分 **71.10**，比原始结果增加 0.70 分。第一轮的 39 道结构题中，26 道生成成功、13 道失败；失败题有 12 道沿用旧答案，869 仍为空。最终文件共 908 行、905 题非空，空题为 241、459、869。

已将该版本的提交文件、运行报告、原始响应和修改前代码冻结在 `runs/baseline_71_10/`，附文件校验值，不含 `.env` 和密钥。70.40 分快照和原始第一轮运行目录也保留不变。

从**仓库根目录**依次运行：

```powershell
.\pj\baseline\run.ps1 round2 --dry-run
```

应看到 `selected_questions: 13`、`preserved_questions: 895`、`reported_score: 71.1`、`structure_strategy: "planned_v2"`、`api_requests_this_run: 0`。预检查不读取密钥、不调用 API、不生成提交文件。

```powershell
.\pj\baseline\run.ps1 round2 --workers 2 --max-requests 200
```

这条命令只选择冻结报告中的失败题：**32、51、579、599、649、679、709、719、739、749、759、869、889**。`round2` 锁定这些题号和 71.10 分合并基准，不允许用 `--ids`、`--limit`、`--merge-from` 等参数改变范围。其他实验仍可使用 `run`。

本轮沿用 `qwen3.8-flash`。每题正常 2 个模型响应，默认最多 2 次整表分析、2 次单元格恢复和 3 次网格恢复；每次 HTTP 失败最多再试 1 次，全进程最多 200 个实际 HTTP 请求。代理只完成离线验证，真实模型调用由用户执行。

新结果为 `pj/baseline/runs/structure_v2_failed13/submission.xlsx`，仍是完整的 908 行。其余 **895 题（含第一轮成功的 26 道结构题）保持 71.10 分版本的答案**。选中题再次失败或弃答时保留旧答案，失败状态会如实记录。不得把空答案误认为已经补齐。

```powershell
.\pj\baseline\run.ps1 validate --submission runs/structure_v2_failed13/submission.xlsx
```

若 13 题全部成功，预期摘要含：

```json
{
  "selected_questions": 13,
  "statuses": {"ok": 13},
  "submission_check": {"rows": 908, "nonempty": 906, "blank": 2, "format_valid": true},
  "merge_check": {"unselected_unchanged": true, "preserved_questions": 895}
}
```

241、459 本轮仍保持空白。若仍有失败，查看新目录中的 `run_report.json` 和 `changes.json`；退出码 2 表示有失败，不代表已合并的文件不可读取。中断或重试时重复同一正式命令，成功题走缓存、失败题继续请求；不加 `--refresh`。

第二轮具体修复：

- 整表清单逐行、逐列列出，程序统计长度，避免模型同时输出两套相互矛盾的计数。若旧格式仍提供矛盾计数，则要求重识别，不擅自选择其中一个。
- 接受缺少外层 `plan`、但字段完整且自洽的整表分析。
- 后续阶段只生成单元格或带完整表行号的网格，整表尺寸由程序沿用。若模型又输出冲突尺寸，仍退回纠错。
- 修复请求把错误、上次输出、明确的请求范围和原图放在同一个请求中。网格最多 3 次机会，可修复缺少文本 ID、漏首尾空格和非矩形合并。
- 继续检查漏格、范围外单元格、重叠与完整矩形；不自动补文字，不机械填洞，不按题号写答案。

31 项回归测试已通过；离线集成验证使用真实题单和页面、模拟模型响应，确认 13 题选择、完整合并、其余 895 题逐项不变及缓存/失败保留。离线结果不代表真实模型答题正确率，也不保证继续涨分。

## 第一轮：仅优化 39 道结构题

原始提交、运行报告、修改前代码和文件校验值已保存在 `runs/baseline_70_40/`，不包含密钥。程序禁止向该快照及其子目录写运行结果，使用快照时会检查提交文件校验值。原来的 `runs/full/` 也保留不变。

以下命令从**仓库根目录**运行。先预检查，不读取密钥、不调用 API、不生成提交文件：

```powershell
.\pj\baseline\run.ps1 round1 --dry-run
```

应看到 `selected_questions: 39`、`preserved_questions: 869`、`structure_strategy: "planned"`、`api_requests_this_run: 0`。

由用户执行正式运行：

```powershell
.\pj\baseline\run.ps1 round1 --workers 2 --max-requests 200
```

仍使用 `qwen3.8-flash`，只发送 39 道结构题及其页面。每次进程最多 200 个实际 HTTP 请求，包含重试；每次 HTTP 失败默认最多重试 1 次。每题正常需要两个模型响应，修复和网格恢复会增加请求数。

输出为 `pj/baseline/runs/structure_v1/submission.xlsx`，包含完整 908 行。其余 **869 题的答案保持原样**。选中题失败或弃答时保留基准答案，同时在报告中明确记录失败。

```powershell
.\pj\baseline\run.ps1 validate --submission runs/structure_v1/submission.xlsx
```

如果全部 39 题生成非空答案，预期关键字段如下；实际输出还包含请求量、用量、变化数量和路径：

```json
{
  "total_questions": 908,
  "selected_questions": 39,
  "statuses": {"ok": 39},
  "submission_check": {"rows": 908, "nonempty": 906, "blank": 2, "format_valid": true},
  "merge_check": {"unselected_unchanged": true, "preserved_questions": 869}
}
```

第 241、459 题是提取题，本轮保持原来的空答案，所以顺利完成后仍有 2 个空白。如果有结构题失败，最终空白数可能为 2–4。`statuses` 只统计本次选中的题，`submission_check` 检查合并后的全部题目；有失败时退出码为 2，即使合并文件仍可读取。

中断或达到请求上限后，重复同一正式命令即可。成功结果使用缓存，失败题继续处理；`--refresh` 会重新请求已成功题，只有确实需要时才使用。

### 结构题处理

1. 先根据原图列出完整表逐行摘要、逐列含义、总行列数和表头行数；程序检查摘要数量与尺寸一致。
2. 携带原图和整表分析，再输出请求范围内的单元格。总行列数使用整表尺寸。
3. 检查行列并集、表头覆盖、范围外多余单元格、坐标与重叠。跨边界合并格保留完整跨度，真实空白格保留空文本。
4. 错误反馈给模型重新识别；仍失败时尝试占用网格恢复，再做同样检查，最终失败则保留基准答案。

不按题号写特例、不手填答案。几何检查不能独立保证模型识别的行数、文字或表头层级正确；实际提升需用户运行后提交评测。

### 其他局部实验

筛选题型、题号及 `--limit` 按交集后取前 N 题，保持原题单顺序。按题型/题号重跑必须提供完整的 `--merge-from`：

```powershell
.\pj\baseline\run.ps1 run --ids 1,25,32 --structure-strategy planned --merge-from runs/baseline_70_40/submission.xlsx --output-dir runs/structure_sample --max-requests 20
```

先加 `--dry-run` 可检查选择。合并来源不得与输出文件相同；不同选择或基准须使用不同输出目录，避免混用实验。每次合并都以明确指定的基准文件为起点。也可先试 3 道结构题：

```powershell
.\pj\baseline\run.ps1 round1 --limit 3 --output-dir runs/structure_v1_smoke --max-requests 20
```

此实验仍保留其余 905 题的基准答案。该目录与正式实验独立，不同目录的模型缓存不会自动共享。

### 实验记录

- `run_report.json`：选中题状态、用量、配置、基准校验值、合并检查。
- `changes.json`：选中题的前后答案、变化与来源；`baseline_fallback` 表示保留旧答案。
- `plans/`：已验证的整表分析，不进入提交单元格。
- `responses/`、`records/`、`pages/`：原始响应、成功缓存、页面缓存。
- `experiment.json`：题号与基准标识，防止同一目录混用实验。

新缓存按题型提示词计算，结构题提示词改动不影响提取/推理的新缓存。旧版缓存仍在原目录，第一轮直接合并冻结答案，无需重新调用其他题型。

## 2026-11-18 环境修复

已修复应用更新后旧 Python 路径失效的问题；当前 `.venv` 使用 Python 3.12.14，原依赖和 `.env` 保留，`pip check` 通过。

若再次出现 `No Python at ...`，可在 `pj/baseline` 下用有效的同版本 Python 修复。下面路径须替换为本机实际路径：

```powershell
& 'C:\实际的Python目录\python.exe' -m venv --upgrade --without-pip .venv
.\.venv\Scripts\python.exe -m pip check
```

若执行策略阻止启动脚本，可从仓库根目录直接运行，无需改变系统执行策略：

```powershell
.\pj\baseline\.venv\Scripts\python.exe .\pj\baseline\manage.py round1 --workers 2 --max-requests 200
```

## Windows 运行

在本目录打开 PowerShell。已创建 `.venv` 后可直接运行：

```powershell
.\run.ps1 inspect   # 检查全部题目、文档和数据修正，不调用 API
.\run.ps1 offline   # 真实文档 + 测试响应的离线流程验证，不调用 API
.\run.ps1 test      # 入口、两轮局部重跑、合并与结构范围的回归检查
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

## 原始全量运行方式（第一轮请使用 round1）

确认少量真实调用正常后，再明确执行：

```powershell
.\run.ps1 run --workers 2 --max-requests 2000
.\run.ps1 validate
```

完整结果写入 `runs/full/`。仅当全量运行 908 题且每题非空、没有失败，上游程序才更新本目录的 `submission.xlsx`。成功答案按题目、文档、参数和提示词指纹缓存，可再次运行继续处理失败题；`--refresh` 会重新请求成功题，应谨慎使用。

## 输出与离线验证范围

- `runs/offline/verification.json`：离线检查报告，明确记录 `model_inference_verified=false` 和 `api_calls=0`。
- 离线检查涵盖：全部数据映射、PDF 多页与 PNG/JPG/WEBP 渲染、三种题型、错误 JSON 重试、十进制重算、Excel 题号和空白行、断点缓存、源题单未被改写。
- 有冻结基准时，还会以人工构造的几何测试响应执行全部 39 道结构题，检查范围匹配、908 行合并与其他 869 题逐项不变。测试输出在临时目录清理，不作为提交或准确率依据；`round1_check` 明确记录 `api_calls=0`、`model_inference_verified=false`。
- 有 71.10 分快照时，还会运行第二轮 13 题离线流程，检查其他 895 题的实际 Excel 内容和题号顺序不变；结果记录在 `round2_check`，临时预测文件同样清理。
- 离线测试响应不是模型返回，不用于衡量正确率，相关临时预测文件不会保留。
- 真实调用会在 `runs/smoke/` 或 `runs/full/` 保存页面缓存、逐题结果、原始响应和运行统计。
- `.env`、`.venv`、缓存及输出均已加入本目录 `.gitignore`。
- 本阶段 PJ 内容不提交或推送到 GitHub。
