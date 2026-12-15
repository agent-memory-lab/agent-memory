# V8-25b1 · 删除选择器互斥性

2026-12-15 · 基线 `cfcfed6a514de1a15181daf9ca15c631b58bf9c4`

## 复核与根因

MCP 的 memory_forget 已拒绝同时提供 memory_ids 和 all_in_scope=true；但原生 ForgetRequest 只拒绝两者均为空。SQLite 与 PostgreSQL 的 _forget_once 在 all_in_scope=true 时按整个分区选择记录，不使用 ID 列表。因此原生调用方的组合输入可能把定向操作扩大到整分区。本批只修正这项契约，不改变父级读取、删除授权或级联策略。

已在云端会话沙箱隔离复现原始 ForgetRequest 构造器（依赖类型使用桩）：同时给定一个 ID 与 true，被旧版接受。实际双库删除行为依据固定 SHA 的源码确认，尚未在本轮运行完整仓库。新增双库测试使用隔离测试库，并验证拒绝后四条独立原始事件保持可读、定向删除仅影响一条、显式全分区删除不影响父级或其他会话；分别覆盖归档与擦除。

## 变更与验收

- 在共享领域请求构造阶段拒绝组合选择器，保留原有空选择器拒绝和合法调用。
- 不改变数据表、MCP schema、权限规则或默认检索。尚未解决跨范围删除回执为零的可解释性，不得从可读推导可删。
- 按当前提交运行 `python examples/v8_mvp.py`、`python -m pytest -q tests/test_v8_forget_selector.py` 及完整 core/postgres-live、相关恢复、删除审计和既有 V8 回归。完整仓库和真实双库结果均待 CI；不能以独立构造器验证代替验收。
- 本批无付费模型调用、无留出题访问。回退本提交将恢复旧的歧义行为，调用方须保持选择器互斥。
