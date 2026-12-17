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

## PostgreSQL 任务取消兼容性

[全量 CI](https://github.com/agent-memory-lab/agent-memory/actions/runs/49490879515) 的双库 XML 共 8,702 项，有一项失败、一项 SQLite 不适用。这一轮的 PostgreSQL 提交前和提交后崩溃重放都通过。唯一失败来自任务取消的 SQL 绑定测试，其全分区分支仍同时提供非空 ID。独立运行原测试、不配置实时库时，复现 1 项失败、7 项通过、3 项跳过。

保留原查询参数、作用域、状态过滤、载荷清除和身份不变的全部检查，定向分支继续使用含特殊字符的目标。全域分支只传空元组，另断言混用时请求构造直接失败。修复后在云端真实 PostgreSQL 和 SQLite 环境执行 MVP 与下列专项，22 项全部通过，无跳过。此结果仅覆盖专项，全量以新提交的 CI 为准。

```bash
python -m pytest -q packages/postgres/tests/test_job_forget_cancellation.py tests/test_v8_forget_selector.py
```

另一云端环境在未修改的集成基线上也复现了 4,097 条日志重放的 300 秒超时，单独按 V8-25c 跟踪。删除范围和互斥规则不因性能问题放宽。

## R11 同步及原生目标快照

2026-12-16：以 dev/v8 `b2bf1f64c55cccde8f6425f41c9e7933ba3cc1c6` 同步本批，保留 R11 和 N03 的文件及清单。独立审查发现 frozen dataclass 并不冻结调用方传入的 list；构造之后变更列表，原生删除路径可能使用另一组目标。现仅接受 list/tuple 容器并立即快照为 tuple，检查元素为字符串，再执行原有互斥判断。保持合法 ID 的内容、顺序及重复值，不把字符串拆成字符。扩充原有 SQLite / PostgreSQL 真实归档和擦除路径测试：构造后替换定向列表、全域空列表构造后追加，检查目标、其他事件、父分区和无关分区。另覆盖非序列及非字符串元素。以上为本次新提交的待运行验收项，旧 CI 不能代替；尚未验证写锁屏障下的日志及依赖一致性。无模型调用，默认策略未变。
