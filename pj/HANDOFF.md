# PJ 表格识别交接

截至 2026-11-20，已将 908 道题接入本地 baseline，覆盖 39 道结构恢复、653 道内容提取和 216 道内容推理。模型走百炼 API，离线流程负责证据提取、复算、局部合并和提交校验。整个流程无需本地训练。

## 已评分工作簿

下表为用户反馈的天池总分。天池只提供总分，无法按单题确认得失。随仓库保存每份提交的原始 Excel 字节与相应报告或快照清单。[文件校验清单](handoff_manifest.json)

| 分数 | 工作簿目录（均位于 `baseline/runs/`） | 方案 |
| --- | --- | --- |
| 70.40 | [`baseline_70_40`](baseline/runs/baseline_70_40/) | Qwen3.8-Flash 首次全量，904 题非空 |
| 71.10 | [`baseline_71_10`](baseline/runs/baseline_71_10/) | 两阶段结构恢复，局部重跑 39 道结构题 |
| 71.30 | [`baseline_71_30`](baseline/runs/baseline_71_30/) | 修复失败的 13 道结构题，按原结果回退 |
| 71.00 | [`pdf_native_v1`](baseline/runs/pdf_native_v1/) | 加入 PDF 原生文字和坐标，重跑 198 题，实际改动 24 题 |
| 71.60 | [`baseline_71_60`](baseline/runs/baseline_71_60/) | 从带思考候选中选出 5 道有原图证据的修订 |
| 74.10 | [`baseline_74_10`](baseline/runs/baseline_74_10/) | Max 同文档分组跑 869 道内容题。按当时的提交顺序关联原始分组工作簿 |
| **81.70** | [`baseline_81_70`](baseline/runs/baseline_81_70/) | 回放、原表核对和跨页结构修订，相对 74.10 版改动 157 题。按当时的提交顺序关联该快照 |
| 81.70 | [`candidate_81_70_json_numbers`](baseline/runs/candidate_81_70_json_numbers/) | 对照 JSON 数组内的数值类型 |
| 81.70 | [`candidate_81_70_excel_numbers`](baseline/runs/candidate_81_70_excel_numbers/) | 对照 Excel 数值单元格类型 |
| 81.30 | [`candidate_81_70_table_scope`](baseline/runs/candidate_81_70_table_scope/) | 改 8 道选表与计数口径题，净降 0.40 分 |

已知最高为 **81.70**。冻结的 [81.70 分提交](baseline/runs/baseline_81_70/submission.xlsx) 共 908 题，906 题非空。后续改动从这份底稿合并。

## 演进过程

1. **结构恢复与局部重跑。** 将整表行列分析和目标范围恢复拆开。补上行列、合并矩形及答案结构校验。失败题回退旧答案，未选题逐项保留。
2. **证据对照。** 接入 PDF 原生文字、坐标、矢量格线，另做图片局部裁剪转正和思考模式实验。60 题核验集按文档分为 40 道开发题和 20 道保留题。已存的 Astra 参考是机器标签，本地统计为参考一致率。
3. **分组答题与离线回放。** Max 按文档分组处理 869 道内容题。原始 92 组响应中，旧解析成功采用 227 道答案。支持更多合法返回形状后，回放恢复了 547 道原先失败或弃答的记录，实际更新 154 道提交答案。92 组原始响应随 74.10 冻结目录保存，可离线重现。
4. **原表复核。** 优先纠正行列错位、多级列头、跨页表头重复、会计符号、单位和合并范围。接入图像 OCR 定位与原表几何后，冻结 81.70 分版本。36 道历史分歧题的盲复核清单、封存答案和逐题对照均有记录。
5. **81.70 分后的对照。** 两种数值类型对照同分，8 题取表口径对照降到 81.30。数组表达、并列答案、无印刷标题等试验分开记录。上线前的本地检查覆盖格式、真实单元格范围、重复题、合计和差额。

