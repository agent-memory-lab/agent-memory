# V8.0.0 任务台账 · 修订 5

2026-12-14　|　[需求与设计](requirements.md) · [实施计划](plan.md) · [架构](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [PR #49](https://github.com/agent-memory-lab/agent-memory/pull/49) · [上次台账](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)

**当前阶段 01 · 可信状态**。[01B 与 01C 回归](phase-01.md)已覆盖历史输入投影、SQLite 受审身份核对及范围版本。V8-16 已覆盖 SQLite 事件清单、显式来源修订与发生时间窗。V8-17、18 已实现受限清单的同库交接，V8-19 已接入 SQLite/MCP，并增加真实 PostgreSQL 原生恢复屏障验收。V8-08 增加版本绑定与真实 PostgreSQL 回归用例。PG 受限清单、独立接收端和真实效果仍待验证。后续阶段保持待验收。编号表示工作项，批次表示实施顺序。历史结果见[前期验证](validation.md)和[12 月 12 日记录](followup-2026-12-12.md)。

## 01　可信状态

| ID | 批次 | 状态 | 验收范围与证据 |
| --- | --- | --- | --- |
| V8-04 | 01A | SQLite 通过 | 原生 SQLite 多轮预算、读取中擦除。正常交付和擦除阻断 2 例通过。 |
| V8-11 | 01A | 回归通过 | 普通事实查询无图也要核对所有 Reader 输入。单轮、多轮删除未引用来源后均不得交付，保留引用丢失的错误原因。 |
| V8-12 | 01A | 回归通过 | 同一需求同时出现在支持和缺口时，必须在规划、推理和发出答案前拒绝。不同需求允许正常补查。 |
| V8-13 | 01A | 显式启用 | 已接入零模型 Reader、宿主声明的依赖图、请求级证明。覆盖限额、循环依赖、缺少前提和证据撤回。证明禁止作为跨请求授权。 |
| V8-05 | 01B | 部分实现 | [时间连接](../../../src/agent_memory/retrieval/temporal_join.py)和[身份连接](../../../src/agent_memory/retrieval/identity_join.py)仅覆盖受限场景。[Orion 注册事实回放](../../../tests/test_v8_orion.py)覆盖更正、幂等重放、跨会话隔离和擦除。仍需通用四时态编译及全输入隔离。 |
| V8-14 | 01B | 部分实现 | [日期复算](../../../tests/test_v8_verified_days.py)显式启用后逐项绑定日期前提，拒绝交换引用、缺失日期与错误的 999 天。待扩展至其他算子和完整历史链路。 |
| V8-15 | 01B | 部分实现 | [SQLite 三库输入与交付检查](../../../src/agent_memory/retrieval/sqlite_identity_guard.py)、[历史输入隔离](../../../tests/test_v8_historical_projection.py)及[视图路由](../../../tests/test_v8_history_routing.py)通过本轮验证。尚缺外部审批活性、摘要与缓存历史隔离、其他后端对等覆盖。 |
| V8-16 | 01C | SQLite 部分实现 | [身份索引](../../../tests/test_v8_identity_epoch.py)、[范围版本](../../../tests/test_v8_census_epochs.py)、[来源修订](../../../tests/test_v8_census_revision_inputs.py)和[时间窗](../../../tests/test_v8_census_windows.py)覆盖同值恢复、幂等重放、并发冲突、跨窗更正和输入隔离。清单恢复接入 V8-19；其他身份库恢复、外部授权同步、大规模代价及 PostgreSQL 待验收。 |
| V8-17 | 01C、01D | SQLite 部分实现 | [登记](../../../src/agent_memory/retrieval/sqlite_census_delivery.py)与[受限交付](../../../src/agent_memory/retrieval/sqlite_census_handoff.py)共用一次复算。授权、准备、登记与接收在提交前复查外部清单。同库丢确认重试只登记一次。独立发送端、外部授权、其他回答类型和 PG 待验收。 |
| V8-08 | 01C | 已实现子集 | [向量检索](../../../packages/postgres/src/agent_memory_postgres/semantic.py)按模型、权限范围、内容和版本核验。新增[旧表迁移、迟到回写与并发](../../../packages/postgres/tests/test_vector.py)和[跨实例授权撤回重授](../../../tests/test_source_embedding_runtime_isolation.py)。真实 PG 结果按对应提交 CI 记录。跨库孤立向量治理与规模代价待验收。 |
| V8-18 | 01D | 同库试点 | [交接回归](../../../tests/test_v8_census_handoff.py)覆盖单请求单角色、双方授权、进程重启、去重、过期、更正和恢复。仅暴露受限聚合值与证明摘要。独立接收库、多来源权限交集、反证与分歧传播待验收。 |
| V8-19 | 01D、01F | 双后端原生子集 | [SQLite 门禁](../../../src/agent_memory/operations/sqlite_restore_readiness.py)及 [PG 门禁](../../../packages/postgres/src/agent_memory_postgres/restore_readiness.py)复用删除日志和持久恢复代次。PG 专项覆盖真实 pg_dump 备份、缺失修订、空登记分区、双连接、进程退出、在途结果、typed/forget 提交终验、重复读默认配置与过时重放回滚，见[本批验证](phase-01.md)。SQLite 同步补重放事务内代次与清单检查。PG census 授权与票据轮换、独立队列和完整跨角色链路仍待验收。 |

## 02—04　质量、成本与迁移

| ID | 阶段 | 状态 | 交付与验收 |
| --- | --- | --- | --- |
| V8-01 | 02 准备 | 协议通过，材料待核 | [预检工具](../../../experiments/public_longmemeval/v8_preflight.py)与 [11 项回归](../../../experiments/public_longmemeval/tests/test_v8_preflight.py)检查文件身份、50/450 切分与中立编号。原始数据、无标签输入、冻结候选、费用账本未核实，历史控制未复现。见[运行记录](phase-02-preflight.json)。 |
| V8-02 | 02 | 待实测 | Anchored Portfolio 与仅评测器可见的可行上界。固定候选和预算，不引入多轮。按计划报告逐题修复、退化及配对区间。 |
| V8-03 | 03 | 部分实现 | 现有按轮预算、准入和无进展恢复。仍需与单轮、固定多轮在同一全局预算比较正确率、调用和 P95。 |
| V8-06 | 03 | 部分实现 | 测充分性、矛盾、精度、开放缺失、封闭枚举及拒答。补查必须可归因于缺失前提。 |
| V8-07 | 03 | 待验收 | 长期问题按依赖失效，分开测原文、缓存、增量与仅刷新证明。纳入空范围、维护费用、撤权和过期发布。 |
| V8-10 | 04 | 待实施 | 先回放，后分开测试技能、写入蒸馏、检索 GRPO 和动态记忆向量。越权动作不可选，版本可停用、删除后可重建。 |
| V8-20 | 04 | 待实施 | 冻结历史对与无关变化对照。分别测成对记忆、成对行动、误翻转和净收益，按用户、任务族、时间和工具版本留出。 |
| V8-09 | 02—04 | 待独立验收 | 同协议比较 BM25、Hindsight、Mem0、Graphiti 与强基线。记录 LongMemEval、LoCoMo、BEAM 两档原分、成本、P95。97% 和 60% 是目标。 |

## 登记规则

新增项从 V8-11 起编号。保留原 V8-01 至 V8-10 的工作范围和[历史状态](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)。每次提交同步补充对应测试、实际运行环境与失败样本。局部通过、完整 CI、真实后端并发和独立质量验收分别记录。当前没有本次修订的端到端质量或成本数据。
