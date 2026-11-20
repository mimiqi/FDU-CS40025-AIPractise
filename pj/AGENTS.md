# PJ 表格识别

- 从 [交接说明](HANDOFF.md) 查看评分版本、验证命令和待测文件。`baseline/README.md` 保留实验细节。
- `baseline/runs/baseline_*` 为冻结快照。新实验另建输出目录。合并后回读 Excel，核对 908 个题号、实际改动及其余答案。
- 平台分数记录实际反馈和对应工作簿 SHA-256。模型参考标签只用于本地一致性比较。
- `multimodal_table_recognition/` 为原始题单、模板和源文件。源文件、复核配置和快照按原始字节校验。
- `baseline/.env` 和 `.venv` 由每台电脑本地配置。Git 提交身份使用 `mimiqi <1251430618@qq.com>`。
