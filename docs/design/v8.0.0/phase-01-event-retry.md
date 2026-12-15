# V8-25a 普通事件的幂等回执

2026-12-15 · [基线 cfcfed6a](https://github.com/agent-memory-lab/agent-memory/commit/cfcfed6a514de1a15181daf9ca15c631b58bf9c4) · [双库用例](../../../tests/test_v8_event_retry.py)

在相同范围用相同键写入 blue，随后改成 green，两个原生后端都曾返回第一次的事件 ID 和 `duplicate=true`。原始记录仍为 blue。调用方无法分辨是否真正接受了新内容。

## 调用约定

- 原样重试使用同一键。普通事件忽略新生成的事件 ID、接收时间和发生时间。需要更正内容或明确更改事件时间时，使用新键和相应更正流程。注册事实、生命周期摘要和遗忘记录保留专有校验。
- 分区内核对事件类型、正文、操作者、来源 URI、保留类别、敏感级别、模式版本和 JSON 元数据。不能仅依赖调用方带来的内容摘要。字典顺序、等值 JSON 数字及数组的元组表示在往返后等价，布尔值与数字不同。
- 写入前发现冲突时不重复抽取。若在抽取期间有其他写入先提交，事务内再次核对，后到的冲突请求不得复用先前回执。Python 返回 `ValueError` 子类，MCP 返回 `idempotency_conflict` 和 `idempotency_key` 字段名，消息不带原文或键值。
- 工具调用重放有一项兼容约束。已保存的标准工具摘要没有展示证据，重试首次附带展示文本时，若同一调用的参数、结果、声明与其他字段不变，继续使用原记录，不补写正文。原始结果改变必须报冲突。
- 归档或擦除来源后，旧键继续拒绝重放。仅忘记原有声明时，已有取消记录保持有效。

## 云端验证

Linux，Python 3.13.5，SQLite 3.46.1，隔离 PostgreSQL 16.2 与 pgvector 0.6.2，psycopg 3.3.10。设置测试专用 `AGENT_MEMORY_TEST_POSTGRES_DSN`，安装仓库开发依赖、PostgreSQL 和 SDK 适配器，提供 pg_dump。

```bash
python examples/v8_mvp.py
python -m pytest -q tests/test_v8_event_retry.py
python -m pytest -q tests/test_v8_event_retry.py tests/test_phase_one.py tests/test_kernel_lifecycle.py tests/test_extraction_diagnostics.py tests/test_source_bound_trajectory.py tests/test_unified_memory.py tests/test_adapter*.py tests/test_feedback_mcp_sdk.py tests/test_sqlite_database_paths.py tests/test_consolidation_outbox.py tests/test_outbox_retry_fairness.py tests/test_capture_queue.py tests/test_capture_profile.py tests/test_capture_composite_acceptance.py tests/test_bitemporal_claims.py tests/test_regressions.py tests/test_registered_fact_lookup.py tests/test_v8_mvp.py tests/test_architecture.py
python -m pytest -q tests/test_v8_*.py
```

- 原有相关用例 371 项通过。把新增的 12 项移至基线，仅 2 项通过，10 项应拒绝的请求未报错。修复过程中发现 PostgreSQL JSONB 将 `1e20` 展开为整数会造成误拒，增加数值等价核对后 12 项全部通过。
- 本批相关回归 383 项通过，其中包含新增的 12 项。V8 专项回归 402 项通过，两组均无失败或跳过。两组存在重叠，分别列出。
- 将 [#59 的代码与测试](https://github.com/agent-memory-lab/agent-memory/commit/9f9e213ecb7cd429750bbb15aa801927c624c4f5)叠加至云端临时副本，三组新增测试、工具证据及架构测试共 171 项通过。当前提交独立基于 dev/v8，未合入其他草案。集成时须重新合并台账、计算 manifest 摘要并重验。
- 无新表或索引。若兼容性出现问题可回退本批代码。旧版本会重新接受异载荷重试，回退期间调用方需核对原事件。未调用付费模型，未使用留出集。

## V8-25b 仍待解决

隔离测试库中，来源和块均属于租户时，从会话上下文请求擦除该块，两个后端均报告影响 0 项，按租户范围复读仍可见。由实际拥有租户范围的上下文操作时，两库均影响 1 项，随后不可读。同范围会话对照也均影响 1 项，随后不可读。

本批未改变授权范围。下一步需区分未命中与已执行，核验共享写入、整域归档和定向删除的授权与回执。不得因会话可见一个块就自动扩大其删除权限。
