# 上游来源

- 仓库：https://github.com/AIFep-FDU/AIFep-FDU.github.io
- 固定提交：`a327e19cf27784c8d7671483ff9c02f934faff4b`
- 导入日期：2026-11-10
- 原样引入：`baseline.py`、`tableqa/`、`configs/downloaded_data_fixes.json`、`requirements.txt`。
- 本地适配：新增 Windows 启动入口、环境配置加载、离线集成验证与说明。
- 数据直接使用相邻的 `../multimodal_table_recognition/`，不复制上游数据或预测答案。
- 后续改动如涉及上述原样引入文件，请在此记录差异。

## 2026-11-18 第一轮结构题实验

- 修改前源码保存于 `runs/baseline_70_40/source/`，与原始提交、报告及文件校验值一起保存；70.40 分为用户提供的平台总分。
- `baseline.py`：新增按题型/题号选择、`--merge-from`、`--dry-run` 和结构处理策略。
- `tableqa/pipeline.py`：增加整表分析及局部恢复流程、完整答案合并、失败保留基准、逐题差异报告。
- `tableqa/prompts.py`：新增按题型计算提示词指纹，避免无关题型改动使缓存失效。
- 新增 `tableqa/structure.py`：通用两阶段结构识别及请求范围检查，不使用题号特例或人工答案。
- 新增 `tableqa/experiments.py`：筛选、完整基准验证、快照保护、合并与未选题不变校验。
- 本地入口增加 `round1` 预设、扩展离线集成检查和回归测试，并更新说明。
- 保持上游模型 `qwen3.8-flash`、HTTP 客户端、渲染参数、提取/推理提示词、数据修正配置、依赖固定版本和 Excel 写出实现不变。
- 本轮本地检查不进行真实 API 调用，模型表现和评分由用户后续运行评测确认。
