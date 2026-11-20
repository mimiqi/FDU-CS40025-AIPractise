# 本地表格识别 baseline

基于老师提供的代码，直接读取 `../multimodal_table_recognition/tests.xlsx` 和 `files/`。数据不复制、不改写。上游版本和本地适配范围见 [UPSTREAM.md](UPSTREAM.md)。

换电脑时先读 [PJ 交接说明](../HANDOFF.md)。其中列出随 Git 保存的实评分工作簿、阶段复核结果、数据校验与恢复步骤。下文也保留了过去试验的命令和当时的状态。

## 当前状态

已接入 908 道题、89 份引用文档（97 页）。数据读取时通过上游修正配置处理三个文件名别名和第 63 题的题型。

原始 baseline 已完成真实调用，用户反馈天池总分为 **70.40**。原始结果有 904 题非空、4 题空白；平台没有逐题答案或分项成绩。此分数来自用户反馈，不是本地计算的准确率。

目前已知最高为用户反馈的 **81.70** 分。按此前提供的 157 题修订版关联本次反馈，冻结快照位于 `runs/baseline_81_70/`。相对 74.10 分提升 7.60 分。历史快照位于 `runs/baseline_74_10/`，第五轮仍以冻结的 `runs/baseline_71_60/submission.xlsx` 为历史对照。第三轮 PDF 原生文字实验用户反馈 **71.00** 分，较当时 71.30 版本少 0.30 分。重跑 198 题实际改变 24 个答案。

### 81.70 分阶段复核

从 `pj/baseline` 运行下列命令。新检出先准备原表复核集，取表范围试验据此避开已选题号。已有选题清单时直接从对应的 `derive` 步骤开始。

```powershell
.\run.ps1 stage-review prepare
.\run.ps1 stage-review derive
.\run.ps1 scope-review prepare
.\run.ps1 scope-review derive
```

以上命令在本机生成选题清单和可追溯候选的 JSON。原表复核结合 PDF 网格、横线、OCR 与操作数。取表范围试验先绑定页码、表区与分组，再读取同一范围内的值。两轮试验均按源文件分开开发组与保留组。

`compare-dev` 和 `compare-holdout` 分别读取输出目录中的 `dev.labels.json` 和 `holdout.labels.json`。参考记录按题号索引，含 `page`、`source_sha256`、`evidence` 和 `answer`，无法裁定的记录以 `status: "ambiguous"` 代替答案。保留组报告记录选题、参考和候选的 SHA-256。通过报告里的保留组门槛并批准逐题变更后，`export` 才生成完整工作簿。

