# V8-25b1 · 删除选择器与调用方迁移

本次复核基于 dev/v8 的 d07fa8e088e90493de1cac5b201bf8881b6c0d52。MCP 入口已校验两个选择器，原生 ForgetRequest 此前允许同时给定 ID 和整域开关。两种存储后端都会优先采用整域条件，定向请求可能影响整个分区。

## 复现与修复

- 原补丁 e42d8924 的[核心回归](https://github.com/agent-memory-lab/agent-memory/actions/runs/49482982132/job/152330798162)暴露 25 个失败用例。共用的恢复辅助函数和四处直接调用在整域场景仍传入来源 ID 或空字符串占位符，请求在执行前被拒绝。现在这五处显式选用空元组，定向场景保留原 ID。测试参数、恢复、并发、回滚及隔离断言均保留。
- 该补丁还接受非布尔整域开关。在隔离 SQLite 中传入字符串 `"0"`，同分区两条事件均被归档。原生请求现先检查严格布尔类型，再校验两类选择器恰好选中一类。拒绝发生在创建请求时，不能触发写入。
- 定向操作传 `ForgetRequest(scope, memory_ids=(source_id,))`，整域操作传 `ForgetRequest(scope, all_in_scope=True)`。两者默认归档。需要逻辑擦除时使用经授权的 `mode=ForgetMode.ERASE`。可读范围不能自动转成可删除范围。

## 升级与回退

检查旧调用方和 UnifiedMemory 未完成的删除记录。若同一请求同时指定了 ID 和整域操作，升级后会拒绝。须核实原授权范围和预期操作，禁止在恢复中自动扩大范围。普通增量与流式删除日志重放已按整域标志构造互斥请求。无表结构迁移，块级授权与删除回执由独立批次处理。回退时保留入口互斥和布尔校验，防止恢复旧的歧义行为。

## 验证

使用 Python 3.13、SQLite 和临时 PostgreSQL 16.2，配置隔离测试 DSN 和 pgvector。运行完整 MVP 示例，再执行以下测试。GitHub 的完整检查和归档须按当前提交单独核验。

```bash
python examples/v8_mvp.py
python -m pytest --tb=short -q -p no:cacheprovider -rs tests/test_v8_forget_selector.py tests/test_purge_restore.py tests/test_purge_restore_stream.py tests/test_publication_batches.py tests/test_index_recovery.py tests/test_resource_refresh.py tests/test_project_admission_v7.py tests/test_question_pages_v7.py tests/test_question_runtime_v7.py tests/test_source_embeddings.py tests/test_v7_project_indexes.py tests/test_architecture.py tests/test_v8_mvp.py tests/test_deletion_audit.py tests/test_unified_memory.py packages/python-sdk/tests/test_forget_argument_validation.py
```

12 月 15 日迁移验证中，7 个新增类型与旧待办用例在 e42d8924 上全部失败。修复后选择器、MVP、UnifiedMemory、架构和 SDK 的 242 项独立检查全部通过。另在隔离 SQLite 中分别测试归档与擦除 14 种非法请求，拒绝后原文保持可见。重放旧混合待办应保留记录并继续阻断读取，直至明确解决。完整备份恢复、流式回放和崩溃测试以当前提交的双库归档为准。

```bash
python -m pytest -q tests/test_v8_forget_selector.py tests/test_v8_mvp.py tests/test_unified_memory.py tests/test_architecture.py packages/python-sdk/tests/test_forget_argument_validation.py
```
