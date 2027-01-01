# V8 修订 10 · 代码去留与验收清单

[架构](architecture-r10.md) · [执行次序](plan.md) · [验证记录](runtime-r10-validation.md)

基线为 [dev/v8 @ d07fa8e0](https://github.com/agent-memory-lab/agent-memory/commit/d07fa8e088e90493de1cac5b201bf8881b6c0d52)。下列代码链接固定到改动前的行号，方便审查已经删除的实现。测试链接表示需要核对的回归范围，本批实际执行范围另见验证记录。

扫描范围为核心 284 个 Python 文件与 6 个扩展包的 70 个生产 Python 文件，共 99,717 个物理行。46 项决策定位其中 106 个文件以及 4 个实验文件，关联 104 个不同测试路径。其余文件本轮没有提出单独改动。静态导入图看不到注册表、动态导入、反序列化或外部调用。不能按入度自动删文件。

本次仅移除两个未引用的私有包装，以及一处重复公式和一处隐式覆盖。没有删除公开 API、整份模块、表、历史索引或回归数据。每次替换都先记录现有输出、并行比对两条路径、验证恢复与回滚，再停止旧写入和读取。涉及公开符号的迁移另需公布弃用窗口。

| 决策 | 数量 | 执行条件 |
| --- | ---: | --- |
| 删私有函数 | 2 | 已在本批移除，基线与修改后使用同一组回归 |
| 替换后删 | 9 | D03、D07 部分完成。其余需证明等价或取得明确效果收益 |
| 迁出核心 | 7 | 保留兼容导入和已有业务数据，解耦领域、协议与硬件细节 |
| 原位优化 | 18 | 先复用能力，避免另起并行实现 |
| 保留保护 | 6 | 每批维持原有语义与回滚能力 |
| 补齐能力 | 4 | 候选、评测和状态维护分别验收 |

下表中 PG 代表 `packages/postgres/src/agent_memory_postgres/`，LME 代表 `experiments/public_longmemeval/`，其余核心路径相对于 `src/agent_memory/`。

## A　基线

### D01　移除单用途摘录包装

**删私有函数 · 已移除**　_event_excerpt 全仓精确符号只命中定义。连同 kernel 内的 contiguous_excerpt 导入一起删，保留 retrieval/packing.py 中返回正文和区间的实现。

**验收**　外部未承诺私有导入。确认宿主无反射依赖。Unicode、空预算、双引文结果与基线一致。

**基线**　[`kernel.py#L96`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L96) [`#L115-117`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L115-L117)

**回归**　[`test_evidence_coverage_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_evidence_coverage_packing.py) · [`test_indexed_event_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_indexed_event_packing.py) · [`test_question_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_packing.py)

### D02　移除旧的同步遗忘入口

**删私有函数 · 已移除**　只删 SQLiteMemoryRepository._forget_sync。异步遗忘与恢复已经委托 _forget_on_connection。保留事务内实现、重放和工作队列里的 _cancel_forget_sync。

**验收**　外部无私有调用。按 ID、整域、归档后擦除、恢复重放与取消均不复活。禁止删表。

**基线**　[`sqlite.py#L2662-2670`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L2662-L2670) [`#L2815-2818`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L2815-L2818) [`#L3027`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L3027)

**回归**　[`test_artifact_erasure.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_artifact_erasure.py) · [`test_deletion_audit.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_deletion_audit.py) · [`test_unified_memory.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_unified_memory.py) · [`test_sqlite_async_isolation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_sqlite_async_isolation.py)

### O18　固定评测和损失归因

**原位优化 · 待实施**　将输入投影、盲选、冻结、评分分开。记录候选、交付、Reader 和成本以及每个问题首次可证实的损失位置。[PR 63](https://github.com/agent-memory-lab/agent-memory/pull/63) 先做差异核对。

**验收**　可独立重算分母、逐题增退及区间。无标注进入在线决策，Reader 缺失时 QA 为空。

**基线**　[`evaluation/benchmark.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/evaluation/benchmark.py) · [`evaluation/public_qa_acceptance.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/evaluation/public_qa_acceptance.py) · [`LME/v8_selection.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/v8_selection.py) · [`LME/v8_window_oracle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/v8_window_oracle.py)

**回归**　[`test_public_qa_acceptance.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_public_qa_acceptance.py) · [`experiments/public_longmemeval/tests/test_v8_window_oracle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/tests/test_v8_window_oracle.py)

### K01　冻结公开导出与历史导入

**保留保护 · 持续保护**　公开名称、旧模块别名与 pickle 路径存在动态绑定。保留对象身份与延迟导入。静态入度为零不足以判断可以删除。

**验收**　旧导入、反序列化、monkeypatch、无模型最小安装全部通过。新代码不再使用历史别名。

**基线**　[`__init__.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/__init__.py) · [`_exports.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/_exports.py) · [`_compat.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/_compat.py) · [`extensions/registry.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/extensions/registry.py)

**回归**　[`test_architecture.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_architecture.py) · [`test_lazy_public_api.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_lazy_public_api.py)

### K02　保留原文与事实的证据绑定

**保留保护 · 持续保护**　保持原文、修订、来源片段和限定词可追溯。唯一 quote 已可回填。模糊匹配只生成待核候选。授权擦除后不可恢复正文。

**验收**　来源重复、引用错位、同键异载荷、父证据被删均能识别。历史引用不得漂移。

**基线**　[`event_identity.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/event_identity.py) · [`evidence_support.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/evidence_support.py) · [`consolidation/atom_extraction.py#L97-118`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/atom_extraction.py#L97-L118) · [`retrieval/candidate_identity.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/candidate_identity.py) · [`retrieval/evidence_units.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_units.py)

**回归**　[`test_v8_event_retry.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_event_retry.py) · [`test_atom_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_atom_extraction.py) · [`test_delivery_evidence_binding.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_delivery_evidence_binding.py)

### K03　保留双时态和历史未知区间

**保留保护 · 持续保护**　保留“实际生效时间”和“当时已知时间”两轴。会话发生、提问、系统记录时间分别保留。不把后一版状态回填到已失去依据的历史区间。

**验收**　更正前后按时查询、归档或擦除、重启再写以及历史空档都保持原语义。

**基线**　[`retrieval/temporal_history.py#L118-179`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/temporal_history.py#L118-L179) · [`retrieval/fact_lookup.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/fact_lookup.py) · [`retrieval/fact_delivery.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/fact_delivery.py) · [`PG/temporal_history.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/temporal_history.py)

**回归**　[`test_v8_mvp.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_mvp.py) · [`test_bitemporal_claims.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_bitemporal_claims.py) · [`test_v8_historical_projection.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_historical_projection.py)

### K04　保留交付与恢复守卫

**保留保护 · 持续保护**　所有实际送给模型的输入均受终验约束，不能只核对最终引用。保留离线恢复代际与外部删除日志重放。

**验收**　读取中擦除、撤权重授、恢复未就绪、中断恢复和迟到任务均不得发布旧内容。

**基线**　[`retrieval/delivery_guard.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/delivery_guard.py) · [`retrieval/sqlite_delivery_guard.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/sqlite_delivery_guard.py) · [`operations/restore_readiness.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/restore_readiness.py) · [`operations/sqlite_restore_readiness.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/sqlite_restore_readiness.py) · [`PG/restore_readiness.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/restore_readiness.py)

**回归**　[`test_v8_delivery_inputs.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_delivery_inputs.py) · [`test_v8_restore_dispatch.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_restore_dispatch.py) · [`test_v8_restore_kernel_guard.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_restore_kernel_guard.py) · [`test_v8_postgres_restore.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_postgres_restore.py)

## B　统一入口

### D03　去掉 v2 隐式改用 v5

**替换后删 · 部分实现**　普通查询已尊重配置版本。缺证补查尚未单独配置。删除按 requirements 覆盖显式版本的三元表达式。普通请求从单一解析器取得实际版本。独立配置需求发现和缺证补查。显式契约仍可按任务选择版本。

**验收**　默认、显式 v2、显式 v5 分别测单主题、两端齐全、缺一端和历史。版本可见，补查次数受限。两端引用不丢。

**基线**　[`kernel.py#L856-875`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L856-L875) [`#L954-982`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L954-L982) · [`retrieval/config.py#L10-36`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/config.py#L10-L36) · [`retrieval/question_packing.py#L16-57`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/question_packing.py#L16-L57)

**回归**　[`test_packing_versions.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_packing_versions.py) · [`test_question_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_packing.py) · [`test_native_retrieval_ranking.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_native_retrieval_ranking.py)

### O01　让入口共享同一请求计划

**原位优化 · 部分实现**　已新增 observe / consolidate，旧门面和独立读服务仍保留。沿用 AgentMemory 作为入口。把普通检索、注册事实、双时态和受限清单分派写成可观测策略。复用原有返回类型，禁止历史请求无提示降级到当前检索。

**验收**　同一请求经 SDK、原生及插件取得等价范围、引用和预算。注册事实只走授权读取。

**基线**　[`runtime.py#L204-319`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/runtime.py#L204-L319) · [`kernel.py#L899-982`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L899-L982) · [`composition.py#L27-67`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/composition.py#L27-L67) · [`PG/composition.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/composition.py)

**回归**　[`test_registered_fact_lookup.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_registered_fact_lookup.py) · [`test_governed_recall_integration.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_governed_recall_integration.py) · [`test_v8_history_routing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_history_routing.py) · [`packages/python-sdk/tests/test_embedded_contract.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/python-sdk/tests/test_embedded_contract.py)

### O02　把 UnifiedMemory 收敛为兼容门面

**原位优化 · 待实施**　让普通检索复用请求计划。保留原始 capture、压缩恢复、待办状态和删除日志适配。先迁移旧库 pending 行和跨存储重试。

**验收**　重启后能继续删除，未完成时仍阻断读取。新旧门面的时间、命名空间、反馈和取消行为一致，才移除旧协调流程。

**基线**　[`unified_memory.py#L48-100`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/unified_memory.py#L48-L100) [`#L115`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/unified_memory.py#L115) [`#L217-238`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/unified_memory.py#L217-L238) [`#L297-322`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/unified_memory.py#L297-L322) · [`context/operations.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/context/operations.py) · [`capture/api.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/capture/api.py)

**回归**　[`test_unified_memory.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_unified_memory.py) · [`test_unified_memory_benchmark_lifecycle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_unified_memory_benchmark_lifecycle.py) · [`test_recovery_erasure_cancellation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_recovery_erasure_cancellation.py)

### O03　共享候选和交付契约

**原位优化 · 部分实现**　按需检索已通过原生交付终验，选择器及外部来源证明仍分开。插件负责提供候选与它能证明的来源。先统一 ID、修订、来源范围、分数和预算计数，逐步共享选择器。外部证明与原生终验各按权限执行。

**验收**　伪造来源、父子依赖缺失、撤权、同 ID 新版本均不泄露。外部插件无权自证本地记录。

**基线**　[`retrieval/governed.py#L92-204`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/governed.py#L92-L204) · [`retrieval/bundle.py#L54-96`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/bundle.py#L54-L96) · [`retrieval/pipeline_delivery.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/pipeline_delivery.py) · [`retrieval/delivery_guard.py#L198-210`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/delivery_guard.py#L198-L210)

**回归**　[`test_governed_recall_integration.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_governed_recall_integration.py) · [`test_delivery_evidence_binding.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_delivery_evidence_binding.py) · [`test_governed_state_boundaries.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_governed_state_boundaries.py)

### K05　受限清单交付保持独立

**保留保护 · 持续保护**　只共享查询身份、预算、审计与来源证明。需要权威全量的枚举或缺失判断，不得改成 Top-K 估算，也不允许生成模型代签。

**验收**　覆盖不完整返回未知。合法空集和证据不足区分。交接幂等、期限、角色和撤权重授保持一致。

**基线**　[`retrieval/census.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/census.py) · [`retrieval/census_handoff.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/census_handoff.py) · [`retrieval/sqlite_census_delivery.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/sqlite_census_delivery.py) · [`PG/census.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/census.py)

**回归**　[`test_v8_census_roles.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_census_roles.py) · [`test_v8_census_windows.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_census_windows.py) · [`test_v8_census_handoff.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_census_handoff.py)

## C　模型

### D07　统一正文估算，分开整包计数

**替换后删 · 部分实现**　内核已复用 packing.token_estimate。插件的空串语义暂保留。抽出同一纯函数，显式保留空串 0 与最少 1 的旧语义。删除重复字符公式，不用估算函数替换精确 tokenizer。

**验收**　空串、中英混排、emoji、临界预算及不可拆单元结果不变。记录估算方法和整包误差。

**基线**　[`kernel.py#L109-112`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L109-L112) · [`retrieval/bundle.py#L54-59`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/bundle.py#L54-L59) · [`retrieval/packing.py#L23-25`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L23-L25) · [`token_budget.py#L7-27`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/token_budget.py#L7-L27)

**回归**　[`test_model_input_budget.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_input_budget.py) · [`test_packing_budget_allocation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_packing_budget_allocation.py) · [`test_lossless_packing_regressions.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_lossless_packing_regressions.py)

### M05　限定 Ollama 参数的作用范围

**迁出核心 · 待实施**　从通用模型规格移走 num_ctx、num_predict、keep_alive、think、根 URL 和本地权重校验，留给相应供应商。托管模型记录部署版本和可验证程度。

**验收**　本地严格模式的模型漂移仍失败。获批网关的 /v1 可用，未获准端点不可发出请求，缓存按配置隔离。

**基线**　[`retrieval/model_contracts.py#L55-159`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/model_contracts.py#L55-L159) · [`retrieval/model_authority.py#L50-68`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/model_authority.py#L50-L68) · [`retrieval/ollama.py#L73-85`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/ollama.py#L73-L85) [`#L133-135`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/ollama.py#L133-L135)

**回归**　[`test_governed_models_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_governed_models_v7.py) · [`test_model_cache_admission_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_cache_admission_v7.py) · [`test_model_authorization_archive_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_authorization_archive_v7.py)

### M06　为专用重排器隔离打分细节

**迁出核心 · 待实施**　将 yes/no token、模板、dtype 和设备归 FinalTokenPairScorer 与本地适配器。保留通用 Reranker。以候选 ID 对齐分数，允许可选批处理。

**验收**　空批、短批、乱序、重复、非有限值、超时均有明确结果。CUDA 需单独实机验证，不据 CPU 测试承诺支持。

**基线**　[`retrieval/pair_reranker.py#L48-78`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/pair_reranker.py#L48-L78) [`#L128-136`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/pair_reranker.py#L128-L136) [`#L150-198`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/pair_reranker.py#L150-L198) · [`packages/local-models/src/agent_memory_local_models/models.py#L41-96`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/local-models/src/agent_memory_local_models/models.py#L41-L96) · [`ports.py#L404-468`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/ports.py#L404-L468)

**回归**　[`test_semantic_reranker.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_semantic_reranker.py) · [`packages/local-models/tests/test_local_models.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/local-models/tests/test_local_models.py)

### M07　区分供应商输出包装与数据准入

**迁出核心 · 待实施**　在供应商适配器隔离推理字段和完整 JSON 围栏。单个确定对象可解析，多个对象或截断拒绝。仅在预算允许下修复一次，事实准入仍严格。

**验收**　坏候选不覆盖有效状态。歧义原文待核。重复修复不产生重复事实，超时与额外调用记入预算。

**基线**　[`consolidation/model_extraction.py#L71-82`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/model_extraction.py#L71-L82) [`#L325-365`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/model_extraction.py#L325-L365) [`#L424-452`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/model_extraction.py#L424-L452) · [`consolidation/atom_extraction.py#L97-118`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/atom_extraction.py#L97-L118) [`#L326-347`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/atom_extraction.py#L326-L347)

**回归**　[`test_model_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_extraction.py) · [`test_atom_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_atom_extraction.py) · [`test_model_input_budget.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_input_budget.py)

### O10　统一模型能力与任务路由

**原位优化 · 部分实现**　已能按任务、子任务、预算、授权、推理模式、实测样本选择适配器。供应商执行与真实模型评测另行接入。复用 [PR 59](https://github.com/agent-memory-lab/agent-memory/pull/59) 已有画像与宿主传输，区分提取、向量、重排、阅读与核验。按能力、权限、预算、成功率挑选模型。一次请求只选允许的目的端。

**验收**　同一输入分别以无模型、兼容聊天、本地严格路径运行。模型不可用、费用未知、取消及迟到响应都可解释。

**基线**　[`ports.py#L404-468`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/ports.py#L404-L468) · [`retrieval/model_contracts.py#L55-169`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/model_contracts.py#L55-L169) · [`retrieval/model_answers.py#L218-326`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/model_answers.py#L218-L326) · [`operations/model_budget.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/model_budget.py)

**回归**　[`test_model_budget_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_budget_v7.py) · [`test_multi_model_accounting.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_multi_model_accounting.py) · [`test_model_cache_admission_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_cache_admission_v7.py)

### O11　整包预算与账单校准

**原位优化 · 待实施**　精确 tokenizer 保持相等校验。估算路径按整包留余量，回执校准偏差。推理 token 若为输出子集不得双计，未知用量标未知。

**验收**　输入、工具、模板、预留输出和推理计量可复算。预算溢出阻断，未获授权不自动切云，不把未知费用当作零。

**基线**　[`context/model_input_budget.py#L44-119`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/context/model_input_budget.py#L44-L119) · [`context/model_token_counter.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/context/model_token_counter.py) · [`token_budget.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/token_budget.py) · [`operations/model_budget.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/model_budget.py)

**回归**　[`test_model_input_budget.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_input_budget.py) · [`test_model_budget_recovery_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_budget_recovery_v7.py) · [`test_model_cost_runtime_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_cost_runtime_v7.py)

### N02　可替换的 Reader 和离线模型矩阵

**补齐能力 · 待实施**　先把 [PR 59](https://github.com/agent-memory-lab/agent-memory/pull/59) 的预算计量接到独立问答评测器。冻结候选和最终输入，支持本地小模型、经济型 API 和强模型三档。“能调用”与“问答成功”分列。

**验收**　同档一致模型、评分器、输入和开销边界。记录成功、拒答、格式错误、超时及缺失用量。真实评测另行记账。

**基线**　[`retrieval/evidence_research_reader.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_research_reader.py) · [`retrieval/model_answers.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/model_answers.py) · [`evaluation/model_experiment.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/evaluation/model_experiment.py) · [`LME/reader_context.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/reader_context.py)

**回归**　[`test_evidence_research_reader.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_evidence_research_reader.py) · [`test_public_qa_acceptance.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_public_qa_acceptance.py) · [`test_model_cost_runtime_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_cost_runtime_v7.py)

## D　召回与选证

### D04　移除临时的双向私有导入

**替换后删 · 待实施**　把切窗、截取和候选区间绑定提到同一无副作用模块，供排序和选择器调用。两边切换后删函数内部对 _indexed_event_variants 的反向导入。

**验收**　固定文本、Unicode、父子窗和重复原文的字符边界、散列、引用顺序逐项一致。

**基线**　[`retrieval/passage_reranking.py#L86-99`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/passage_reranking.py#L86-L99) · [`retrieval/packing.py#L139-183`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L139-L183) [`#L322-428`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L322-L428)

**回归**　[`test_indexed_event_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_indexed_event_packing.py) · [`test_native_passage_boundaries.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_native_passage_boundaries.py) · [`test_coverage_passages_v5.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_coverage_passages_v5.py)

### D05　将 v3 的独有权重移至实验配置

**替换后删 · 待实施**　先冻结 v3r3 配置和历史输出，再迁移生产选择器里只服务 v3 的分支。保留旧名解析和实验重放。v2、v4、v5 共用的逻辑不删。

**验收**　显式 v3 可复跑、既有基准摘要不变、无生产调用依赖并经过弃用窗口后才从公开选项移除。

**基线**　[`retrieval/packing_policy.py#L24-53`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing_policy.py#L24-L53) · [`retrieval/packing.py#L533-580`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L533-L580) · [`LME/packing_ablation.py#L45-49`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/packing_ablation.py#L45-L49) [`#L105-110`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/packing_ablation.py#L105-L110)

**回归**　[`test_packing_versions.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_packing_versions.py) · [`experiments/public_longmemeval/tests/test_packing_ablation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/tests/test_packing_ablation.py)

### D06　合并 v4、v5 的条件分派

**替换后删 · 待实施**　四个版本共用选择器。以依赖成组、覆盖预留、片段打分等能力配置替代多处版本分支。保留 v4/v5 到冻结行为的映射。

**验收**　枚举、缺失、比较、片段重排和无损预算逐一回归。拒绝不兼容组合，未通过前保留现有映射。

**基线**　[`retrieval/packing_policy.py#L32-53`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing_policy.py#L32-L53) · [`retrieval/question_packing.py#L37-57`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/question_packing.py#L37-L57) · [`retrieval/config.py#L24-36`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/config.py#L24-L36) · [`retrieval/packing.py#L566-580`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L566-L580)

**回归**　[`test_evidence_units_v4.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_evidence_units_v4.py) · [`test_coverage_passages_v5.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_coverage_passages_v5.py) · [`test_question_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_packing.py) · [`test_lossless_packing_boundaries.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_lossless_packing_boundaries.py)

### O04　把检索与打包解耦

**原位优化 · 待实施**　候选和选择器之间传不可变快照。同一会话按发言和来源区间分组。先按原序补齐跨窗证据，再去重并裁无关上下文。

**验收**　固定候选和预算，对照保留旧排序。逐题列出修复、退化、截断位置以及引用可定位率。不可直接用标注挑证据。

**基线**　[`kernel.py#L847-897`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L847-L897) · [`retrieval/packing.py#L533-580`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L533-L580) [`#L816-902`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py#L816-L902) · [`retrieval/evidence_units.py#L25-81`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_units.py#L25-L81) · [`retrieval/candidate_identity.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/candidate_identity.py)

**回归**　[`test_evidence_units_v4.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_evidence_units_v4.py) · [`test_packing_group_duplicates.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_packing_group_duplicates.py) · [`test_indexed_event_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_indexed_event_packing.py) · [`test_native_source_coverage.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_native_source_coverage.py)

### O05　优先保留更新条件与反证

**原位优化 · 待实施**　正则只提出需求线索，不判定事实成立。识别同一主体的原值、更正、计划与否决。冲突无法裁决时显式保留冲突，缺关键证据时停止。

**验收**　更正、否定、相对时间、单位、限定词及无答案分项单列。不允许按 benchmark ID、标签或单句硬编码分支。

**基线**　[`retrieval/coverage_plan.py#L118-178`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/coverage_plan.py#L118-L178) · [`retrieval/requirement_graph.py#L89-127`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/requirement_graph.py#L89-L127) · [`retrieval/evidence_proof.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_proof.py) · [`retrieval/question_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/question_packing.py)

**回归**　[`test_evidence_coverage_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_evidence_coverage_packing.py) · [`test_v8_requirement_graph.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_requirement_graph.py) · [`test_v8_evidence_proof.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_evidence_proof.py) · [`test_question_packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_packing.py)

### O06　独立召回与池内重排分离

**原位优化 · 部分实现**　已接通显式词法与混合路径。SQLite 持久后端和默认切换尚待验证。复用 SemanticIndex 和并发编排，词法与向量分别取候选后融合。EmbeddingReranker 继续只处理池内排序。按来源和区间区分同一事件的不同窗口。

**验收**　与同深度 BM25 比较候选新增、挤出、整题交齐、成本及 QA。故障能退回同范围词法路径，历史限制必须保留。

**基线**　[`providers.py#L475-490`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/providers.py#L475-L490) [`#L518-524`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/providers.py#L518-L524) · [`retrieval/semantic.py#L43-105`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/semantic.py#L43-L105) [`#L217-249`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/semantic.py#L217-L249) · [`retrieval/parallel.py#L33-129`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/parallel.py#L33-L129) · [`retrieval/fusion.py#L48-96`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/fusion.py#L48-L96) · [`retrieval/hybrid.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/hybrid.py)

**回归**　[`test_semantic_reranker.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_semantic_reranker.py) · [`test_candidate_fusion.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_candidate_fusion.py) · [`test_hybrid_candidate_plugin.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_hybrid_candidate_plugin.py) · [`test_plugin_retrieval_concurrency.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_plugin_retrieval_concurrency.py)

### O07　多语种分析器版本化

**原位优化 · 待实施**　保留 ascii-han/1 的查询和旧索引。新增 Unicode 分词策略，原文坐标与规范化词项分离。先修非空零词项误命中，再评估 FTS5 与可选分词器。

**验收**　简繁中、假名、韩文、西里尔、阿语、重音拉丁、标点空词项和真正空白浏览均做两库对照。禁止混用索引版本。

**基线**　[`retrieval/analyzer.py#L19-36`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/analyzer.py#L19-L36) · [`retrieval/sqlite_lexical_index.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/sqlite_lexical_index.py) · [`retrieval/lexical.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/lexical.py) · [`PG/index.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/index.py)

**回归**　[`test_sqlite_lexical_index.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_sqlite_lexical_index.py) · [`test_lexical_retrieval.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_lexical_retrieval.py) · [`PG/test_native_lexical_analyzer.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_native_lexical_analyzer.py)

### N01　建立可回放的联合选证器

**补齐能力 · 待实施**　建议新增 retrieval/selection.py。先在实验目录验证选择器。输入为获准候选、问题要求、计量器，输出为证据组、未满足项、预算及舍弃原因。

**验收**　同一选择器同时作用于 BM25 和融合池。线上无标签、固定预算、校验丢失与新增、按题型核查退化。

**基线**　[`retrieval/evidence_units.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_units.py) · [`retrieval/packing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/packing.py) · [`retrieval/evidence_proof.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_proof.py) · [`LME/v8_selection.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/v8_selection.py)

**回归**　[`test_v8_requirement_graph.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_requirement_graph.py) · [`experiments/public_longmemeval/tests/test_v8_window_oracle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/experiments/public_longmemeval/tests/test_v8_window_oracle.py)

## E　抽取与实体

### M01　把示例规则放进参考适配器

**迁出核心 · 待实施**　迁移 _statement 与 RuleBasedAtomAdapter 的领域样例，原导出保留延迟转发。本地默认是 MetadataClaimExtractor，不能更改默认写入语义。

**验收**　零模型宿主无新增依赖。例子和旧导入仍运行。未配置抽取器时不擅自调模型。

**基线**　[`consolidation/extraction_rules.py#L16-118`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/extraction_rules.py#L16-L118) · [`_exports.py#L12`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/_exports.py#L12) · [`composition.py#L46-55`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/composition.py#L46-L55)

**回归**　[`test_atom_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_atom_extraction.py) · [`test_lazy_public_api.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_lazy_public_api.py) · [`test_architecture.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_architecture.py)

### M02　分离项目谓词和准入流程

**迁出核心 · 待实施**　先把谓词、业务约束和提议映射放到项目领域插件，再适配 ProjectAdmission。通用权限、审批、证据核验和快照留在核心。

**验收**　接通项目插件与第二个无项目谓词的样例。历史项目负载仍可读取、撤销、擦除与重建。

**基线**　[`consolidation/project_admission.py#L42-55`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/project_admission.py#L42-L55) [`#L113`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/project_admission.py#L113) [`#L659`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/project_admission.py#L659) · [`consolidation/project_extraction.py#L19-49`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/project_extraction.py#L19-L49) · [`derived/project_questions.py#L100-177`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/project_questions.py#L100-L177)

**回归**　[`test_project_admission_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_project_admission_v7.py) · [`test_project_extraction_lifecycle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_project_extraction_lifecycle.py) · [`test_project_historical_rebuild.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_project_historical_rebuild.py)

### M03　把项目风险问答与依赖判定插件化

**迁出核心 · 待实施**　将 DependencyRiskPlan、截止日期与上线日的业务比较、字段解释迁出。通过插件声明读取集合与依赖，沿用同一增量失效协议。

**验收**　全量计算和增量刷新匹配。无关变更只更新证明，相关前提变更触发重算，缺来源不可出结论。

**基线**　[`derived/relation_questions.py#L35`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/relation_questions.py#L35) [`#L124`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/relation_questions.py#L124) · [`derived/project_questions.py#L593`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/project_questions.py#L593) · [`derived/question_dependencies.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_dependencies.py) · [`derived/question_delta.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_delta.py)

**回归**　[`test_project_questions_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_project_questions_v7.py) · [`test_question_dependencies_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_dependencies_v7.py) · [`test_question_delta_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_delta_v7.py)

### M04　移走 locale 专用分支

**迁出核心 · 待实施**　按模板名与版本注册组合器，locale-context/1 作为内置兼容插件。验证、来源绑定、历史读取与撤权仍走同一服务。

**验收**　旧定义和旧历史一致。未知模板拒绝，条件、否定、例外不得在新组合器里消失。

**基线**　[`derived/observation.py#L10-16`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/observation.py#L10-L16) [`#L52-64`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/observation.py#L52-L64) · [`derived/contextual.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/contextual.py) · [`derived/service.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/service.py) · [`derived/history.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/history.py)

**回归**　[`test_derived_observations.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_derived_observations.py) · [`test_derived_contextual.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_derived_contextual.py) · [`test_derived_context_history.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_derived_context_history.py)

### O08　实体与时间信号按需参与

**原位优化 · 待实施**　先用已知实体别名和时间表达触发额外检索。模糊实体只作候选，未消歧不联结。时间相关分数不能替代有效时间和可见时间过滤。

**验收**　同名用户、别名歧义、跨作用域、更正前后快照及权限变化保持隔离。按题型报告额外调用的净收益。

**基线**　[`retrieval/entity.py#L51-107`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/entity.py#L51-L107) · [`retrieval/temporal.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/temporal.py) · [`retrieval/adaptive.py#L117-222`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/adaptive.py#L117-L222) · [`retrieval/identity_join.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/identity_join.py) · [`ontology/queries.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/ontology/queries.py)

**回归**　[`test_adaptive_retrieval.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_adaptive_retrieval.py) · [`test_v8_identity_join.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_identity_join.py) · [`test_v8_temporal_join.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_temporal_join.py) · [`test_ontology_alias_lifecycle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_ontology_alias_lifecycle.py)

### O12　开放候选与正式事实分离

**原位优化 · 部分实现**　已实现三种提议策略与原文准入。开放词表生成器由宿主提供，通用语义核验待测。支持开放、引导、严格三种提议模式。原文先持久化，模型提议经唯一引文、值、主体、时态与条件核验。陌生谓词进候选区，不能直接覆盖现行事实。

**验收**　同一句多次出现、工具转述、否定、数值精度、单位、计划改期、冲突均可回溯。分别报告错误接纳和误拒。

**基线**　[`consolidation/atom_extraction.py#L97-118`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/atom_extraction.py#L97-L118) [`#L326-347`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/atom_extraction.py#L326-L347) · [`consolidation/admission.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/admission.py) · [`consolidation/model_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/consolidation/model_extraction.py) · [`providers.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/providers.py)

**回归**　[`test_atom_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_atom_extraction.py) · [`test_model_extraction.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_model_extraction.py) · [`test_atom_admission.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_atom_admission.py) · [`test_atom_temporal.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_atom_temporal.py)

### N04　开放域实体消歧与版本链

**补齐能力 · 待实施**　以来源事件和有效期绑定实体候选。候选、已确认别名和歧义状态分离，合并可逆，必要时回读原文。图谱仅作候选索引。

**验收**　同名不同人、同一实体改名、否认别名、跨用户相似名称和撤权后重建，量化误合并率和漏联率。

**基线**　[`retrieval/entity.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/entity.py) · [`ontology/registry.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/ontology/registry.py) · [`ontology/source.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/ontology/source.py) · [`derived/question_dependencies.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_dependencies.py)

**回归**　[`test_ontology_alias_lifecycle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_ontology_alias_lifecycle.py) · [`test_v8_identity_join_integration.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_identity_join_integration.py)

## F　存储

### D08　合并 PG 命令行范围辅助函数

**替换后删 · 待实施**　三对函数的语法树完全相同。抽到 PG 包内私有模块，移除重复的 _scope_clause、_build_scope、_scope_dict，不引入核心对 PG 的依赖。

**验收**　空范围、部分范围和 SQL 别名的条件、参数顺序、CLI 输出和退出码一致。

**基线**　[`PG/health.py#L80-95`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/health.py#L80-L95) [`#L476-486`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/health.py#L476-L486) [`#L509-519`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/health.py#L509-L519) · [`PG/sensitivity.py#L129-143`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/sensitivity.py#L129-L143) [`#L400-410`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/sensitivity.py#L400-L410) [`#L530-540`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/sensitivity.py#L530-L540)

**回归**　[`PG/test_sensitivity.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_sensitivity.py) · [`PG/test_live_contract.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_live_contract.py)

### D09　双库共用删除集合计算

**替换后删 · 待实施**　把 direct、impacted、dependent、erased 的集合推导抽到共享纯函数，删除两库重复计算。SQL、事务、锁和实际擦除仍归存储适配器。

**验收**　同名异表、父子分区、已归档依赖、重复擦除的影响集合与旧版本逐项相等。

**基线**　[`sqlite.py#L2914-2935`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L2914-L2935) · [`PG/repository.py#L1802-1822`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/repository.py#L1802-L1822) · [`operations/artifact_dependencies.py#L28-106`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/artifact_dependencies.py#L28-L106)

**回归**　[`test_artifact_erasure.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_artifact_erasure.py) · [`test_feedback_forget_propagation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_feedback_forget_propagation.py) · [`PG/test_artifact_erasure_migration.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_artifact_erasure_migration.py)

### D10　双库批量读取准入记录版本

**替换后删 · 待实施**　按同一快照中的记录页批取各版本，分组处理，删逐记录查询。先统计 SQL 数，不改变版本顺序、失效标记和擦除边界。

**验收**　页大小与参数上限一致。同页 1/32/128 条时版本查询数不再随记录数线性增加，跨页集合一致。

**基线**　[`sqlite.py#L2758-2763`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L2758-L2763) · [`PG/admission.py#L392-411`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/admission.py#L392-L411)

**回归**　[`test_admission_sqlite_storage.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_admission_sqlite_storage.py) · [`test_proposal_payload_erasure.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_proposal_payload_erasure.py) · [`PG/test_admission.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_admission.py)

### D11　逐步退役全域依赖扫描

**替换后删 · 待实施**　先验证并复用 claim_sources_event_idx，再补带类型的反向边。回填、追增量、双读比对、切换后，才退役热路径全域物化。保留旧库修复入口。

**验收**　归档再擦除、同 ID 异表、并发写、故障重开，闭包差集必须为空。覆盖证明不完整回退权威扫描。

**基线**　[`sqlite.py#L2820-2868`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L2820-L2868) [`#L3044-3053`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L3044-L3053) [`#L3127-3151`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L3127-L3151) · [`PG/repository.py#L1935`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/repository.py#L1935) · [`operations/artifact_dependencies.py#L28-106`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/artifact_dependencies.py#L28-L106)

**回归**　[`test_artifact_erasure.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_artifact_erasure.py) · [`test_index_recovery.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_index_recovery.py) · [`test_purge_restore.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_purge_restore.py) · [`PG/test_migration_contract.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_migration_contract.py)

### O09　双时态大快照有界读取

**原位优化 · 待实施**　现有 SQL 已按可见性过滤。对大快照使用同事务流式遍历与有界堆。所需状态、冲突、历史来源和权限证明不能被粗暴 LIMIT 截断。

**验收**　与原实现逐项比对有序 ID、版本、引用和未知状态。覆盖同分、边界时刻、旧值被删除与并发更正。

**基线**　[`retrieval/temporal_history.py#L179-208`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/temporal_history.py#L179-L208) [`#L397-421`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/temporal_history.py#L397-L421) · [`kernel.py#L931-965`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L931-L965) · [`PG/temporal_history.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/temporal_history.py)

**回归**　[`test_bitemporal_claims.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_bitemporal_claims.py) · [`test_temporal_precision.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_temporal_precision.py) · [`test_v8_history_routing.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_history_routing.py)

### O13　降低 SQLite 事务与 trace 开销

**原位优化 · 待实施**　拆测无 trace、带 trace 和并发写。Runner 按需创建。仅在确认开销后尝试有界的线程亲和复用，保持事务连接、取消与回滚在同一执行环境。

**验收**　报告 P50/P95/P99、忙错误、活动线程峰值和内存。取消、嵌套、幂等重试及进程退出无泄漏。

**基线**　[`sqlite.py#L121-145`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L121-L145) [`#L192-199`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L192-L199) · [`operations/sqlite_transaction.py#L62-127`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/sqlite_transaction.py#L62-L127) · [`kernel.py#L1025-1054`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/kernel.py#L1025-L1054) · [`retrieval/trace.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/trace.py)

**回归**　[`test_sqlite_async_isolation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_sqlite_async_isolation.py) · [`test_retrieval_trace.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_retrieval_trace.py) · [`test_kernel_lifecycle.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_kernel_lifecycle.py)

### O14　按实际路径优化身份终验

**原位优化 · 待实施**　普通交付读快照与受审身份关联分开测。仅为受审多库路径评估缩短临界区或统一可验证快照。只读一次版本号不足以消除并发间隙。

**验收**　撤权恰在读后、交付前发生时必须阻断。不能证明等价就保留原锁。分别报告忙冲突、超时和响应时延。

**基线**　[`retrieval/sqlite_identity_guard.py#L148-187`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/sqlite_identity_guard.py#L148-L187) · [`retrieval/sqlite_delivery_guard.py#L22-39`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/sqlite_delivery_guard.py#L22-L39) · [`sqlite.py#L2308-2312`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/sqlite.py#L2308-L2312)

**回归**　[`test_v8_identity_join_integration.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_identity_join_integration.py) · [`test_v8_identity_epoch.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_identity_epoch.py) · [`test_v8_delivery_inputs.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_delivery_inputs.py)

### O15　向量索引按模型和代际隔离

**原位优化 · 待实施**　维度分表或物理索引分开。模型、修订、维度、归一化、前缀、切窗版本和 generation 组成逻辑空间。回填期间捕获新写入并向两代传播删除。

**验收**　同维不同模型、变维、迟到写、回滚、撤权全测。同一来源在新旧索引不串读，清除孤立项并验证真实 pgvector。

**基线**　[`PG/vector.py#L32-79`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/vector.py#L32-L79) [`#L110-123`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/vector.py#L110-L123) · [`PG/semantic.py#L45-129`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/src/agent_memory_postgres/semantic.py#L45-L129) · [`retrieval/source_embeddings.py#L27-83`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/source_embeddings.py#L27-L83) · [`retrieval/semantic.py#L43-75`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/semantic.py#L43-L75)

**回归**　[`PG/test_vector.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_vector.py) · [`PG/test_semantic_blocks.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/postgres/tests/test_semantic_blocks.py) · [`test_source_embedding_runtime_isolation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_source_embedding_runtime_isolation.py)

### N03　补可重建的 SQLite 语义索引

**补齐能力 · 待实施**　建议新增可选 SQLite 适配器实现 SemanticIndex，先用精确检索对照，再比较 sqlite-vec。普通安装不自动下载模型、不要求安装扩展。

**验收**　重启可读、同义改写召回、分区隔离、异步迟到写失效、缺扩展受控降级。同预算有效才允许默认启用。

**基线**　[`retrieval/semantic.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/semantic.py) · [`retrieval/source_embeddings.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/source_embeddings.py) · [`operations/index_recovery.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/index_recovery.py) · [`composition.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/composition.py)

**回归**　[`test_source_embeddings.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_source_embeddings.py) · [`test_index_recovery.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_index_recovery.py) · [`test_typed_retrieval_embeddings.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_typed_retrieval_embeddings.py)

## G　长期维护

### O16　按未满足的前提触发补查

**原位优化 · 待实施**　沿用 EvidenceResearchLoop 的预算、停止与缺口机制。只为有新线索且可授权的前提补查。不把每道题变成多轮 Agent。

**验收**　单轮、固定多轮与按需多轮同预算对照。无进展、超预算、撤权终止。记录每次补查的新增证据和答案变化。

**基线**　[`retrieval/evidence_research.py#L215-292`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_research.py#L215-L292) [`#L366`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/evidence_research.py#L366) · [`retrieval/requirement_graph.py#L89-127`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/requirement_graph.py#L89-L127) · [`retrieval/adaptive.py#L222-270`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/adaptive.py#L222-L270) · [`retrieval/question_router.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/retrieval/question_router.py)

**回归**　[`test_evidence_research.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_evidence_research.py) · [`test_v8_wave_budget_integration.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_wave_budget_integration.py) · [`test_v8_requirement_graph.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_v8_requirement_graph.py)

### O17　长期答案增量刷新

**原位优化 · 待实施**　分开内容版本与新鲜度证明。精确记录来源、空范围和授权依赖。无关变更只刷新证明，授权变化先阻断旧结果。

**验收**　全量重算为对照。空范围变非空、擦除、撤权重授及过期发布无误复用。核算每次问答分摊的维护费用。

**基线**　[`derived/question_service.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_service.py) · [`derived/question_dependencies.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_dependencies.py) · [`derived/question_refresh.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_refresh.py) · [`derived/question_erasure.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/derived/question_erasure.py) · [`operations/refresh_policy.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/src/agent_memory/operations/refresh_policy.py)

**回归**　[`test_question_proof_reuse_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_proof_reuse_v7.py) · [`test_question_erasure_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_erasure_v7.py) · [`test_question_dependencies_v7.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_dependencies_v7.py) · [`test_question_history_v71.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/tests/test_question_history_v71.py)

### K06　保留进化包，暂缓默认学习

**保留保护 · 持续保护**　先留存合规的行为与反馈版本，分开检索、写入、技能三类离线学习。阶段 04 未验收前不自动改变线上策略。

**验收**　按用户、任务族和时间隔离，报告成对行动、误翻转、撤权后失效与净收益。旧策略可一键回退。

**基线**　[`packages/evolution/src/agent_memory_evolution/training.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/evolution/src/agent_memory_evolution/training.py) · [`packages/evolution/src/agent_memory_evolution/retrieval_policy.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/evolution/src/agent_memory_evolution/retrieval_policy.py) · [`packages/evolution/src/agent_memory_evolution/skills.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/evolution/src/agent_memory_evolution/skills.py)

**回归**　[`packages/evolution/tests/test_retrieval_policy.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/evolution/tests/test_retrieval_policy.py) · [`packages/evolution/tests/test_source_invalidation.py`](https://github.com/agent-memory-lab/agent-memory/blob/d07fa8e088e90493de1cac5b201bf8881b6c0d52/packages/evolution/tests/test_source_invalidation.py)