取表试验的 `solve-dev` 和 `solve-holdout` 是另行配置百炼后的选项。它们按文档分组，先返回表区、计入项与排除项，再读取候选答案。原始页图随请求用于读表，只有在已有相应数据使用授权时运行。汇总和已实测工作簿见 [PJ 交接说明](../HANDOFF.md#2026-11-20-阶段复核)。

### 四题原表修订对照

`runs/candidate_81_70_source_refined/submission.xlsx` 在三题合并版的基础上修正第 709 题的发票表头地址拼写，原图为 `Northwestershire`。相对冻结的 81.70 分版只修改第 111、122、709、879 题，完整保留其余 904 题。第 111、122 题依据题单提示选定表格，第 879 题依据混淆矩阵的外框校对。平台分数待测。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/table_hint_trial_81_70.json `
  --structure-review configs/structure_879_visible_outline.json `
  --structure-review configs/reviewed_header_structures.json `
  --output runs/candidate_81_70_source_refined
```

### 81.70 分提交格式对照

```powershell
.\pj\baseline\run.ps1 submission-format-trial --mode json-numbers
.\pj\baseline\run.ps1 submission-format-trial --mode excel-numbers
```

两份对照都从 81.70 分快照生成。第一份 `runs/candidate_81_70_json_numbers/submission.xlsx` 把 52 道数组题中的 153 个纯数字字符串写成 JSON 数字，保留数组顺序、空项、带单位的文本和编号。第二份 `runs/candidate_81_70_excel_numbers/submission.xlsx` 把 356 道单值数值题的答案单元格保存为 Excel 数值。逐项回读校验等值及答题范围。两份都包含 908 行，使用 0 次百炼请求，各自以 81.70 为对照测天池总分。

用户反馈 JSON 数字版、Excel 数值版均为 **81.70** 分，两种格式改动的总分净变化均为 0。

### 81.70 分多项答案数组对照

第 345、415、479、704、903、904 题的题单标注为 `string`，其指定范围分别返回多个工具、分类、表头、列值或变量名。对照按提交说明的多结果规则，把原来的连接文本改为 JSON 数组。逐项值、位置和顺序一致，Al 列的印刷横线也按原样保留。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/array_shape_trial_81_70.json --output runs/candidate_81_70_array_shape
```

对照文件为 `runs/candidate_81_70_array_shape/submission.xlsx`，仅调整六题的多项表达，共 908 题。此处检验逗号或空格连接的多项文本与 JSON 数组口径，平台分数待测。

### 同表取值和计数口径对照

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/scope_trial_81_70.json --output runs/candidate_81_70_table_scope
```

对照只改 81、97、291、332、385、388、703、876 八题。两道日程题取有独立外框的正式任务卡片数。员工信息表的左右表头统一取任职记录区，回归表的两个字段统一取自评健康效用组。材料题按整个区间都大于阈值，合并区域题按原图实际标注计数。其余 900 个答案逐项回读校验一致。输出仍是 908 行，平台以 81.70 为对照。

用户反馈该版本得分 **81.30**，比冻结快照低 0.40 分。平台只提供总分，八题各自的影响未知。

### 81.70 分历史分歧题盲复核

从六次历史运行的分歧中抽取 36 题，包括 24 道提取题和 12 道推理题，覆盖 18 份原文件。样本排除了上一次天池对照中的八题。本轮先按题干与原图填写、封存答案，再与 81.70 分冻结快照逐项比较。复核材料保存在 `runs/offline/blind_review36_81_70/`。

22 题取值相同，8 题仅有写法差异，5 题的字段或计数范围有歧义。第 248 题按实际频率筛选，保留 6%、2% 和 5% 对应的三项。补查 10 道相近题后未新增修订。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/blind_review36_81_70_corrections.json --output runs/candidate_81_70_blind_review36
```

候选文件 `runs/candidate_81_70_blind_review36/submission.xlsx` 包含 908 题，仅改第 248 题，平台分数待测。

### 81.70 分可见标题对照

重新对照第 199、209、419 题的原图。三张图在列标题处开始，原答案填写的是根据表格内容推断的名称。按提交说明中的空值规则，将这三个答案留空。第 229 题的 `Services Performed` 位于表头内，保留原值。第 459 题本来就因原图无可见标题而留空。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/reviewed_printed_titles.json --output runs/candidate_81_70_printed_titles
```

对照文件 `runs/candidate_81_70_printed_titles/submission.xlsx` 包含 908 道题，其余 905 道答案与 81.70 分底稿一致。平台分数待测。

### 81.70 分原表轮廓对照

第 879 题的混淆矩阵，上两层表头从 `Predicted` 左边框开始。到 `Actual` 所在的第三层，表格才多出左侧一列。按原图移除一个覆盖左上表外区域的空单元格，保留完整 5 行 9 列和 14 个真实表头单元格。轮廓记录绑定原图指纹，范围检查仍要求保留边框内的空单元格。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --structure-review configs/structure_879_visible_outline.json --output runs/candidate_81_70_structure_outline
.\pj\baseline\run.ps1 answer-scope-audit --submission runs/candidate_81_70_structure_outline/submission.xlsx `
  --structure-review configs/structure_879_visible_outline.json
```

候选文件 `runs/candidate_81_70_structure_outline/submission.xlsx` 只改第 879 题，908 题格式有效，平台分数待测。

### 81.70 分题单定位提示对照

第 111 题的 `table_hint` 对应 012.jpg 页顶 `Co-Scholastic Achievement`，四条贯穿边线分出三列。底稿的 11 列来自下方 TGT 表。第 122 题的提示对应 013.jpg 空调规格框，左侧首行是 `Component & Specification`，右侧同层是第 123 题的 `Notes`。`Item No` 位于表框上方。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/table_hint_trial_81_70.json --output runs/candidate_81_70_table_hint
```

候选文件 `runs/candidate_81_70_table_hint/submission.xlsx` 仅修改第 111、122 题。配置绑定题干、定位提示和原图指纹，平台分数待测。第 199、209、419 题的题单也提供了与底稿一致的表格名称，因此留空试验的结论仍取决于平台如何处理截图上未印出的标题。

### 81.70 分并列最高值对照

排序复算新增第 54、557、667 题，横向比较时把每个数值按原表列顺序绑定到对应资产类别或模型。当前 14 项定位检查中，13 项与底稿一致。第 817 题的 15 条可见记录中，Stearalkonium Chloride 和 Guar Gum 均为 0.9658。对照按可见顺序把两项写为 JSON 数组，题单标注 `string`，平台对并列的评分口径待测。

```powershell
.\pj\baseline\run.ps1 ranking-source-audit --submission runs/baseline_81_70/submission.xlsx
.\pj\baseline\run.ps1 structure-source-recover --base runs/baseline_81_70/submission.xlsx `
  --content-review configs/ranking_tie_trial_81_70.json --output runs/candidate_81_70_ranking_tie
```

并列对照文件 `runs/candidate_81_70_ranking_tie/submission.xlsx` 仅修改第 817 题，908 题格式有效。

### 同表答案一致性检查

```powershell
.\pj\baseline\run.ps1 answer-consistency-audit --submission runs/baseline_81_70/submission.xlsx
```

从源文件内容、题干和表格提示识别重复题。对经原表核对的同义问题、数组分项、金额差额和计数合计，另按 `configs/answer_consistency.json` 中记录的关系比较。数值按十进制精确比较，空值会报告为缺少取值。报告保存到 `runs/offline/answer_consistency_audit_*.json`，包含冲突题号和计算分项。

27 项检查在 70.40 分旧版中报告 4 处冲突，包括第 247 题合计填了 602，同表两个分项为 297 和 300。81.70 分底稿与可见标题对照版均通过。81.30 分取表口径版也通过，因此这些关系适合防止局部重跑引入矛盾，天池总分仍以平台评分为准。

### 回放 74.10 分运行的原始响应

74.10 分运行从 869 道内容题中接收并采用了 227 道有效答案。修正解析器后，同一批 92 组已保存响应中有 774 道通过逐题格式校验，恢复 547 道，实际更新 154 道提交答案。现有的 227 道成功答案、39 道结构题以及仍未成功的题沿用原值。

```powershell
.\pj\baseline\run.ps1 round5-replay
```

当前回放候选位于 `runs/candidate_74_10_batch_replay/submission.xlsx`，共 908 行，平台分数待测。回放不调用百炼，并以冻结快照核对每组的题号映射。没有题号的条目和格式非法的答案保持回退。

### 第六轮补跑 95 道内容题

第六轮从回放报告选取 72 道失败题和 23 道弃答题，以回放候选为底稿。每个请求只处理一道题，保留原图、PDF 证据和与题干匹配的 OCR 片段。回复仍按每题的 `answer_format` 校验。813 道未选题逐项沿用回放候选，补跑仍失败的条目也沿用其回放答案。

```powershell
.\pj\baseline\run.ps1 round6 --limit 12 --max-requests 24
.\pj\baseline\run.ps1 round6 --max-requests 120
```

第一条是可选的运行检查。完成后，第二条会重用指纹一致的成功答案。加 `--dry-run` 可以离线预览题目和输出路径。完整补跑结果位于 `runs/round6_retry95/submission.xlsx`，以平台分数判断相对回放版的增益。

最新的 `--reviewed` 模式以 `runs/candidate_74_10_image_grid/submission.xlsx` 为底稿。从 95 道待补题中跳过已有原表修正的 94、308、373、704、896，剩余 90 道分布在 26 份文档。采用逐题原图、PDF 网格和横线文字，以及可用的 OCR 局部片段。图片网格提示只在图像哈希与审计记录一致时使用，历史提交答案不进入提示词。

```powershell
.\pj\baseline\run.ps1 round6 --reviewed --limit 12 --max-requests 24
.\pj\baseline\run.ps1 round6 --reviewed --max-requests 120
```

可选试跑从不同文档选取 12 题。正式运行先用 PDF 原文、日程、主表区域和内容复核记录核对底稿。题干、源文件指纹及答案值都一致时直接沿用。目前 74 道可沿用，其中 241 为数值缺失，459 为原图无可辨认标题。16 道进入模型队列，继续复用同指纹的成功答案。输出为 `runs/round6_retry90_reviewed/submission.xlsx`，其余 818 题逐项沿用原图复核版。`--dry-run` 输出 `source_verified_ids` 和 `model_questions`。正式报告会记录每题的核对依据。

### 从原图和 PDF 边框恢复结构题

`structure-source-recover` 核对 7 道已经确定表格及作答范围的结构题。PDF 使用矢量边框，彩色示例使用原图的边框、底色及经核对的文字。默认用回放候选作底稿，只修正了第 679、699、869 题。输出为 `runs/candidate_74_10_replay_structure/submission.xlsx`，没有新增 API 请求，平台分数待测。

加上 `--include-content-review` 会同时合并 8 道按原图或 PDF 复核的内容题。输出为 `runs/candidate_74_10_replay_reviewed/submission.xlsx`，较回放候选共更新 11 道，逐项保留其余 897 道。生成和格式校验均可离线完成。

最新离线候选 `runs/candidate_74_10_replay_field_audit/submission.xlsx` 在此基础上又修正 8 道内容题。相对回放候选更新 19 道，逐项保留 889 道。逐题来源和修改前后的值记录在同目录的 `run_report.json`，平台分数待测。

95 题补跑完成后，可将两批源表复核和结构题修正合并到补跑文件，再另存完整提交表。

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/round6_retry95/submission.xlsx --include-content-review --content-review configs/reviewed_replay_field_audit.json --output runs/round6_retry95_reviewed
```

### 核对题干要求的作答范围

```powershell
.\pj\baseline\run.ps1 answer-scope-audit
.\pj\baseline\run.ps1 answer-scope-audit --submission runs/candidate_74_10_scope_reviewed/submission.xlsx
```

本次检查 39 道结构题和 48 道明确指定数组项数的题。数组项数均符合题干要求。对仅问表头的题，范围检查使用已提交表头的行数，提示的缺格仍需对照原表确认。新生成的单题和批量答案会校验明确规定的数组项数，要求保留空值所在位置；历史回放沿用原有解析标准。

结构范围复核版位于 `runs/candidate_74_10_scope_reviewed/submission.xlsx`。按原表修正了 32、599、619、749、759，共 908 行，其余 903 道逐项保留。第 32 题依据底稿选用的期末余额表恢复前两行及第一列。第 719 题的完整表头范围仍待确认。平台分数待测。

## 第五轮：比较视觉模型，按题型扩大

题单有 653 道提取题、216 道推理题和 39 道结构题。课程说明按答对题数除以 908 计分，39 道结构题全部改善的理论上限约为 4.3 分。主线是提高提取和推理的读表准确率。

从仓库根目录运行以下两组。模型分别为 `qwen3.8-flash` 和 `qwen4-max`，每组在同一份 71.60 底稿上重跑同样的 60 题。两组使用同样的图像、问题提示、关闭思考的设置和结构流程。默认最多 132 个 HTTP 请求（含重试），重复命令会复用成功记录。命令附加 `--dry-run` 时只预览范围；模型服务由用户在百炼运行。`--scope holdout` 可只跑 20 道预留题，也可以在同名模型的 60 题运行中复用这批答案。

```powershell
.\pj\baseline\run.ps1 round5 --variant flash
.\pj\baseline\run.ps1 round5 --variant max
.\pj\baseline\run.ps1 round5-compare
```

最后一条只做本地比对。输出页将 71.60、Flash、Max 三组答案和来源保存在 `review60/reports/model_v5_sample-paired.json`，分别列出题型、dev 与预留集、两模型都成功的差异、失败和用量。参考标签是已有模型复核结果，报告中的匹配数须结合原图复核变化题；原图加入模型请求，评价标签不进入生成流程。

如果原图复查支持 Max 在提取或推理中的改善，选择对应范围扩大后再进行一次平台提交。`--scope extract` 选 653 题，`--scope thinking` 选 216 题，`--scope content` 选全部 869 道内容题（保留 39 道结构题）。扩大时同模型的样本成功结果按指纹复用。例：

```powershell
.\pj\baseline\run.ps1 round5 --variant max --scope content --dry-run
.\pj\baseline\run.ps1 round5 --variant max --scope content
```

内容题完整候选生成在 `runs/model_v5_max_content/submission.xlsx`，检查 `run_report.json` 的状态、回退和差异后再提交。增量是否保留由平台与 71.60 的成绩对比决定。若两模型都出现同一类错误，下一轮按错误类型改证据：密集表优先分列核对，计算先定位操作数，可靠的 PDF 边框用于核对行列和合并格。

### 按文档分组重跑 869 道内容题

如果要直接评估全量内容题，用以下命令。在同一份文档内每组最多 12 题，每组上传一次原图。这个设置同时启用 Max、PDF 网格和常见问法提示，平台分数检验的是整套方案。

```powershell
.\pj\baseline\run.ps1 round5 --variant max --scope content --batch-size 12 --grid-evidence --field-prompts
```

加 `--dry-run` 可离线查看选题及输出路径。869 道题来自 89 份文档，共 92 个分组。首次运行的 HTTP 请求默认上限为 115，包含重试。分组输出目录带有提示词哈希，便于保留不同提示词的历史结果。39 道结构题以及生成失败或弃答的内容题沿用 71.60 的答案。`run_report.json` 中的 `unresolved_ids` 列出待补题号，响应记录保留模型标出的页码和位置，便于回看原图。

新的分组回复用题号作为 `answers` 对象的属性名，每个属性包含本题的 `answer`。图片之后重复实际请求的题号清单。原有数组格式的归档仍按逐项 `key` 回放。92 个历史回复中的无题号问题包含整组返回 OCR、整组返回计算项和返回无键答案三种情况，回放只采用可绑定到题号的答案。新提示词使用独立输出目录，实跑的格式成功率待验证。

重复运行会复用已成功的题。需要逐题补跑时保留原命令的参数，再加 `--retry-single --max-requests 30`。补跑写入同一候选，不改变已成功的题；每次运行结束应以报告中的 `submission_check` 与 `merge_check` 核对最终提交。实际费用以百炼用量为准。

### 只有横线的 PDF 表格

`--band-evidence` 在原图旁补充横线范围内按基线排列的文字片段和横向位置。对横排或转向的表格都使用各自的阅读方向；有完整网格且同时启用 `--grid-evidence` 的文件优先使用网格。横线证据不推断单元格，不自动替换历史答案。第 604 题的表头和目标值 `1504` 具有同一列起点，旧值 `1134` 落在同列的另一行。

给上一节全量命令附加 `--band-evidence` 后，候选文件位于 `runs/model_v5_max_content_evidence_fields_bands_batch12/submission.xlsx`。如果只想比较横线证据的影响，用下面两条分别运行原图对照和新增证据，两组使用同一个模型和题目范围。

```powershell
.\pj\baseline\run.ps1 round5 --variant max --scope pdf-bands --batch-size 12
.\pj\baseline\run.ps1 round5 --variant max --scope pdf-bands --batch-size 12 --band-evidence
```

加 `--dry-run` 可离线核对范围。此范围只选择有横线文字证据但无完整网格的 PDF 内容题，覆盖量以运行报告为准。报告的 `pdf_band_documents` 记录每份源文档的证据文件。生成流程已用模拟响应验证，提分仍需平台评分。

### 图片表格的本地 OCR 坐标

`image-ocr-prepare` 用预训练 RapidOCR 在本机识别图片，不训练模型或调用百炼。图片按渲染时的方向转正，坐标按原图归一化。缓存位于 `runs/offline/image_ocr/`，与源图哈希和页码绑定。已有一致的缓存会复用，默认 baseline 环境无需安装 OCR 包。

默认推理直接读取已有的缓存。重建缓存时，从仓库根目录执行以下两条命令。

```powershell
.\pj\baseline\.venv\Scripts\python.exe -m pip install --only-binary=:all: --target .\pj\baseline\runs\offline\ocr_probe_packages rapidocr-onnxruntime==1.4.4
.\pj\baseline\run.ps1 image-ocr-prepare --package-dir runs/offline/ocr_probe_packages
```

给分组运行附加 `--ocr-evidence` 就能启用缓存。模型仍接收原图，用 OCR 位置核对旧解答易错的串行、串列和跨行内容；数字精度和异常符号需看原图。没有 OCR 证据的图片按原图流程作答。全量输出如下。

明确指向字段或行列的提取题还会附带 `ocr_anchors`，列出题干词组在原图中的候选位置。同一行名在多张表上出现时，模型应先确认表头再读交叉格。候选位置可能漏掉 OCR 未识别的词组，也可能来自其他表；它们不直接生成或替换答案。

数值提取题和明确指定行、列的文字提取题，在行标签、上方列名和交叉格都唯一可定位时，会附加 `cell_lookup` 候选。该定位支持 OCR、PDF 横线文字和可读网格。相邻的文字标签和届次可共同定位一行，例如 `Summer 27`。模型仍结合原图核对候选，尤其要注意多层表头和 OCR 小数精度。用 `cell-source-audit --submission runs/candidate_74_10_source_audited/submission.xlsx` 离线复核，52 道数值题和 15 道文字题与候选一致。

数组题按题干声明的下标逐项核对。在 PDF 横线框内，模型对比表用 Benchmark (Metric) 定位行标签和模型列，显式跳过 # Shots，并要求目标行的实际列数与题干一致。省略项或顺序差异写入 `array_review_ids`。只找到原表左右顺序时，报告把题干位置关系标为待确认。主表区域复核版有 10 道数组题得到完整位置核对，另有 3 道部分核对和 1 道原表顺序提示。`configs/reviewed_ordered_arrays.json` 记录新增的 22 道数组证据。

```powershell
.\pj\baseline\run.ps1 round5 --variant max --scope content --batch-size 12 --grid-evidence --field-prompts --band-evidence --ocr-evidence
```

输出目录带有分组提示词哈希，可附加 `--dry-run` 查看路径。`run_report.json` 列出实际使用 OCR 的文档，以及缺失或读取失败的文档。如已完成同配置的无 OCR 运行，可复用提示与证据指纹仍一致的结果。

### 用原图边线复核表格尺寸和交叉格

```powershell
.\pj\baseline\run.ps1 image-grid-audit
```

命令复用本地 OCR 缓存与同一套可选依赖中的 OpenCV 和 NumPy。两种二值化得到相符的外框与列边线时，记录列数候选。行边线与合并关系也一致时，再检查结构尺寸和可唯一定位的数值。报告位于 `runs/offline/raster_grid_audit.json`，可用 `--submission` 检查其他提交表。

本次扫描 65 份图片，17 份产生符合检测条件的网格，18 道题得到可比较的候选。整页表单、外框内有多张表等情形仍需回看主表。按原图确认第 121、799 题后，另存为 `runs/candidate_74_10_image_grid/submission.xlsx`，其余 906 道答案逐项保留，平台分数待测。

### 核对年份列和财务运算

```powershell
.\pj\baseline\run.ps1 year-cell-audit
```

按连续年份列、明确的行名和同一表格范围定位单元格，可核对直接取值、差值、跨年合计及唯一最值的年份。前后并排的财务表使用独立的行标签区间。兼容现金流量表的完整行名与常用简称，以及表内明确标注的缩写。报告记录 PDF 原文或图片 OCR 的页码、坐标和操作数。55 道可定位题目与最新候选一致。只有 PDF 原文独立验证且与底稿一致的题会在 `--reviewed` 模式下跳过模型调用。

原表复核后修正了第 196、768 题。第 196 题由同行金额和合计确认差额为 0。第 768 题按题干的减法和原表会计负号得到 23765。候选位于 `runs/candidate_74_10_year_reviewed/submission.xlsx`，其余 906 道逐项保留，平台分数待测。

### 从原表复算数值推理题

```powershell
.\pj\baseline\run.ps1 calculation-source-audit --submission runs/candidate_74_10_rank_and_changes/submission.xlsx
```

从原表复算差值、合计、平均值、乘积和计提比例。题干完全一致时，可使用按原表核验的多单元格计算规则。分组差值按题干确定两组的顺序，计提比例用两组金额的合计相除。同一单元格只能计入一次。PDF 复核绑定源文件指纹、页码、区域及列位置。行名换行时在已核验的纵向区间合并片段，再按目标列读取金额。报告记录纵向区间、原文和公式。本次复算 37 题，其中 34 题来自 PDF 原生文字，3 题来自原图 OCR，答案与当前候选一致。新增第 39、40、53、55、70、748 题。第七轮沿用底稿中经 PDF 原文复算的第 598、668 题。

### 核对排序和并列结果

```powershell
.\pj\baseline\run.ps1 ranking-source-audit --submission runs/candidate_74_10_source_audited/submission.xlsx
```

按原表指纹、页码、数据行范围和目标列取值。指定范围内的操作数必须读全，才比较极值、筛选低于阈值的行或读取胜出行的对应字段。第 219 题先比较 21 个地区的就诊次数，再读取胜出行的患病率。一共核对 11 题，其中 10 题与候选一致。第 817 题在 15 个可见数据行中找到两项并列最大值 0.9658，分别是 Stearalkonium Chloride 和 Guar Gum。单项字段的并列结果写入报告，供查看原表和决定提交口径。

### 逐格读取材料成分表

```powershell
.\pj\baseline\run.ps1 material-cell-audit --submission runs/candidate_74_10_region_reviewed/submission.xlsx
```

命令离线转正 `073.pdf`，沿矢量格边界读取 13 个牌号的 143 个单元格，分别记录主成分 Fe 和杂质 Fe。逐格读数按源文件指纹、页码和表格位置缓存，第七轮首遍会与原图一起读取。第 703 题报告列出下限和上限超过阈值的牌号，现有答案 3 超出 1 至 2 的可成立范围。第 702 题的杂质限值之和与具名杂质的最高单项限值都指向 TB8。

材料限值试验版位于 `runs/candidate_74_10_material_limits/submission.xlsx`，在 153 题修订版上只改第 702、703 题并通过 908 行格式校验。第 702 题填 TB8。第 703 题按 Zr 区间上限大于 1.5 的牌号计数，取 2。若平台要求区间下限大于 1.5，应取 1。两题采用的范围记录在 `configs/material_limits_trial.json`。

### 读取 PDF 中嵌入的图片表格

```powershell
.\pj\baseline\run.ps1 image-ocr-prepare --figure-pdfs --package-dir runs/offline/ocr_probe_packages
```

命令定位有正文文字层的 PDF 中的大幅嵌入图片，将 OCR 片段换算到原页坐标。复核时，题目指定图号或图内字段就沿图中年份列取数，图中未列的预测前值从正文读取。离线检查了 24 份 PDF，在 `066.pdf` 内识别到 1 幅符合条件的图表。图 7 复核版只修订第 630、638 题，分别采用表内三年收入和三年归母净利润合计。输出位于 `runs/candidate_74_10_figure_reviewed/submission.xlsx`。

### 批量核对结构题

```powershell
.\pj\baseline\run.ps1 structure-source-recover --base runs/candidate_74_10_figure_reviewed/submission.xlsx --check-only `
  --structure-review configs/reviewed_header_structures.json `
  --structure-review configs/reviewed_image_grid_structure.json `
  --structure-review configs/reviewed_scope_structures.json `
  --structure-review configs/reviewed_visible_ui_structures.json `
  --structure-review configs/reviewed_structure_recount.json
```

复查确认了 39 道结构题中的 37 道。第 609 题补上原表上标，第 719 题把两轮融资分别对齐到三列，第 889 题对齐编号和列名并补齐缺失表头。第 689、739 题涉及多张表，现有答案按原值保留。报告包含拟修改的位置、跨度、文本和未核对题号。将 `--check-only` 换成 `--output runs/candidate_74_10_structure_reviewed` 可在本地导出。

以主表区域复核版为底稿并加上 `--structure-review configs/reviewed_financial_header_scope.json` 后，38 道已选定表格范围的结构题与证据一致。第 689 题把第 1 页的表 1（续）和跨两页的表 2 写在同一题干里。表 1（续）为 26 行 25 列。表 2 在连续两页上的四行表头须逐层核对，表头结构相同后去重，合计 21 行 20 列。两种范围可分别用 `configs/structure_689_table1.json` 和 `configs/structure_689_table2.json` 核对。表 2 试验版 `runs/candidate_74_10_table2_scope/submission.xlsx` 只修订第 689 题，按题干中的完整 β 型合金表名选表 2。平台对这道混合指向题的范围口径待测。

跨页表头复核版 `runs/candidate_74_10_continued_table_header/submission.xlsx` 将第 689 题的表 2 恢复结果合入会计符号复核版。旧尺寸 23 行 21 列与两张表均有差异。同文件的 TB2、TB4 题也指向表 2。新提交相对 74.10 分版累计修订 157 题，908 行通过格式检查。按所选表格范围，39 道结构题全部通过原表复核。`configs/reviewed_remaining_table_fields.json` 补充 143 道原表核对记录，常规汇总覆盖 874 道，并列出尚无常规复核结论的题号。平台分数待测。

最后一批核对补充了 11 道明确取值的原表记录。当前汇总覆盖全部 908 道，其中 882 道与可核实原表记录一致，3 道无可辨认标题，23 道有题意或选表口径分歧。`configs/question_scope_reviews.json` 记录每道分歧的原图依据，汇总报告包含对应题号。使用跨页表头复核版预览 `round7 --remaining` 时，列出的 12 道都在口径分歧内。跨页表头复核版可直接作为下一次天池对照，平台成绩仍待确认。

### 排查历史运行中的答案分歧

```powershell
.\pj\baseline\run.ps1 disagreement-audit
```

命令核对六份历史运行的报告与工作簿，仅比较成功生成的内容题，避开已列入回放补跑的题。原图网格复核版上有 774 道符合比较条件，198 道出现答案差异。报告先列出与原表复核记录不一致的条目，再列出尚无原表结论的 140 道。同一模型多次给出相同答案只作为定位线索。报告在 `runs/offline/disagreement_audit.json`，可传 `--submission` 检查其他工作簿。

已用原表确认并修正 143、148、153、358、529、685，输出至 `runs/candidate_74_10_disagreement_reviewed/submission.xlsx`。这六题在第六轮补跑范围之外。新版有完整 908 行，平台分数待测。

### 第七轮复核 140 道有实质分歧的题

默认以历史分歧复核版为底稿，保留原来的 140 道分歧题范围。122 道已有原表复核结论，程序核对题干、源文件指纹及最新候选答案后直接采用。其余题先走 PDF 原文与主表核对，另有 3 道可直接确认。剩下 15 道进入模型首遍，使用整页图、PDF 行列与 OCR。需要改变答案的模型提议再用原图和高清裁剪复核，两遍一致后采用。正式评分结果以天池为准。

原表复核版位于 `runs/candidate_74_10_original_values_reviewed/submission.xlsx`。第 228 题的两个 non-user 字段按人数取值，患病率与地区数照录。第 260 题保留表中实际使用的中英两种语言。其余 906 道逐项保留。`configs/reviewed_round7_original_values.json` 记录该批 28 道核对依据。

表头与范围复核版 `runs/candidate_74_10_header_scope_reviewed/submission.xlsx` 在其上修正第 298、739 题。第 298 题保留原表法律依据列表头。第 739 题沿用第 1 页资产负债表，表头首列为空，两列日期各占一格，正文带标题共 37 个逻辑行。本批核对依据在 `configs/reviewed_round7_table_scope.json` 和 `configs/reviewed_financial_header_scope.json`。

```powershell
.\pj\baseline\run.ps1 round7 --limit 16 --max-requests 48
.\pj\baseline\run.ps1 round7 --max-requests 420
```

试跑从 16 份不同文档取题。请求上限覆盖两遍作答、定位和重试。正式运行会复用匹配的成功记录，已完成的复核在续跑时可以从缓存恢复。两条命令都可附加 `--dry-run` 查看选题和输出。试跑和正式输出分别位于 `runs/round7_disagreements140_sample16/submission.xlsx` 和 `runs/round7_disagreements140/submission.xlsx`。使用 `--base` 指定其他已完成的提交表时，输出目录以底稿哈希区分。提交表旁的 `run_report.json` 记录两个答案、复核区域和采用决定。

用 `--remaining` 可以直接从 153 题主表区域修订版出发，同时检查历史回放失败题和分歧题。当前 243 道候选经原表记录、年份单元格、计算和日程表核对后，有 13 道进入模型队列。第 108、301、489、580 题已按原表核对，依据在 `configs/reviewed_shortlist_values.json`。报告另列原表无值的 199、209、419 三道标题题。先查看 `--dry-run`，再用实际命令运行。

```powershell
.\pj\baseline\run.ps1 round7 --remaining --dry-run
.\pj\baseline\run.ps1 round7 --remaining --workers 2 --max-requests 39
```

可加 `--limit 8 --max-requests 24` 试跑。正式队列当前输出 `runs/round7_remaining13_6cc23d36_ab1b5dc5/submission.xlsx`。只采用原页首遍作答和局部原图复核一致的变化，按同一底稿导出完整 908 行。输出目录包含底稿和队列指纹，证据变化时先预览实际路径。

### 合并正式补跑结果

先完成 `round6 --reviewed` 和使用默认底稿的 `round7` 正式运行，再从仓库根目录执行以下命令。

```powershell
.\pj\baseline\run.ps1 combine-rounds
```

提交文件位于 `runs/combined_reviewed/submission.xlsx`。合并以 `runs/candidate_74_10_source_audited/submission.xlsx` 为底稿，逐题核对两轮的工作簿和运行记录，保留底稿较新或仍未解决的答案。`run_report.json` 记录每道改动及来源。加 `--dry-run` 可以查询进度和预览改动数量。合并全程离线。

### 汇总已有原表复核记录

```powershell
.\pj\baseline\run.ps1 source-review-audit --submission runs/candidate_74_10_source_audited/submission.xlsx `
  --reference runs/baseline_74_10/submission.xlsx
```

程序核对 31 道历史复核记录、`configs/reviewed_*.json` 和已核对的主表区域，记录题干和源文件指纹。报告区分内容差异、兼容字符及空格等样式差异、原表缺值和多份记录冲突。最新候选恢复第 387 题的完整行名 `Income: $80 K and +`。`configs/reviewed_text_cells.json` 补充了 16 道文字提取题的证据，包括从第 613 题的 PDF 渲染图确认的 `1388 (+6)`。在证据覆盖的 336 题中，最新候选 333 题一致，其中 8 道有样式差异。74.10 分版有 183 题一致。两版都有 3 道无可见标题的题填写了概括性标题，评分口径待测。复核题集包含据此修订过的题，统计只衡量现有证据的一致性。

财务 PDF 复核支持按矢量网格的完整表头路径和指定行条件取值、计数或比较极值。第 34、46、62 题还把同列明细相加，分别核对坏账准备两类合计、单项计提合计和本期租赁负债利息合计。新增 20 道网格核对和 10 道原页复核，均与材料限值试验版一致。规则位于 `configs/reviewed_financial_grid.json`，扫描件取值与运算依据位于 `configs/reviewed_financial_checks.json`。

PDF 横线表按页码、区域、原表表头和列坐标取值，支持分组重复的 DS、Before 和 After 列，并记录参与计算的原表单元格。第 568 题从三个指定模型的 BrowseComp 列值复算到 `82.80`。第 587 题只比较 Everyday Writing 的五个子类，排除组名和小计。`configs/reviewed_pdf_band_values.json` 与 `configs/reviewed_pdf_and_image_checks.json` 合计新增覆盖 100 道。本次材料限值试验版共覆盖 567 题，其中 564 题与原表复核记录一致，另外 3 道标题题在原图无可辨认标题。第 817 题的 Resistance index 有两个可见并列最大值 `0.9658`，题单指定单个字符串，候选沿用原表中先出现的 `Stearalkonium Chloride`。材料限值试验版仍是原来的 155 题修订工作簿，平台分数待测。

会计符号复核版位于 `runs/candidate_74_10_signed_expenses/submission.xlsx`。原图三项经营费用分别显示 `(300)`、`(250)` 和 `(150)`，合计行显示 `(700)`。第 737 题采用原表带符号金额 `-700`。程序按已核验的 OCR 行列坐标复算，要求结果与原表合计行一致。相对 74.10 分版共修订 156 题，提交格式通过检查。`configs/reviewed_original_table_fields.json` 新增 164 道原表核对记录，现有证据覆盖 731 题，728 道与候选一致，另外 3 道原图无可辨认标题。天池分数待测。

在命令后加 `--output runs/candidate_74_10_source_only_comparison` 可生成评分对照表。程序以 `--reference` 为底稿，仅采用候选答案与原表复核一致且参考版存在内容差异的题。导出的 `submission.xlsx` 含完整 908 题，应用了 150 处修订，其他 758 道逐项沿用 74.10 分版。此对照可单独测量已有原表修订的效果。报关单相关题按下方逐项商品明细表为主表。

排名与变动字段复核版位于 `runs/candidate_74_10_rank_and_changes/submission.xlsx`。在 150 题对照版上调整第 22、314 题。第 22 题列出本年增减变动金额行的四个非空字段，包括股东权益合计。第 314 题按 11 条记录的分数定位第一名。第 769 题按跨表橙色连线保留数值 `181210`。复核依据在 `configs/reviewed_rank_and_changes.json`。相对 74.10 分版共改 152 题，提交格式通过检查，平台分数待测。

季度复核版相对财务复核版只修正第 249 题。题干中的 2027 年按笔误处理，读取原图唯一一组四个季度的 2017 年 Wrong Dose 行，同时保留第三、第四季度两个空值。平台对年份笔误的评分口径待确认。

### 多表页面的主表范围

`image-grid-audit` 核对 28 份原图的主表区域，按实际页码、源图指纹及局部列边界验证。一张报关单的表头带按扫描角度倾斜。表单和嵌套表可以只复核局部列数，通常由各列的 OCR 片段支持。配置要求稳定网格时，须在该页找到唯一匹配的边界，空白或 OCR 漏读的窄列也计入。表头拆成多行时，按原图顺序将同一复核区域中的文字合并，再核对完整名称。第 181、441、451、471 题按水流数据列、用车首行字段和值、简历基本资料数据列、服装尺码表分别计数，结果为 3、6、8、6。第六轮额外沿用第 192、212、252、392 题，第七轮沿用第 181、481、482、483、492、493 题。

主表区域复核版位于 `runs/candidate_74_10_scoped_fields/submission.xlsx`。第 111 题按第 112、113 题的 Course of Study 和 Remarks 选定 TGT 表，将 10 改为 11，计入 OCR 漏掉的窄序号列。顶部 Co-Scholastic 表独立计为三列。第 385、388 题同时存在两组回归结果，题干中的模型组指向仍有歧义，沿用旧值。对照排名与变动字段版只改第 111 题，相对 74.10 分版共改 153 题。原表依据在 `configs/reviewed_scoped_fields.json`。

图片表格已接入按多级表头读取和汇总的同一套核对。图片指纹、页码、网格框、逻辑行和合并关系须匹配。第 786、787、806、807、886 题从目标格复算；缺少 OCR 的数据格不能作为空值或零参与。新增 23 道稳定网格核对和 35 道原图复核，分别记录在 `configs/reviewed_raster_queries.json` 和 `configs/reviewed_image_calculations.json`。第 876 题题干写有两个 `RowSpan="3"` 区域，原图仅有一个，材料限值试验版按题干保留 6，评分口径待测。

当原表同时提供分列边界和边缘表头区域时，程序分别核对两类证据。合并表头可以覆盖两端，边缘字段须与所选主表区一致。按该规则修订 152、472、473，并按 Leads Set 对应行组修订 156。第 721–724 题保留美元符号，统一去掉金额的千分位。八题的来源和取值记录在 `configs/reviewed_table_edges_and_amounts.json`。

区域复核版更新 171、172、173、484、870，共 908 行，其余 903 道逐项保留。171–173 题统一使用 ART. 03 下方年度消费表。484 题的斜线按二维码或图标理解，左上方海关图标可见。870 题按第一行的绿色内容区作答，两个合并内容格文本相同。平台分数待测。

### 网点扫描、竖排表头和小号单元格

```powershell
.\pj\baseline\run.ps1 image-ocr-prepare --region-config configs/ocr_refinements.json --package-dir runs/offline/ocr_probe_packages
```

网点成绩单去网纹后读出 11 个分数。竖排轴标签转正识别后映射回原图坐标，热力图由此可定位 6 道单值提取题。漏识别的小单元格可按原图坐标放大补扫，第 892 题对应的黄色格补读出 `500000`。增强缓存保存在 `runs/offline/image_ocr/refined/`，原缓存可独立读取。候选 `runs/candidate_74_10_visible_rows_reviewed/submission.xlsx` 另按原图修正第 809、819 题的可见总行数，并补上第 809 题的 `Last update` 列。沿用原先的表头层级范围，其余 906 道答案逐项保留。

### 核对图像提取答案与原文

```powershell
.\pj\baseline\run.ps1 literal-source-audit --submission runs/candidate_74_10_visible_rows_reviewed/submission.xlsx
```

按图像 OCR 缓存定位标题和明确字段问题的单值答案，报告记录源图哈希、候选位置和需要回看原图的题号。字面命中只能说明该文本或数字存在于 OCR 结果中，正确性仍需核对行列，漏识别和合理改写也会进入复核队列。

`ocr_refinements.json` 中的 `numeric_crops` 指定单格区域和小数位数。局部 OCR 的两个缩放结果一致后，将复读数值用于行列定位。若原 OCR 已有合法数值，也须同值。混淆的千分位符号按三位分组处理，保留小数位数和正负号。048.jpg 的 8 个余额和 057.jpg 的 3 个奖金数值通过复读。第 464–468、547 题的证据已纳入汇总核查。

`reviewed_cells` 将原图确认的文字用于增强缓存。源图指纹、局部坐标和原 OCR 字符串都须匹配，区域内只允许有一个匹配文本框。088.png 中第 855 题所用单元格由 `10ctober` 校正为 `1 October`。

第 199、209、419 题的原图直接从表头开始。按可见标题的口径，把原答案中的主题概括改为空字符串。独立提交候选为 `runs/candidate_74_10_printed_titles_reviewed/submission.xlsx`，只改变这三题。平台对无标题问题的评分口径待确认。

### 日程表的时段、活动和颜色

`010.png` 与 `056.png` 指纹一致，共用日程坐标和 OCR。复核版 `runs/candidate_74_10_schedule_end_reviewed/submission.xlsx` 按 Day 6 的「营地结束」标记，将第 71 题的最后一个活动修正为「家长结营交接」。第 80 题读取 22:00 的日常安排，第 538 题的最后时刻仍取 22:00。日程审计还核对两个活动是否出现及整行的时刻和标签，共匹配两份题单中的 32 道题。

```powershell
.\pj\baseline\run.ps1 schedule-source-audit --submission runs/candidate_74_10_financial_reviewed/submission.xlsx
```

题单中两份日程图的 SHA-256 相同。程序使用同一份原图布局，把 OCR 片段归入日期列和时段，再从原始像素读取标签底色。当前可核对 38 道相关题中的 29 道，结果均与财务复核版一致。第六轮会沿用其中 11 道已对上原图的待补题。报告记录原图、布局和 OCR 的指纹及支持答案的位置。

### 交叉格复核

```powershell
.\pj\baseline\run.ps1 cell-source-audit --submission runs/candidate_74_10_financial_reviewed/submission.xlsx
```

以题干指定的行和列定位交叉格，识别相邻的分组表头和子列，并保留会计括号或百分号的原始读数。报告列出候选位置、工作簿值和历史答案一致次数，可回到原页复核。此次可定位题目从 37 道增加到 42 道。第 725 题正确定位为 `Total` 行和 `Round 2 Shares` 列，值为 888889。原表复核另修正第 528、542 题，其余 906 道逐项保留。

显式数组题使用字段索引传递可定位的交叉格，整行线索保留原表从左到右的读数和符号。已为 5 道题定位 16 个数组项。数组复核版修正第 238 题缺失字段的空位和第 242 题行内百分号，其余 906 道逐项保留。

坏账准备数组沿合并表头确定期间和金额列，再用两项一级分类之和对照合计行。期初表支持跨页查合计。第 35、38 题去除重复计入的「其中」明细，输出至 `runs/candidate_74_10_financial_reviewed/submission.xlsx`。其余 906 道答案逐项保留，平台分数待测。

### 表头结构复核

原表复核修正第 629、649、659、709、729、779、789、899 题。复核记录位于 `configs/reviewed_header_structures.json`，提交候选位于 `runs/candidate_74_10_header_reviewed/submission.xlsx`。第 779 题按外层学校表作答，第 789 题以第 7 页完整黑框为范围。其余 900 道答案逐项保留。启用 `--pdf-bands` 的结构题会在分析及恢复阶段附上可用的 PDF 横线内文字和原图，证据变化会更新答案缓存指纹。

### 扫描 PDF 复核

分页 OCR 仅为缺少文字层的扫描页生成坐标，保留原 PDF 页码。第七轮首遍自动读取现有缓存。后续准备数据时，可从基线目录运行以下命令生成或更新扫描页缓存。

```powershell
.\run.ps1 image-ocr-prepare --scan-pdfs --package-dir runs/offline/ocr_probe_packages
```

缓存工作量与题目覆盖见 `runs/offline/image_ocr/pdf_report.json`。按原表确认的第 7、18 题已合并到 `runs/candidate_74_10_scan_reviewed/submission.xlsx`。底稿其余 906 题逐项保留，平台分数待测。

### 核对全量结果与原图复核答案

`runs/candidate_71_60_evidence31/submission.xlsx` 是已存在的离线候选，相对 71.60 分版有 31 道按原图复核的修改。百炼全量运行结束后，可以用以下命令核对它是否保留这些修正。命令检查运行记录与工作簿一致，报告仅覆盖这 31 道题。

```powershell
.\pj\baseline\run.ps1 round5-audit --run runs/model_v5_max_content_evidence_fields_bands_ocr_batch12
```

如需把分歧的 31 题复核项应用到全量候选，给同一条命令加 `--output runs/model_v5_max_content_source_review/submission.xlsx`，使用另存的候选做评测。全量原始结果和已有提交表保留供对照。也可以用 `--submission` 直接检查已有工作簿。31 题对照是在看到旧答案后选出的，平台提分仍以正式测评为准。

### 原图与 PDF 网格、常见问法的专项提示

`pdf-grid-audit` 只读源 PDF，检查矢量边框能否组成完整网格。24 份题目 PDF 中有 8 份通过网格检查，涉及 90 道题（44 提取、37 推理、9 结构）。其中 5 份还能提供可读的单元格文本。90 是文档覆盖范围，部分问题指向网格外的字段或多个表格，仍需根据原图作答。

启用 `--grid-evidence` 后，识别到的网格会附页码、原页位置、转正角度、整表行列和合并范围。文字乱码时只提供几何。第 699 题原表边框恢复为 18 行 20 列，包含 1 行横跨整表的脚注。没有网格的文件走原图流程。原图始终随证据传入，模型仍需确认是哪张表。

`--scope visual-fields --field-prompts` 选中 197 道反复出现的问法，分别加入语言、列数、左右表头和标题的核对提示。对照报告也按这些问法分组，便于判断是否应改模型或改读表提示。

```powershell
.\pj\baseline\run.ps1 pdf-grid-audit
.\pj\baseline\run.ps1 round5 --variant max --scope pdf-grid --grid-evidence --dry-run
.\pj\baseline\run.ps1 round5 --variant max --scope visual-fields --field-prompts --dry-run
```

这三条都可离线运行。两种证据设置各有输出目录，同一题是否可复用答案由实际提示和网格内容决定。先完成默认的两模型对照，再按错误类别决定是否去掉 `--dry-run`。网格和专项提示的接入已通过离线模拟和回归测试，暂无真实 API 对照或平台成绩。

已离线复核 44 道主表列数题和旧运行中的典型分歧，见 `runs/offline/source_review_findings.md`。`pdf-row-audit` 对 44 道明确点出行名的 PDF 数值提取题检查答案是否出现在该行，找到了第 604 题的串行错误。它不依据同行有值就判对，也不自动选择目标列。

`runs/candidate_71_60_evidence8/submission.xlsx` 是基于 71.60 的额外候选。对原图复核后采用了 6 道保存的千问答案，另外用 PDF 网格修正第 699 题千问表头的整表行数，并用像素连通区域统计第 859 题的红色方块。最终仅改 8 题，900 题与 71.60 完全相同。该候选未调用新的模型 API，暂无平台评分。

## 2026-11-18：离线审阅和按题型合并候选

`runs/candidate_71_30_reviewed5/submission.xlsx` 已获得用户反馈的 **71.60** 分。逐题核验后，仅保留126、247、278、647、687这5道有原图支持的修改，其余903题逐字不变。908行、905非空，空白仍为241、459、869。该目录的`review_manifest.json`记录选择理由与来源，`verification.json`记录导出后逐项校验。这是查看预测后选择的修订，普遍效果需配对实验和平台验证。

原按题型实验候选保留在 `runs/candidate_71_30_thinking_dev/submission.xlsx`。它只复用已完成思考实验中的12道推理题答案，所有提取题、结构题及未运行的推理题均保留71.30原值，不按题号挑选表现好的结果。实际改变7题：108、126、188、247、278、647、687；另外901题逐字不变。共908行、905非空、3空白（241、459、869），没有新增API请求，尚无平台分数。

对三组实验相对71.30发生变化的15题进行了原图复核。候选7个变化中，126、247、278、647、687有改善，108的学院名称识别退步，188题干的表号与图片不匹配，结论不确定。这是模型复核结论，不是人工或官方标准。247、647在普通对照版也已改善，不能单独归因于思考模式。

296题需要区分比较基准：71.30原答案取的是第一条义务；普通对照版找到了第二条且原文正确；裁剪/思考版找对条目但将`za`写成`pre`。本候选遵守提取题保持不变，因此并未修好296。

审阅记录：`review60/audit_20261118/answer_audit.json`（原图与四版答案、逐题判断）、`label_changes.json`（标签修订前后）、`structure_checks.json`（结构证据检查）、`inputs.json`（72个源文件指纹）。候选目录有`changes.json`、`run_report.json`和便于阅读的`review_summary.txt`。

修订参考另存为`review60/labels.astra6.reviewed.json`，原Astra标签不变。仅修订dev中的108、126、278、384、527、580、687：移除参考答案里的解释、修正空值及明显的表达格式，并将580的整行标签范围歧义排除比较。20题holdout标签逐项保持不变。修订是在看到预测后完成的，不能用于宣称无偏准确率或平台得分。

`review-score`默认仍是原严格比较。可选`--comparison values`只将JSON数组中的数值字符串与同值数字视为等价，并使用标签明确列出的同义答案。它保留数组顺序、重复值、空值、前导零编号和结构跨度，不做模糊匹配，不改变提交答案。该模式的报告名包含标签哈希，与原报告分开。

以下命令从仓库根目录执行，均为离线检查：

```powershell
.\pj\baseline\run.ps1 validate --submission runs/candidate_71_30_thinking_dev/submission.xlsx
.\pj\baseline\run.ps1 review-score --labels review60/labels.astra6.reviewed.json --allow-model-labels --comparison values --run runs/candidate_71_30_thinking_dev
.\pj\baseline\run.ps1 structure-check --run runs/review60_thinking_dev --evidence review60/audit_20261118/structure_evidence.json
```

结构检查绑定原始文档哈希及原题，未核验的题不会被判为通过。699的原图证据为4层表头、13条数据、1条表内脚注，共18行20列；思考版17行被拒绝，裁剪版的错误空占位格也会被指出。689同时指定不同网格的表，889主表与下方参考表范围有歧义，均标记为未解决；829通过。此检查只覆盖本次核验的4道结构题，不能推及全部39题。

后续结构生成提示已明确“表内脚注计入整表”“不能混合不同表”“不能把合并覆盖位置拆成空格”。提示修改更新了结构缓存指纹；本轮没有调用API验证新的结构生成效果，也没有把结构答案写入候选。

## 第四轮：60题人工核验、裁剪转正、独立思考模式

本轮围绕小规模对照实验，不自动全量重跑908题。71.30快照和原始数据保持不变；所有实验均以该快照合并为完整908行提交，未选题及生成失败题保留原答案。默认只运行40道调试题，其余868题不变；`--split holdout`运行20道保留验证题，其余888题不变；`--split all`选择60题，其余848题不变。

### 人工核验集

已准备 `review60/review.html`，用本机浏览器打开即可。它包含36道提取、18道推理、6道结构题，覆盖23份PDF和37张图片；共60份文档，每份选1题。调试集40题（24/12/4），保留验证集20题（12/6/2），同一文档和检测到完全相同页面的文档不跨组。采样只参考题型、答案格式、文档及版面特征，不参考预测答案或平台得分。这是偏重覆盖的诊断集，不代表全量题目的无偏准确率估计。

```powershell
# 从仓库根目录执行。直接打开人工核验页面。
Start-Process .\pj\baseline\review60\review.html
# 如需重新生成页面或页面缓存：不会覆盖已经导出的人工标注。
.\pj\baseline\run.ps1 review-prepare
```

先根据原图填写答案、来源位置，将状态改为“已核验”；无法判定的题选“存在歧义”。参考答案默认全空，不显示模型预测，程序不会自动生成所谓的人工标准答案。页面中的确认空答案与尚未核验分开处理。

填写内容暂存在浏览器内，**请点击“导出人工标注 JSON”备份**，将下载文件另存为 `pj/baseline/review60/labels.json`。本地评分只读取此导出文件，不读取浏览器临时存储。可导入旧标注继续填写，导入时验证题集标识和重复题号。标注只用于评价，不会进入模型提示词。

### 使用 Astra 生成的模型参考答案

按用户要求，另由 GPT-6 Astra 独立查看60题原图生成机器参考标签，保存为 `review60/labels.astra6.json`，不会覆盖 `labels.json` 或71.30分提交。生成时不读取已有预测结果；每题记录答案、页/表/行列证据、生成模型、模型自评置信度和歧义说明。它不是官方答案或人工标准答案，模型自评置信度也不等同于正确概率。

本版已完成60题，54题为机器参考，6题歧义：10、22、188、441、689、889，均保留候选答案和原因。默认dev40题中有35题参与机器一致性比较；holdout20题中有19题参与。60个题号及顺序、数字/数组/结构格式均已核验，不含人工confirmed标签。

可直接打开预填页面 `review60/review.model.html` 查看，无需逐题手写JSON。`model_generated`表示机器建议，`ambiguous`表示口径不确定并排除比较；只有人工主动选择“已核验”才成为`confirmed`。预填页面使用独立浏览器暂存空间，导入、编辑、导出仍保留模型来源。

```powershell
Start-Process .\pj\baseline\review60\review.model.html
# 仅在需要重建预填页面时执行：
.\pj\baseline\run.ps1 review-prepare --model-labels review60/labels.astra6.json
```

模型实验跑完后，可跳过人工标注直接比较：

```powershell
.\pj\baseline\run.ps1 review-score --labels review60/labels.astra6.json --allow-model-labels --run runs/review60_crop_dev --reference runs/review60_control_dev/submission.xlsx
.\pj\baseline\run.ps1 review-score --labels review60/labels.astra6.json --allow-model-labels --run runs/review60_thinking_dev --reference runs/review60_control_dev/submission.xlsx
```

默认仍只评价dev；holdout需显式选择。开启`--allow-model-labels`后输出`metric: reference_agreement_not_accuracy`，报告`before_matches`/`after_matches`、`before_agreement_pct`/`after_agreement_pct`及匹配变化题号，而不把机器一致率叫作正确率；记录实际使用的机器/人工标签数量及标签文件校验值。歧义题始终排除，报告分母只包括本次实际参与的参考题。未加此选项时机器标签不计分。模型对照报告另存为`*-model-reference.json`，不覆盖人工核验报告。最终方案仍以平台评分验证。

### 四种独立模式

| variant | 裁剪转正 | 思考模式 | 用途 |
| --- | --- | --- | --- |
| `control` | 关闭 | 关闭 | 相同题集重新运行的对照 |
| `crop` | 开启 | 关闭 | 单独评估图像处理 |
| `thinking` | 关闭 | 开启 | 单独评估思考模式 |
| `crop-thinking` | 开启 | 开启 | 两项各自验证后再测试组合 |

四种模式均保持 `qwen3.8-flash`，关闭整份PDF逐词坐标输入；结构题统一使用 `planned_v2`。默认40题和20题不会混用答案缓存。开启思考时默认 `thinking_budget=4096`，可通过 `--thinking-budget`调整；这不是输出字数上限。正式回答、修复和结构识别阶段都使用该模式，表格定位始终关闭思考，方便复用同一定位结果。`control` 是新运行的对照，不等于已经评分的71.30答案。

### 先运行6题，再运行40题对照

以下命令从仓库根目录执行。预检查不读密钥、不调用API、不写运行目录：

```powershell
.\pj\baseline\run.ps1 round4 --variant crop --limit 6 --dry-run
.\pj\baseline\run.ps1 round4 --variant crop --limit 6 --workers 1 --max-requests 40
```

6题按元数据覆盖3种题型，并优先包含旋转和多页案例。应看到 `selected_questions: 6`、`crop: true`、`enable_thinking: false`（后两项在预检查中）；真实运行全部成功时 `statuses: {"ok":6}`，`merge_check.preserved_questions: 902`。

检查 `runs/review60_crop_dev_n6/run_report.json` 中的 `results[].crop`；每题包含原页码、定位框、顺时针转正角度和裁剪图片绝对路径。`crops/`保存局部图，`view_plans/`保存对应信息，`localization_responses/`保存定位原始响应。重点人工查看是否完整保留表头、单位、候选行和续表。定位格式合法并不保证定位语义正确。

```powershell
# 三项分别运行，便于区分收益；都只选择同一40题。
.\pj\baseline\run.ps1 round4 --variant control --split dev --workers 2 --max-requests 300
.\pj\baseline\run.ps1 round4 --variant crop --split dev --workers 2 --max-requests 300
.\pj\baseline\run.ps1 round4 --variant thinking --split dev --thinking-budget 4096 --workers 2 --max-requests 300
```

对应输出目录分别为 `runs/review60_control_dev/`、`runs/review60_crop_dev/`、`runs/review60_thinking_dev/`。每个目录的 `submission.xlsx`均为完整908行。单纯提取/推理正常需要1次作答请求；结构题正常2次；裁剪额外需要1次定位，非法定位最多再定位1次，常规修复与HTTP重试另计。思考模式增加token和耗时。300是进程实际HTTP请求上限，不是预期调用量。

同模式40题正式运行会复用默认同模式6题试跑的成功答案；不同模式不会混用答案。重复原命令可续跑，只有主动重新生成时才加 `--refresh`。默认共享 `review60/crop_cache/` 中与题目、原始文档、页面和定位提示词匹配的定位；组合模式因此可复用裁剪模式的定位。失败题保留71.30答案并如实记录 `failed`。

### 用人工标注比较结果

完成相应题目的标注并导出后执行：

```powershell
# 对照运行与71.30历史答案比较。
.\pj\baseline\run.ps1 review-score --labels review60/labels.json --run runs/review60_control_dev
# 单项实验与同范围新对照比较，避免混入重新生成本身的变化。
.\pj\baseline\run.ps1 review-score --labels review60/labels.json --run runs/review60_crop_dev --reference runs/review60_control_dev/submission.xlsx
.\pj\baseline\run.ps1 review-score --labels review60/labels.json --run runs/review60_thinking_dev --reference runs/review60_control_dev/submission.xlsx
```

只统计当前运行范围内、指定分组中“已核验”的题目，默认只统计dev；歧义和未标注题不视为错误。输出 `evaluated`、`before_correct`、`after_correct`、`gained_ids`、`regressed_ids`、分题型结果和消耗量，并保存到 `review60/reports/`。如果未标注则 `evaluated=0`，不能据此判断准确率。失败时沿用基准答案的题会单独计数并显示来源。

本地比较规则：字符串仅去首尾空白；数字按Decimal比较；JSON忽略对象键顺序，数组保持顺序，结构单元格按行列排序后比较。此规则透明但**不保证与平台隐藏评分器完全一致**。人工标注有格式错误时停止，不偷偷修正参考答案。

调试后固定方案，再用 `--split holdout`运行20题保留验证；比较时 `review-score`也需加 `--split holdout`，并提供相同范围的control作为对照。例如确定要验证crop时：

```powershell
.\pj\baseline\run.ps1 round4 --variant control --split holdout --workers 2 --max-requests 150
.\pj\baseline\run.ps1 round4 --variant crop --split holdout --workers 2 --max-requests 150
.\pj\baseline\run.ps1 review-score --labels review60/labels.json --run runs/review60_crop_holdout --reference runs/review60_control_holdout/submission.xlsx --split holdout
```

若需要一次覆盖60题，可用 `round4 --variant crop --split all`；会尝试复用该模式默认dev运行的成功记录（没有则尝试dev的6题试跑）。它仍只修改核验集内题目，其余848题保持71.30原答案，不自动推广到908题。

### 裁剪实现与验证范围

先用原始整页定位，位置按整页宽高各归一化到1000，并显式输出0/90/180/270度顺时针转正角度；不依赖PDF页面的rotation属性判断局部文字方向。保留全部原页图，再追加最多6个裁剪区域。PDF从原文件按300DPI重新渲染目标区域；图片从原图裁剪，不通过插值宣称恢复新细节。裁剪边缘增加1.5%页幅留白，最长边默认3200像素，并记录完整来源。只问页数等整体问题可显式走原页模式，附图不计入文档页数。

52项Python回归测试、13项一般页面脚本交互检查及5项模型预填检查通过。离线检查使用真实60题文档、模拟响应并阻断网络，验证完整908行、848题逐项不变、6题缓存复用、60题续跑复用和不同模式答案隔离；人工标注评估也使用临时模拟标签测试。315个既有快照文件校验值仍一致。不会产生可误用于提交的模拟答案文件。真实定位效果、模型回答正确率及分数仍需实际运行后核验。

```powershell
.\pj\baseline\run.ps1 test
.\pj\baseline\.venv\Scripts\python.exe .\pj\baseline\offline_round4_check.py
```

页面脚本已做离线交互检查；当前内置浏览器限制本地file页面访问，因此未完成实际浏览器截图检查。

## 第三轮：保留 71.30 分版本，PDF 原生文字与坐标辅助作答

用户反馈第二轮平台总分 **71.30**。对应 `runs/structure_v2_failed13/` 的提交、运行报告、原始响应和修改前源码已冻结到 `runs/baseline_71_30/`，97 个文件附校验值，不含密钥。冻结提交仍为 908 行、905 题非空，空题是 241、459、869。

本轮固定选择有原生文字的 **21 份 PDF 中的 198 道题（122 道提取、76 道推理）**。所有结构题和其他文档的题目均保留 71.30 分版本，正式实验合计 **710 题不变**。题单、数据修正和这 21 份 PDF 的校验值也已记录；输入被改写时停止，避免筛选范围悄悄变化。

### 先试跑少量题

以下命令均从**仓库根目录**运行。先预检查，不读密钥、不调用 API、不写运行目录：

```powershell
.\pj\baseline\run.ps1 round3-smoke --dry-run
```

应看到 `selected_questions: 6`、`preserved_questions: 902`、`pdf_text: true`、`reported_score: 71.3`、`api_requests_this_run: 0`。默认选中 **2、28、42、57、62、557**，覆盖提取/推理的文本、数字、数组等 6 种题型与格式组合，来自 5 份 PDF。选择只依赖题目元数据，不依赖答案。

```powershell
.\pj\baseline\run.ps1 round3-smoke
.\pj\baseline\run.ps1 validate --submission runs/pdf_native_v1_smoke/submission.xlsx
```

默认单并发、最多 40 个实际 HTTP 请求。查看 `runs/pdf_native_v1_smoke/run_report.json`、`changes.json` 和合并后的 `submission.xlsx`；成功时状态为 `{"ok":6}`，其余 902 题不变。

如需其他试跑数量，使用 `round3-smoke --limit N`。已有目录的题目集合不能改变，改数量时请同时换输出目录，例如：

```powershell
.\pj\baseline\run.ps1 round3-smoke --limit 10 --output-dir runs/pdf_native_v1_smoke10
```

### 正式重跑 198 题

```powershell
.\pj\baseline\run.ps1 round3 --dry-run
.\pj\baseline\run.ps1 round3 --workers 2 --max-requests 800
.\pj\baseline\run.ps1 validate --submission runs/pdf_native_v1/submission.xlsx
```

正式预检查应看到 `selected_questions: 198`、`preserved_questions: 710`、`selected_documents: 21` 和 `pdf_text: true`。

正式结果保存为 `pj/baseline/runs/pdf_native_v1/submission.xlsx`，以冻结的 71.30 分提交为合并底稿。选中题生成失败或弃答时继续保留该题旧答案。**本轮没有包含原来的 3 道空题，因此非空数仍应为 905；必须结合 `statuses` 判断新流程成功数量。**

若全部成功，摘要应包含：

```json
{
  "total_questions": 908,
  "selected_questions": 198,
  "statuses": {"ok": 198},
  "submission_check": {"rows": 908, "nonempty": 905, "blank": 3, "format_valid": true},
  "merge_check": {"unselected_unchanged": true, "preserved_questions": 710}
}
```

正式实验自动尝试复用默认 `runs/pdf_native_v1_smoke/` 内的成功答案。若默认 6 题都成功，且模型、服务地址、图像参数、提示词及文字证据相同，应看到 `cached_questions: 6`，正常情况下正式阶段只需为剩余 192 题请求模型。并发数和请求预算不影响缓存。自定义试跑目录不会自动复用；参数或版本变化会重新请求，不强行沿用旧结果。

每题通常 1 次请求，失败后有 1 次常规修复，支持的题型再有 1 次替代输出恢复；每次 HTTP 失败最多重试 1 次。800 为整个进程的实际 HTTP 请求上限，不是保证消耗量。中断后重复正式命令可续跑，不加 `--refresh`；该参数会忽略本地和试跑缓存。

### 原生文字如何使用

- 保留原有全部页面图片，额外输入原生文字、原文页码和文字边界坐标，不进行 OCR 或本地训练。
- 坐标匹配旋转后的页面图像，以左上角为原点，页面宽高各归一化为 1000；文字范围不是单元格边界，也不把文字提取顺序当作表格行列。
- 原生文字只是辅助信息。提示模型结合原图确认表头、年份、单位和负号，遇到字体编码或隐藏文本冲突时回看原图；无原生文字的页面仍保留图像。
- 正常生成、修复和替代输出恢复均携带相同证据；原有十进制表达式重算继续生效。
- 每份 PDF 的完整文字证据保存在运行目录 `native_text/`，`run_report.json` 的 `native_documents` 给出对应文件、页数、文字项数量和证据校验值。
- 不静默截断文字证据；单文档证据超限时该文档题目标记失败并保留基准答案。

`round3` 锁定 198 题、PDF 文字模式和 71.30 分合并来源；任意范围实验可使用通用 `run --ids ... --pdf-text --merge-from ... --output-dir ...`。通用 `--cache-from` 只复用指纹匹配且格式合法的成功答案，不改变合并底稿。

本地验证结果：41 项回归测试通过；真实数据离线流程验证了 21 份 PDF 的 27 页文字与图像输入、6 题试跑、198 题合并、6 题缓存复用及其他 710 题逐项不变。最大单文档文字证据为 89,750 字符，未触发截断上限。离线检查使用模拟回答，API 调用为 0，不代表真实模型准确率。

另为 Windows 偶发文件占用增加了有限重试：替换提交文件最多 5 次，等待合计最多 1.5 秒，持续失败仍保留之前完整的文件。如果仍提示拒绝访问，请关闭 Excel 中打开的目标提交文件后重复同一运行命令，成功答案缓存可继续复用。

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
- 有 71.30 分快照时，还会运行 6 题试跑及 198 题正式流程，使用真实 PDF 文字和页面、模拟回答，检查 6 题缓存复用和其他 710 题的实际 Excel 内容不变。结果记录在 `round3_check`，模拟预测文件清理，不用于提交评分。
- 离线测试响应不是模型返回，不用于衡量正确率，相关临时预测文件不会保留。
- 真实调用会在 `runs/smoke/` 或 `runs/full/` 保存页面缓存、逐题结果、原始响应和运行统计。
- `.env`、`.venv`、缓存及输出均已加入本目录 `.gitignore`。
- 本阶段 PJ 内容不提交或推送到 GitHub。