## 换机后运行

用 PowerShell 在新电脑克隆本仓库，安装 Python 3.12 和固定依赖。

```powershell
git clone https://github.com/mimiqi/FDU-CS40025-AIPractise.git
Set-Location FDU-CS40025-AIPractise/pj/baseline
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe verify_handoff.py
.\run.ps1 validate --submission runs/baseline_81_70/submission.xlsx
```

上述核验只读本地题单、源文件与快照，进行 SHA-256 及提交格式检查。项目带有原始题单、模板和 89 份实际引用文件，解出即按原路径使用。常用 OCR 坐标缓存也已带走。验证通过后可直接复查原图或运行下列离线命令。

```powershell
.\run.ps1 answer-consistency-audit --submission runs/baseline_81_70/submission.xlsx
.\run.ps1 answer-scope-audit --submission runs/candidate_81_70_source_refined/submission.xlsx --structure-review configs/structure_879_visible_outline.json
.\run.ps1 round5-replay
```

如果 PowerShell 执行策略限制脚本启动，可用 `.venv` 下的 Python 直接运行 `manage.py`，其余命令参数相同。例如 `.\.venv\Scripts\python.exe manage.py validate --submission runs/baseline_81_70/submission.xlsx`。

需要重跑模型时，按 [`.env.example`](baseline/.env.example) 在新电脑本地新建 `.env`，填入该电脑使用的百炼密钥和兼容接口地址。先运行 `.\run.ps1 smoke` 检查三题调用。真实调用会产生用量。完整运行、裁剪、批量重跑和证据配置见 [baseline 操作说明](baseline/README.md) 与 [上游来源](baseline/UPSTREAM.md)。

## 2026-11-20 阶段复核

两轮试验均以 [81.70 分冻结版](baseline/runs/baseline_81_70/submission.xlsx)为底稿，每轮按源文件隔开 30 道开发题和 60 道保留题。

| 试验 | 有原表证据的候选 | 实质答案差异 | 保留组可裁定 | 净纠正 |
| --- | ---: | ---: | ---: | ---: |
| 原表定位与复算 | 145 | 0 | 53 | 0 |
| 取表范围 | 116 | 1 | 51 | 0 |

取表范围试验将页码与表区定位放在读值之前，覆盖同页编号表、重复小计、多级表头及部分日程统计。第 111 题由程序重现了已有的三列修订。阶段门槛要求高风险保留组至少净纠正 6 道、覆盖至少 3 份源文件，常规保留组零退步。本轮未达到门槛，交接继续使用已回读校验的 908 题冻结版。

Git 随本次更新提供代码、测试和汇总。原始试验的选题、逐题标签、响应和对照位于本机 `baseline/runs/offline/stage_81_70/` 和 `baseline/runs/offline/scope_stage_81_70/`。换机后可按 [离线复现步骤](baseline/README.md#8170-分阶段复核)重建选题与取证结果。两轮结果来自离线验证，取表范围试跑的百炼请求未返回答案。

## 接着做什么

- 测分时保留提交文件名、SHA-256 和总分的对应关系。平台每天每账号可提交 5 次。确认提分后再建立新的冻结快照。
- 原图复核入口在 `baseline/configs/`。盲复核材料位于 [`baseline/runs/offline/blind_review36_81_70/`](baseline/runs/offline/blind_review36_81_70/)，参考集在 [`baseline/review60/`](baseline/review60/)。源码、题单和模型响应的关键指纹见校验清单。
- 课程最终交付包括排名与分数截图、`submission.xlsx`、最终代码以及两页方案报告。竞赛和课程交付的入口以 [天池赛题页](https://tianchi.aliyun.com/competition/entrance/532510/information) 和课程平台的要求为准。

Git 中保留源码、题单与实际使用的原图、评分工作簿、必要响应与复核记录。新机器自行重建 Python 环境、生成页面预览并配置百炼凭据。
