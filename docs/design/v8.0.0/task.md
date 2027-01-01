# V8.0.0 任务台账 · 修订 11

2026-12-16　|　[需求与设计](requirements.md) · [实施计划](plan.md) · [架构](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [PR #49](https://github.com/agent-memory-lab/agent-memory/pull/49) · [上次台账](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)

## 预算选证和模型诊断

[四组对照与失败复盘](compact-evidence.md) · P0 四路选证和真实 Reader 开发测试已运行，限定条件只提供保留提示。P1 已有问题分解接口、完整事件压缩、多语种部署、写后索引与授权别名解析。精细引文压缩、自动跨事件推断、持久实体归并和正式 QA 仍待验收。

## R11 后续 · N03 精确语义召回

[SQLite 语义索引、接入和验证](sqlite-semantic-n03.md) · [专项测试](../../../tests/test_v8_sqlite_semantic.py)

2026-12-16 新增[真实 E5 部署与整条事件交付](sqlite-semantic-n03.md#跨窗口召回与完整事件交付)，按需启用。两路使用相同修订的原文，语义按窗口最高分归并，同一事件只占一项。已测试跨窗口、重复命中、票据、冲突、超预算与擦除。[E5 CPU 合成开发对照](https://github.com/agent-memory-lab/agent-memory/actions/runs/49700276947)中，词法与混合的完整原文交齐分别为 12/16、16/16。交付内容 token 估算增加约 70%，仍为可选策略。尚未验收超过 4096 字的整轮、多语言嵌入与独立留出问答。

2026-12-16 已实现[可选批量精确扫描](sqlite-semantic-n03.md#同机对照)。1 万事件、32 并发合成索引查询 P95 从 4158.75 ms 降至 168.01 ms，64 个不同查询的前 8 名全部符合独立穷举。待验真实负载与端到端问答。

前批已完成单区间普通事件的持久化、独立语义候选、按前缀和代际隔离、迟到写入失效与归档擦除联动。SQLite 与 PostgreSQL 相关回归 668 项通过，无跳过。向量索引本身仅适配 SQLite。后续验证长文本跨区间选证、真实嵌入模型、自动回填、加速索引和并发下的质量与时延。

## 修订 11 · 交付与待验收项

[架构图](architecture-r11.md) · [代码变更](code-actions-r11.md) · [执行证据](runtime-r11-validation.md)

| 编号 | 已实现的边界 | 后续验收 |
| --- | --- | --- |
| R11-A | 冻结 [cf8059a1](https://github.com/agent-memory-lab/agent-memory/commit/cf8059a19c3b14173ae9b3af15eed6faccb0d230) 对照，QA 归因绑定计划与执行指纹 | 完整留出集、同预算、同模型和独立判分 |
| R11-B | 进程内 SDK 新旧入口执行同一运行时的限额和路由，可信归并限定宿主 | 跨进程恢复和跨存储重试仍需独立验证 |
| R11-C | 五角色执行、分发授权、计量回调、并发和超时 | 校准真实供应商计费和推理用量，按子任务报告有效成功率 |
| R11-D | 完整单事件优先分配，独立约束搜索与小规模穷举对照 | 跨窗口原文、冲突关系、定向补查及同池留出 QA |
| R11-E | 受管开放提议、三种模式、精确引文及发布前撤权 | 真实多语种抽取、消歧和增量归并质量 |
| R11-F | SQLite 准入历史批读和删除闭包回归 | 双库依赖反向边、锁与并发剖析、大规模内存和 P95 |
| R11-G | 仅更新证明的安全条件，离线策略成对比较 | 对照全量重建，核算工作量与错误复用。暂不训练或部署 |

## 修订 10 新增工作

[接口与责任边界](architecture-r10.md) · [代码去留与门槛](code-actions-r10.md) · [本批验证](runtime-r10-validation.md)

| 编号 | 已交付 | 后续验收 |
| --- | --- | --- |
| R10-A | 两个私有包装已删除，建立基线与去留清单 | 保持旧导入和恢复回归。每个后续删除项单独验证 |
| R10-B | [入口与版本回归](../../../tests/test_v8_runtime_spine.py) | SDK 委托、跨存储待办重启、完整双库覆盖、补查预算 |
| R10-C | [五角色与子任务路由](../../../tests/test_v8_model_routing.py) | 在冻结提议、时间、冲突样本上分别登记真实模型成绩，并核对费用、时延和取消 |
| R10-D | [按需检索与删除后终验](../../../tests/test_v8_hybrid_routing.py)，已复算独立六组实验 | 固定融合池归因剩余 15 个轮次。盲选器不见标签，独立留出和 Reader 通过后再改变默认 |
| R10-E | [三种提议与准入策略](../../../tests/test_v8_extraction_modes.py) | 接开放词表生成器，两库复核，度量误接纳、误拒、实体误联和更正 |
| R10-F | 依赖、锁、向量代际与压测方案 | 逐批实施，先双读比对并演练撤权、删除、回填与回滚 |
| R10-G | 沿用阶段 03、04 | 长期问题分开内容和证明版本，学习与线上发布隔离 |

台账中的“已交付”只覆盖上列范围。旧批次的双库成绩和本批的 SQLite 结果分别记录。


**当前阶段 01 · 可信状态**。[dev/v8](https://github.com/agent-memory-lab/agent-memory/tree/dev/v8) 已接收 PR #49，后续按该分支核对。01F 和 01G 已覆盖 SQLite 与 PostgreSQL 原生恢复、现行来源修订、范围失效及受限登记。[联合回归](phase-01g-validation.json)按同一次测试运行计数。[01H](phase-01h-validation.json) 已验证同库单角色交接。[MVP 示例](../../../examples/v8_mvp.py)已接通写入、更正、历史引用、受限复核和撤权。V8-22 已将遗忘后写入引起的错误引用固定为回归。每批按[复核步骤](plan.md)复跑旧模块并检查新反例。[PR #78](https://github.com/agent-memory-lab/agent-memory/pull/78) 已合入显式独立接收原型。跨主机故障隔离、外部授权、检查点后写入恢复和真实效果待验。历史结果见[前期验证](validation.md)与[12 月 12 日记录](followup-2026-12-12.md)。

## 01　可信状态

| ID | 批次 | 状态 | 验收范围与证据 |
| --- | --- | --- | --- |
| V8-22 | MVP 回放 | 双库功能回归通过 | [历史重启与 PR 回放](../../../tests/test_v8_mvp.py)和[双时态测试](../../../tests/test_bitemporal_claims.py)覆盖擦除、归档、重开、再次更正、部分来源清理和超限回滚。[本批记录](phase-01-replay-validation.json)包含分模块结果。真实业务对话效果待验。 |
| V8-21 | MVP | 双库功能回归通过 | [可运行示例与双库契约](../../../tests/test_v8_mvp.py)核对更正、引文、跨分区隔离、回滚、重试、归档、擦除、授权与撤权。统计仅覆盖注册入口写入的更正来源。见[本批证据](phase-01-mvp-validation.json)。后续通过 V8-22 复核。 |
| V8-04 | 01A | SQLite 通过 | 原生 SQLite 多轮预算、读取中擦除。正常交付和擦除阻断 2 例通过。 |
| V8-11 | 01A | 回归通过 | 普通事实查询无图也要核对所有 Reader 输入。单轮、多轮删除未引用来源后均不得交付，保留引用丢失的错误原因。 |
| V8-12 | 01A | 回归通过 | 同一需求同时出现在支持和缺口时，必须在规划、推理和发出答案前拒绝。不同需求允许正常补查。 |
| V8-13 | 01A | 显式启用 | 已接入零模型 Reader、宿主声明的依赖图、请求级证明。覆盖限额、循环依赖、缺少前提和证据撤回。证明禁止作为跨请求授权。 |
| V8-05 | 01B | 部分实现 | [时间连接](../../../src/agent_memory/retrieval/temporal_join.py)和[身份连接](../../../src/agent_memory/retrieval/identity_join.py)仅覆盖受限场景。[Orion 注册事实回放](../../../tests/test_v8_orion.py)覆盖更正、幂等重放、跨会话隔离和擦除。仍需通用四时态编译及全输入隔离。 |
| V8-14 | 01B | 部分实现 | [日期复算](../../../tests/test_v8_verified_days.py)显式启用后逐项绑定日期前提，拒绝交换引用、缺失日期与错误的 999 天。待扩展至其他算子和完整历史链路。 |
| V8-15 | 01B | 部分实现 | [SQLite 三库输入与交付检查](../../../src/agent_memory/retrieval/sqlite_identity_guard.py)、[历史输入隔离](../../../tests/test_v8_historical_projection.py)及[视图路由](../../../tests/test_v8_history_routing.py)通过本轮验证。尚缺外部审批活性、摘要与缓存历史隔离、其他后端对等覆盖。 [#52 基线探针](https://github.com/agent-memory-lab/agent-memory/pull/52) 已合入并验证 5 个真实存储用例；[原生成对读取](../../../tests/test_v8_native_fact_pair.py) [#53](https://github.com/agent-memory-lab/agent-memory/pull/53) 已合入，双库新增 6 项全部通过（V8 386/386），验证同一事务读取两个完整字段及并发后刷新。本批增加同快照[原生来源身份校验](../../../tests/test_v8_registered_source_origin.py)，待 CI 验证；区分普通事实 literal_value 与注册写入的真实字段绑定。尚未接入联合日期作答和最终证明。 |
| V8-16 | 01C、01G | 双后端清单子集 | [共享规则](../../../src/agent_memory/retrieval/census.py)与[PG 清单测试](../../../tests/test_v8_postgres_census.py)覆盖显式来源、半开窗、空父分区、同值重建与预算。受审[身份索引](../../../tests/test_v8_identity_epoch.py)仍限 SQLite。 |
| V8-17 | 01C、01D、01G | 双后端受限登记 | [SQLite](../../../src/agent_memory/retrieval/sqlite_census_delivery.py) 与 [PG](../../../packages/postgres/src/agent_memory_postgres/census.py) 对单项计数或空结果执行准备与提交。并发、撤权重授、失效票据、丢确认、重试均已覆盖。外部授权和自由文本交付待验收。 |
| V8-08 | 01C | 已实现子集 | [向量检索](../../../packages/postgres/src/agent_memory_postgres/semantic.py)按模型、权限范围、内容和版本核验。新增[旧表迁移、迟到回写与并发](../../../packages/postgres/tests/test_vector.py)和[跨实例授权撤回重授](../../../tests/test_source_embedding_runtime_isolation.py)。真实 PG 结果按对应提交 CI 记录。跨库孤立向量治理与规模代价待验收。 |
| V8-18 | 01E、01H、01I、01J | 同库子集及显式独立接收原型 | [交接](../../../tests/test_v8_census_roles.py)、[故障回归](../../../tests/test_v8_census_handoff.py)及[独立接收与重启恢复](../../../tests/test_v8_independent_census_receipt.py)。跨主机故障域与宿主检查点后的写入仍待验证。 |
| V8-19 | 01D、01F、01G | 双后端原生子集 | [SQLite 门禁](../../../src/agent_memory/operations/sqlite_restore_readiness.py)及 [PG 门禁](../../../packages/postgres/src/agent_memory_postgres/restore_readiness.py)复用删除日志和持久恢复代次。PG 专项覆盖真实 pg_dump 备份、缺失修订、空登记分区、双连接、进程退出、在途结果、typed/forget 提交终验、重复读默认配置与过时重放回滚，见[本批验证](phase-01.md)。SQLite 同步补重放事务内代次与清单检查。PG 恢复轮换票据并关闭授权，保留请求历史。独立队列和完整跨角色链路仍待验收。 |
| V8-24 | 01 无词项查询隔离 | R11 独立迁移，真实双库 CI 待验 | 复用旧 [PR #59](https://github.com/agent-memory-lab/agent-memory/pull/59) 的最小检索边界；非空无词项不是浏览，保留显式状态、注册点读、独立语义通道。见[新基线验收](phase-01-lexical-boundary.md)。 |
| V8-25a | 01 普通事件幂等 | 双库功能回归通过 | [同键冲突与原样重试](../../../tests/test_v8_event_retry.py)核对抽取前、事务内、MCP、工具结果、作用域和遗忘后重放。详见[复现记录](phase-01-event-retry.md)。V8-25b 跨范围块删除已复现，精确块授权及回执见 V8-25b2 |
| V8-25b1 | 01 删除选择器 | 已同步 e2b86fb9，当前提交 CI 待验 | [删除选择器及目标快照](phase-01-forget-selector.md)要求两类选择器互斥、严格布尔和不可变 ID 快照。双库真实路径、旧待办保护和调用方迁移须按新提交验收；跨范围块授权和回执见 [PR #62](https://github.com/agent-memory-lab/agent-memory/pull/62)。 |
| V8-25b2 | 01 块授权与删除 | 旧基线双库及接口回归通过；R11 集成待验 | [精确分区、类型和审计](phase-01-block-authority.md)覆盖共享块授权、整域归档控制、零影响回执和输入边界。原批 13 个接口反例及 290 项回归通过；R11 同步后需重验完整 CI、历史备份及非块写入授权。 |

## 02—04　质量、成本与迁移

| ID | 阶段 | 状态 | 交付与验收 |
| --- | --- | --- | --- |
| V8-01 | 02 准备 | 对照复现，账本待核 | [初次预检](phase-02-preflight.json)后核实原始数据和无标签输入。50/50 组候选与 100/100 组交付匹配。保留[独立校验](../../../experiments/public_longmemeval/v8_selection.py)，不启用付费评测。 |
| V8-02 | 02 | 开发集回放，效果待验收 | [可行上界与五组消融](phase-02-window-replay.md)表明 12 道题在现有预算内可交齐。交替选证使 35/44 题证据齐全，但知识更新题出现退化，较 BM25 的配对区间跨零。先核验候选再分配预算已通过合成日期冲突反例。真实来源选择与 Reader 待验收，默认策略不变。 |
| V8-03 | 03 | 部分实现 | 启用按轮预算时，补查预留读取及终验调用。2026-12-23 云端 Python 3.13 下[SQLite 反例](../../../tests/test_v8_wave_budget_integration.py)由预算耗尽转为成功交付，扩展回归 119 项通过，1 项真实 PostgreSQL 用例因无连接跳过。仍需与单轮、固定多轮在同一全局预算比较正确率、调用和 P95。 |
| V8-06 | 03 | 部分实现 | 测充分性、矛盾、精度、开放缺失、封闭枚举及拒答。补查必须可归因于缺失前提。 |
| V8-07 | 03 | 待验收 | 长期问题按依赖失效，分开测原文、缓存、增量与仅刷新证明。纳入空范围、维护费用、撤权和过期发布。 |
| V8-10 | 04 | 离线原型 | 已接入[技能回放](../../../experiments/public_longmemeval/v8_skill_replay.py)，撤权后回退并按剩余来源重建。后续分别验证技能、写入蒸馏、检索 GRPO 和动态记忆向量。越权动作不可选，版本可停用、删除后可重建。 |
| V8-20 | 04 | 合成回放 | 2026-12-23 云端 Python 3.13 下[技能](../../../experiments/public_longmemeval/tests/test_v8_skill_replay.py)与策略回放共 26 项通过，真实迁移待验收。冻结历史对与无关变化对照。分别测成对记忆、成对行动、误翻转和净收益，按用户、任务族、时间和工具版本留出。 |
| V8-09 | 02—04 | 待独立验收 | 同协议比较 BM25、Hindsight、Mem0、Graphiti 与强基线。记录 LongMemEval、LoCoMo、BEAM 两档原分、成本、P95。内部目标为 LongMemEval、LoCoMo 各 97%，BEAM 1M ≥93%、10M ≥88%（分档原始平均分）。达标后仍须同协议独立验证领先性。 |

## 登记规则

新增项从 V8-11 起编号。保留原 V8-01 至 V8-10 的工作范围和[历史状态](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)。每次提交同步补充对应测试、实际运行环境与失败样本。局部通过、完整 CI、真实后端并发和独立质量验收分别记录。当前没有本次修订的端到端质量或成本数据。

### V8-26 · Reader 开发诊断补充（待 CI）

基于 `f31d9e8b`（#69 已合入）。旧报告先计输入超限再跳过候选及交付归因。`reader-probe/2` 保留旧互斥计数供历史对照，新增独立观察、逐题匿名序号、首个可观察失败、所有尝试的 prompt token 与实际生成输入 token。候选未交齐不代表预算内可行；未运行 Reader 的词项命中记 null，词项命中不是语义 QA。存储保真、预算可行性、正式答案正确率仍未观察。无默认策略变更，无留出集或付费调用。新增反例见 `tests/test_v8_reader_probe_observations.py`，待 core / postgres-live / 完整 CI 验证；真实 Reader 重跑及同池选证与排序消融另验。回退本批仅还原诊断与对应测试、台账清单。

### V8-02 · 候选深度与长轮次准入诊断（待真实评测）

[诊断协议与回退](phase-02-candidate-depth.md)。同一 BM25 排名按 8/16/32/64 深度比较原始候选、4096 字符静态准入、有限补位。冻结后才评分，明确区分召回缺失、长度排除和补位收益。云端局部专项 6/6；真实开发集、原生存储校验、Reader 与完整 CI 仍待验收。无模型调用，无默认策略变更。

追加：5ab6dde1 专用工作流通过，Top-64 排名覆盖 76/79、41/44，四档长度过滤未损失标注轮次。下一步 [原生候选阶段追踪](phase-02-candidate-depth.md) 比较默认 1200 估算 token 组包与显式独立候选 cap；真实 SQLite 回放待新提交 CI。

2026-12-21 同步 `9c3fcb35`：保留 #73 的 BEAM 分档目标与 #62 的块授权条目。历史专用工作流 50063812891 已完成 50 道开发题原生 SQLite 回放（44 道非拒答、79 个标注轮次）：默认 Top-8 候选 60/79，组包与终验 57/79；显式候选 Top-8 为 60/79，Top-64 为 76/79，完整 41/44。均非严格 256 Token 的问答正确率。新 SHA 的 CI、容器及专用回归待验；不启用默认策略，不访问留出答案或进行付费模型调用。

### 2026-12-23 · 03/04 · 限额与迁移对照

03 在继续补查前计入现有 Reader 输入、适配器开销和输出预留。SQLite 两种日志模式下，原先第三次检索耗尽预算，现两次检索后交付并复核。扩展回归 142 项通过，22 项真实 PostgreSQL 因缺少连接跳过。

04 离线技能要求同一记忆状态和同一可选动作集合下有独立的自主选择。强制唯一动作不提供支持，跨集合反例仍否决。拒绝重复留出前缀。offline-skill/2 需重新冻结指纹，技能和策略合成回放 30 项通过，真实迁移待验证。

### 2026-12-23 · 03/04 · 失效重查和跨任务影子回放

03 [OpenProofRefresh](../../../src/agent_memory/retrieval/proof_refresh.py) 在单事件循环内接收宿主显式失效通知，阻止后续调用和过时交付。下次请求在独立预算内重新取证。真实 SQLite 测试覆盖擦除、空范围、替换、并发新增冲突及检索中失效。扩展回归 146 通过，22 项未配置 PostgreSQL 跳过。无持久变更订阅。

04 [capture_native](../../../experiments/public_longmemeval/v8_native_skill.py) 从 SQLite 实际检索形成经授权版本约束的离线试验。行程、图书任务用于训练，物流和会议各找回一个字段，缺字段任务空查一次。撤销授权后回退。35 项通过，包含 5 个受控实库用例。工具版本仅按标签隔离，未用业务轨迹，尚不能推断生产收益。

### 2026-12-23 · 03/04 · 自动变更检测和跨版本迁移

03 显式启用 [SQLiteProofWatch](../../../src/agent_memory/retrieval/sqlite_proof_refresh.py) 在库内安装 12 张源表的 36 个触发器。每次 next_change(polls=20) 最多轮询 20 次、每次间隔 50 毫秒、至多重查一次。库级保守失效，写入回滚与检索日志不触发。外部权限、时间和恢复仍需通知。5 项新增测试重复三轮通过。

04 固定本批实验代码，在两个独立 Python 3.13 环境以 [v8_transfer_probe](../../../experiments/public_longmemeval/v8_transfer_probe.py) 的 freeze 与 verify 子命令通过管道传递冻结技能。将 PYTHONPATH 分别指向 4d2903f4 和 851e0529 的 src，需 pytest 和启用断言。两端检查 kernel.py、question_packing.py 摘要。受控五组任务中，目标端原生 retrieve 找回 4 项，契约接口单查 1 项，契约内置补查与迁移策略均 3 项、9 次检索、26 次循环调用、字段 JSON 共 679 字节。长字段超出每次 256 字节限制。相对内置补查无增益，不启用。未测生产数据。

### 2026-12-23 · 03/04 · 分区失效与长字段补查

03 显式打开 SQLiteProofWatch 时登记至多 16 个可见分区。4 次不可见分区事件追加对照，读取 4→0 次，研究调用 20→0 次。共享祖先新增仍重查，删除、更新、身份碰撞和异常键保守处理。仅适用原生写入。扩展回归 155 通过，22 项真实 PostgreSQL 缺连接跳过。

04 受控实库 7 项新任务，每次字段传输 256 字节上限。明文 JSON 自动补查找回 2 项，可逆压缩后 4 项，迁移加重复抑制同为 4 项，检索 13→12。严格拒绝截断结果和训练，无法压入预算的字段仍不交付。预算仅为传输字节，非模型输入。收益分别来自无损编码和去重，不据此启用学习策略。44 项通过，另在 #71 复测长字段与消融。

### 2026-12-23 · 03/04 · 更新删除范围、分段与补查字段选择

03 同一 SQLite 下四个不可见范围各更新、删除一次，Reader 8→0，研究调用 40→0。共享范围、跨区移动、异常键和关联依赖仍需失效。测试覆盖旧触发器迁移，未测端到端时延。

04 每个字段传输包最多 256 字节，单题累计最多 512 字节，双段头计入。6 个受控样例中原无损压缩加去重 1/6，分段加去重和迁移均 3/6，都是 11 次检索。拒绝丢段或无法无损装入的值。按字节计费的实验不等价于模型 token 预算。

独立的 test_learned_field_route_vs_both_fixed_routes_and_drift 用 8 个训练任务交替试用两个经宿主认可的等义字段名，冻结后在 7 个不同任务上比较，同样每题 2 次真实检索。固定规范名与固定别名各找回 3/7，学习策略 4/7。相对规范名增加 2 项、退化 1 项；两个命名漂移样例均失败。构造样例仅验证选路机制，未达到生产启用门槛。撤销支持后回退。

### 2026-12-23 · 03 / 04 · 决策日志预算与字段漂移对照

03 有决策日志时，两次获取与候选交付需要三次额外日志调用。原先 7 至 9 次上限均过早缩小首轮并耗尽预算。SQLite 回归在这三档均保留完整首轮，6 次内完成终验，10 次仍可两轮。

04 新增可选的宿主等义字段联合补查。相同 7 个构造任务各检索 14 次，固定主名、别名、学习选路、联合补查分别取回 3、3、4、6 项。后者是确定性对照，出现命名漂移时也有收益，但循环总调用从学习选路的 40 增至 46。仅验证可见范围内冲突，不能据此宣称全库无冲突或学习策略胜出。


### 2026-12-23 · 04 · 不完整首轮状态隔离（待 CI）

离线字段选路将首轮截断或不完整状态标为 unknown（无可迁移状态摘要）；完整可见状态升级 field-gap/2、alias-route/2，旧策略不跨状态版本生效。缺证与截断不再共享学习键。不完整前缀回退宿主批准的确定性补查（无别名为 followup，有别名为 canonical），仍受原合同预算和权限限制，不等于全库无证据。新增状态单测、原生 SQLite 首轮部分来源注入和导入规则的 unknown 防护测试；独立状态投影探针 8 项通过，完整仓库和 SQLite 集成、真实跨任务迁移及成本退化待 CI/独立验收。默认运行策略未变，学习仍为离线影子试验，不使用答案标签或留出集。

### 2026-12-23 · 03/04 · 原生部分检索及训练隔离回归（待 CI）

新增真实 SQLite semantic_backend_unavailable 与 native 定向补查正对照；核对无进展停止、未交付不暴露原证据、调用上限。当前按波预算只接纳 native-only，未把语义失败自动转路写入已验能力。新增真实 SQLite 查询结果上的 transport partial_reason 注入测试，首轮/补查轮分别对训练/评估拒绝生成 NativeTrace；不同于仅对截断完整性谓词的旧注入。6 项新增参数化用例待 CI，不计入已通过。无生产默认改动、答案标签、留出集或学习启用。


### 2026-12-24 · 03 · 语义后端不可用时的有限授权路由回退（待 CI）

在原生 EvidenceResearchLoop 增加显式 allow_unavailable_route_fallback（默认 false），仅对当前单事实、受 Guard 保护的开放研究启用：已审核缺口的 semantic 返回明确 semantic_backend_unavailable 且无新增证据/回执时，若合同允许尚未尝试的 native 路由、剩余轮次/调用/模型/传输下界允许，则下一轮按同一 requirement.search_text 定向补查。保留原始合同、唯一证据总量、所有 Session.call 限额及 Reader 前后 Guard，不改 restricted census、历史、图/身份/日期验证或外部 planner 路径；普通无进展不自动切路。将原真实 SQLite 2 项对照扩为 6 项，新增启用正对照、无 native 授权、轮次不足、调用不足，核对调用与 reservation。验收 python -m pytest -q tests/test_v8_wave_budget_integration.py -k actual_unavailable_route；完整双库、真实成本/时延与四阶段集成待当前 SHA 验证。未启用默认、未训练、未使用标签/留出集。回退本批循环、回归及台账指纹。

### 2026-12-24 · V8-03 · 多义务语义不可用的逐项回退（待 CI）

在 #80 已通过单事实双库回归的显式回退上，按请求保留真实 semantic_backend_unavailable 且无新证据或覆盖回执的缺口；仅当前开放、全 fact、原生 Guard、无外部 planner/graph/identity/日期验证，且每项合同授权 native 时启用。每次只安排一个仍未满足、未尝试的缺口，先验轮次、调用、模型及传输下界；有其他缺口取得进展时先重新评估，再决定是否回退，避免一条证据已覆盖多义务仍重复查询。保持原始合同、最终 Guard 和总量约束，默认关闭。新增真实 SQLite 六个参数化测试：两项独立、同一证据覆盖两项、同波部分成功、未授权、轮次不足、终验前擦除。复现 python -m pytest -q tests/test_v8_wave_budget_integration.py -k 'actual_unavailable_route or multiple_unavailable_fact_gaps'。当前提交测试尚未运行，真实双库、调用/成本/P95及生产启用另验；未训练、未使用标签或留出集，不启动付费模型。回退本批循环、回归及台账指纹。


### 2026-12-24 · V8-10 / V8-20 · 强确定性撤销回退（待 CI）

保留旧 choose 兼容接口与 offline-skill/2 指纹；增加 propose 区分经过指纹、授权、时间、暴露和状态核验的真实学习动作与无适用规则（None）。受控 SQLite 等义字段迁移回放新增显式 strong_fallback，必须同时批准 include_joint；无适用规则、撤销、未知状态或首轮 stop 时独立执行原有强确定性联合查询，不读取对照组结果决定动作，不增加单臂调用或传输上限。旧回放默认行为保持不变。新增 proposal 反例及原七族回放的授权、撤销、未批准联合对照断言。复现 python -m pytest -q experiments/public_longmemeval/tests/test_v8_skill_replay.py experiments/public_longmemeval/tests/test_v8_native_skill.py 。当前 SHA 实际测试、独立迁移净收益、真实成本和 P95 均待验证；无生产默认改动、训练标签、留出访问或付费推理。回退本批实验代码、测试及台账指纹即可。

### 2026-12-24 · V8-10 / V8-20 · 已授权学习动作的反证保护（待 CI）

strong_fallback 原先仅保护无规则、撤销和 stop；获批准的单字段动作仍可能遗漏等义字段反证。显式强控制模式现独立执行同预算的联合查询，不允许任何学习提案替代共同反证义务；第三臂为受保护的确定性控制而非学习收益。旧单路学习回放仅作离线诊断，默认生产行为不变。复用八个训练任务，在两个独立冲突任务族分别核验已批准 alias/canonical 提案、强控制拒绝确认、撤销后的同一回退以及两轮/512 字节预算；真实 SQLite 测试待 CI，不能据此推断全库无冲突或学习净收益。复现 python -m pytest -q experiments/public_longmemeval/tests/test_v8_native_skill.py -k learned_field_route_vs_both_fixed_routes_and_drift 。未使用基准标签、留出集或付费推理。回退本批实验、回归及台账指纹即可。

### 2026-12-24 · V8-10 / R11-G · 长期证明刷新成对资源诊断（待 CI）

新增同一真实 SQLite 已提交变更序列的独立全量重查与分区 watch 对照，覆盖初始、不可见分区追加/更新/删除、可见同值更新、新增反证、擦除反证与宿主失效。两臂共享固定问题及预算，实际结果逐步比对，跳过仅表示没有新结果，绝不授权复用。预期 Reader 次数 8→5、预算化调用减少 15；真实测试结果待 CI，保留逐步调用、预留 token 与单次耗时，计量不是实际模型费用或 P95。相关同值写仍完整重查，未实现仅更新证明，默认策略不变。复现 python -m pytest -q -s tests/test_v8_proof_refresh.py -k paired_watch_vs_full_requery 。回退该测试和台账指纹即可。未使用开发/留出答案或模型推理。

### 2026-12-24 · V8-10 / R11-G · 成对合同身份修复（待 CI）

原 3e84be93 的 Core/PG 均在配对测试首个合同指纹断言失败（CI 51495993838）。MemoryQuery 默认生成随机 request_id，分别构造合同会改变完整指纹。测试夹具允许复用首臂冻结合同，仍独立创建 loop、graph、Reader 记录和运行 attempt/call ID；保留原指纹相等、独立证明及全部资源/反证断言，不改变生产代码或门槛。当前修复待新 SHA CI，未测调用节省、未用模型或留出集。

### 2026-12-24 · V8-03/O17 · 注册长期问题同清点配对（待 CI）

复核 R11 现有 `QuestionService._proof/_generation_guard/_baseline` 与 `question_materialize`：注册问题已实现受严格连续授权/变更日志约束的 proof_reuse；开放问题 OpenProofRefresh 刻意不缓存正文和旧证明，两者不可混同。本批仅补独立全量 oracle 配对测试：真实 store 同一所有权问题、当前清点/权限/范围/快照，对谓词无关变更、连续续权、撤权再授权分别比较原优化分支和禁用优化的纯 full 计算，核对业务值/结构/反证支持摘要、当前验证清单、覆盖和安全指纹。只允许真实未修改快照的原分支发布；撤权读取拒绝，再授权重新生成。要求前两种 proof_reuse 的实际语义组计算为零、full 有正数；再授权两路均 full。记录脱敏 groups/prepare_ns 到 JUnit（仅算子时间，非端到端/P95/模型账单）；不改生产逻辑，不启动模型或使用留出。复现 python -m pytest -q tests/test_v8_question_refresh.py -k registered_proof_reuse_against_same_census_full_oracle。当前 SHA 双后端结果待验；开放问题真正 proof-only 切勿通过旧答案缓存绕开当前范围或连续授权。

### 2026-12-24 · V8-20 · 受保护学习提案观测（待 CI）

strong_fallback 之前实际未调用学习策略。本批在固定首轮 Observation 上调用 Skill.propose，经现有指纹、授权及训练暴露核验后仍独立执行同预算的确定性联合查询。可选宿主列表仅在配对前缀校验成功后记录动作或 None，不记录原文，不驱动执行。两独立冲突族核验实际提案 alias/canonical 及撤权后 None，保留共同反证和预算断言。复现 python -m pytest -q experiments/public_longmemeval/tests/test_v8_native_skill.py -k learned_field_route_vs_both_fixed_routes_and_drift 。此为观测闭环，不是迁移净收益、生产启用或新 QA；不使用答案标签、留出集、模型调用。回退本批实验、测试及台账指纹即可。

### 2026-12-24 · V8-03/O17 · 注册问题语义组规模配对（待 CI）

同清点配对的历史单语义组结果显示 prepare 开销反增，不能外推 P95。本批在双后端真实入库、审查与登记的 4/16 个独立风险组上，使用无关谓词更新触发 proof_reuse；交替执行 6 次同快照原分支和禁用优化的纯 full oracle，逐次核对值、结构、支持、验证清单、覆盖、当前安全指纹和有效期。仅真实快照的优化输出允许发布，保持内容版本并更新证书。记录逐次耗时和中位数到 JUnit，不设置不稳定的时间断言，不将 prepare 计为端到端或模型费用。复现 python -m pytest -q tests/test_v8_question_refresh.py -k registered_proof_reuse_scaled_real_census。限制：每档 6 次同快照算子观测，不是独立工作负载、P95 或已证明的规模转折点。未使用模型、开发答案或留出集，不改变生产代码。当前 SHA 待双后端 CI。

### 2026-12-24 · V8-07 / 03 · 开放时间问题的增量复核

SQLiteProofWatch.open 增加显式 reuse_temporal_support=True，默认关闭。仅限宿主确认由合同和有序输入唯一决定的零模型 Reader。前一轮成功取得单波完整支持、本轮分区变化而全局代次未变时，重新原生检索并验证输入。合同绑定的依赖图、宿主上下文、Reader 身份、全部有序记录（含未引证记录和版本）一致才跳过 Reader，仅重放支持关系。时间解析、独立日期复核（如启用）、最终 Guard 和提交围栏照常执行，每次签发新的当次验证记录。外部政策、授权、时间及恢复变化仍需 invalidate()。不保留正文、答案或旧交付凭证，不推断开放范围完备。全局变化、部分批次、失败和取消不沿用旧支持。

复现 PYTHONPATH=src python -m pytest -s -q tests/test_v8_proof_refresh.py -k incremental。真实 SQLite 固定合同五步配对（初次、同值更新、加入反证、擦除反证、宿主失效），逐次核对结果和证据。已回答步骤核对证明内容和独立验证。合计调用 24→23、确定性 Reader 5→4，同值更新一对为 5→4。另测替换 Reader、宿主上下文变化、部分批次、全局代次变化、并发失效、取消、未引证证据新增与重排。此为单波支持关系优化，原生检索与授权成本仍在，传输预留不等于实际分词、费用或 P95。关闭开关即可回退。

Python 3.13.5、SQLite 和隔离 PostgreSQL 16.2 下复查开放问题、注册问题、证据循环、双库时间推理及架构等 294 项全部通过。开放时间问题的增量路径只覆盖 SQLite。本轮注册问题的 4 组与 16 组对照各配对 6 次，语义重算均降至 0，但 prepare 中位数增加。SQLite 分别从 25.25、85.18 ms 增至 35.39、125.31 ms，PostgreSQL 从 18.82、77.04 ms 增至 32.83、129.46 ms。不要据此启用默认加速。下一项拆分清单、签名和证明构建开销。

### 2026-12-24 · V8-20 / 04 · 独立迁移计分与负对照

离线通用评分拒绝以新题号重复计算相同前缀，增加按任务族等权的行动净收益。两项新反例覆盖重复计分及聚合偏差。冻结 4 个训练族的规则后，在 4 个新合成族、16 个 SQLite 场景下核对 Reader 实际收到的值。别名单路只做对 8 个出答或拒答决策，字段改名时漏答 4 个，冲突时误答 4 个。联合查询 16 个决策正确。此处仅验证决策行为，未证明真实业务 QA 或独立迁移净收益。继续只记录学习建议，不切换实际查询路径。回退可撤回评分器与测试。

复现 python -m pytest -q experiments/public_longmemeval/tests，296 项通过，两个可选样本用例按固定开发样本重建后单独复跑，2 项通过，使用模拟模型。出答对照见 test_frozen_alias_route_misses_shift_and_accepts_conflict。费用和独立任务时延待验证。

### 2026-12-24 · V8-07 / 03 · 消除一次准备中的重复解析

对 16 个独立风险组剖析发现，构建增量清单和判定旧内容能否复用时各解析一次相同的旧内容。现在只在这次 prepare 内复用已验证的冻结对象及本次内容 ID。下一次调用重新解析，仍比较值、结构、依赖和覆盖范围，发布时重算并核对证书。没有跨调用缓存。回退可还原本次 materialize 变更。

SQLite、隔离 PostgreSQL 16.2 的新反例在旧版均观测到两次解析。修复后运行 python -m pytest -q tests/test_v8_question_refresh.py tests/test_question_{delta,proof_reuse,runtime,model}_v7.py tests/test_architecture.py 共 353 项通过。随后补入输入版本变化必须拒绝、原输入仍能发布的断言，两库复验通过。

对照 3836cfa6 和本版，在 test_registered_proof_reuse_scaled_real_census 的同一快照上临时加旧版 materialize，每次计时前回收垃圾，三种路径的执行顺序遍历全部 6 个排列。24 对新旧增量输出完全一致，20 对本版耗时较低。prepare 中位数按旧增量、本版增量、同快照全算排列，单位 ms。SQLite 4 组为 38.85、33.20、22.38，16 组为 145.57、129.34、86.88。PostgreSQL 4 组为 64.33、41.37、29.72，16 组为 131.08、125.88、71.55。全算对照不携带历史状态，仅发布正常增量结果。共享云环境的小样本仍有波动，本版增量仍慢于全算，不作为上线加速证据。后续拆解完整快照深复制和结构序列化开销。

### 2026-12-24 · V8-07 / 03 · 同实例结构摘要

在既有容量检查时使用已递归冻结的结构投影计算摘要，仅在当前实例及同一结构对象内复用。结构被替换时重算。未改变序列化格式、容量、快照或发布复核。反例重复核验的结构投影由三次减到一次。SQLite、隔离 PostgreSQL 16.2 运行 python -m pytest -o addopts= -q tests/test_v8_question_refresh.py tests/test_question_{model,delta,proof_reuse,runtime,snapshot_security}_v7.py tests/test_architecture.py，376 通过。撤回本次 question_model 优化可恢复逐次投影。

在 test_registered_proof_reuse_scaled_real_census 上临时切换 1d23ccfa 及本版的 QuestionContent 构造与摘要方法，同快照各跑增量和全算，每组旋转顺序并逆序各四次，计时前回收垃圾。4 与 16 组合计 32 对新旧增量输出一致，26 对本版更快。依次为旧增量、新增量、同批新全算 prepare 中位数（ms）。SQLite 4 组 51.92/55.04/25.59（中位数退化），16 组 171.06/129.87/85.08。PostgreSQL 4 组 34.91/25.70/21.56，16 组 124.96/98.56/93.81。另 1 组 SQLite 14.63/12.26/9.35，PostgreSQL 17.79/12.45/9.71。以上非端到端，仍未超过全算。扩至 32 组且附带一条状态触发记录时，两库两版在首次构建均因 65 个候选超出 64 而报 project_candidate_capacity，不计入速度样本，不放宽容量。

### 2026-12-24 · V8-20 / 04 · 受限迁移及完整范围复核

显式启用 learn_joint_order 后，只能改变两个获批同义字段的联合补查顺序。禁用或撤销后恢复固定顺序，单路仍仅作负对照。冻结 4 个训练族，在 4 个新合成族共 16 个 SQLite 场景检查实际搜索请求、候选及评分。原单路 8/16，遗漏 4 个改名、误答 4 个冲突。受限提案、禁用、撤回及固定联合均为 12 次交付和 4 次正确拒答，每组 32 次搜索、108 次循环调用。现有搜索对两词顺序不敏感，相对固定联合无质量或调用净收益。

独立选项 verify_full_scope 仅在小范围 SQLite 首轮完整、同值且无其它可见记录时省去重复搜索，交付前再次核对，迟到冲突须拒绝。8 个合成场景减少 3 个误拒，搜索 16→13，循环调用仍为 37，另有 8 次 SQL，属确定性改动。两个选项默认关闭，关闭即可回退。用固定开发样本补齐 smoke 后运行 python -m pytest -o addopts= -q experiments/public_longmemeval/tests，302 通过。实验字段封装按字节计，不能替代 256 Token Reader。独立业务迁移、时延与成本待验。

### 2026-12-24 · V8-20 / 04 · 联合补查后的反证与同值重复

新增负对照。多条短记录会把更长的冲突记录挤出联合查询前四名，两种词序在原实验中都可能误答，第二次检索后插入新反证也未被识别。现在学习排序及其固定联合对照都在 Reader 输入与交付时检查两次结果的并集；撤销和禁用学习同样检查。首次命中仍需所有记录一致。补查后仅允许相同分区、来源、元数据、策略及字段原文一致的重复项（只忽略首尾 ASCII 空格），不返回未检索记录的正文和编号。限 SQLite 的当前单字段实验，超过 32 个可见事件保守拒答，不证明历史、计数或一般问答。旧单路和无保护路径仅作离线消融，默认生产策略未变。撤回实验时停用学习顺序和范围选项。

初版严格全覆盖在 6 个有冲突样例全部拒答，但误拒 6 个同值对照。加入同源判定后，固定 6/12/18 个重复项和反证先后两种顺序，6 个冲突均拒答、6 个同值对照均交付，无保护联合仍误答 6 个。后置冲突及 32/33 边界分别复核。该对照为合成诊断，重复顺序不是独立任务。原 16 例启用、关闭、撤销均 16/16，各 32 次搜索、108 次循环调用，另增加 24 次 SQLite 范围检查。8 例首轮优化对照现在为 10 次额外 SQL。学习相对同保护固定联合仍无净收益，较大范围的误拒和端到端开销待验。

复现 python -m pytest -o addopts= -q experiments/public_longmemeval/tests/test_v8_{native_skill,skill_replay,policy_replay}.py tests/test_architecture.py，范围修复后 162 通过。追加库存上限对照 2 通过，学习排序自动开启相同保护后在临时叠加 #71 和四 PR 源码的工作树复核 6 项通过，范围交叉不相加。

### 2026-12-24 · V8-07 / V8-20 · 已验证内容复用和查询时机迁移

阶段 03。准备阶段只复制一次私有快照，保留别名及对象类型。在合法依赖、渲染器版本和输入完全一致时复用已验证内容，响应预算与交付共享本次生成的 JSON 投影。变化时仍正常构造并校验，保留全量回退、证书绑定、有效期和发布时复查。新增负对照覆盖布尔与整数、浮点符号、修改与别名。双库 python -m pytest -o addopts= -q tests/test_v8_question_refresh.py tests/test_question_{model,delta,proof_reuse,runtime,snapshot_security}_v7.py tests/test_architecture.py 379 通过。

4/16 组真实快照各 12 次轮换，旧版 6f878feb 与新版分别比较增量和强制全量，要求同臂新旧产物相等、两臂语义和证明等价，发布仅增量。prepare 墙钟中位毫秒，按旧增量、新增量、旧全量、新全量排序。SQLite 4 组 31.84/30.81/20.73/18.45，16 组 92.54/68.70/72.90/52.24。PostgreSQL 4 组 43.29/36.69/33.32/27.59，16 组 104.35/79.26/80.66/63.54。共享机探测，不含读写和排队。新全量也加快了，增量尚未领先。按 test_registered_proof_reuse_scaled_real_census 的同快照对照复验，计时不作 CI 门槛。若等价性退化回退本批优化。

阶段 04。授权的合成 SQLite 闭域试验，在独立用户、任务族、工具版本和未来时间上决定联查提前还是延后，训练不读答案。实时范围校验和交付复查不受策略控制。20 题字段策略查 28 次对延后 40 次，强固定提前同为 28。字段和样本密度相关性反转会退化。另取 4 族冻结、8 族 28 题七臂对照，按第 5 条记录是否存在决策，预查 SQL 和访问检查均计入，只用于成本。字段策略 44 查询/148 调用，密度学习和固定密度均为 40/136、24 个交付和 4 个正确拒绝，反转 8 题 16→12 查询。密度两臂逐题相同，末次各 5658 字节、784 连接、连接后 4528 语句。固定提前 6245 字节、700 连接、4724 语句，字节随记录标识略波动。撤销、禁用与延后相同为 56/192。独立学习增益仍为零。256/512 是本试验的帧与总字节，不是 Reader Token。

python -m pytest -q -s -o addopts= experiments/public_longmemeval/tests/test_v8_{joint_timing,native_skill,policy_replay,skill_replay}.py 73 通过，test_v8_density_skill.py 另 2 项通过。范围边界、跨用户隔离及探测后写入冲突均覆盖。离线实验需明确开启，撤销或停用即返回受保护延后策略。没有修改线上学习默认值，没有生成或留出。

### 2026-12-24 · V8-07/20 · 投影复用和完整回退

[Windows 离线作业](https://github.com/agent-memory-lab/agent-memory/actions/runs/51588882976/job/159449016037) 的 unittest discover 以顶层模块导入密度用例，导致相对导入失败。原命令复现，切换包绝对导入，本地与 CI 同警告策略发现 129 项，127 通过，2 项可选全量公开语料缺失跳过。新提交的远程结果另查，不沿用旧绿灯或跳过任何检查。

增量组签名和元数据共用当次完整 census 投影，旧内容由严格 wire 解码器取得私有不可变副本，结构验证与 JSON 投影同次完成。持有在当前实例内的序列化副本仅用于相同内容的重新交付，返回时解码出独立可变结构。保留严格 JSON 类型、键序、有限值、容量和规范化检查。修复开发中发现的两项回归，非法浮点错误码和嵌套键序维持原状，不兼容基线中孤立代理字符或极端日期不再阻止应有的全量回退。需要旧内容时仍严格解码与报错。不能绕过依赖、证书、发布复算或授权检查。

复现沿用前节命令。新增键序与回退用例先失败后通过，最终 SQLite 和非 PG 332 项通过。随机种子 8675309，250 个合法与 11 个非法结构和 6f878feb 差分检查，接受性、规范载荷、ID、结构和值摘要一致。最终 SQLite 快照 4/16 组各 24 次四臂轮换，增量对旧增量胜 20/24、22/24，对当前强制全量胜 9/24、17/24。按同次增量减全量的差值中位 +4.15、−13.65 ms，10,000 次配对重采样区间 [−6.17,9.47] 和 [−49.25,−1.81] ms。仅适用于这两个快照的 prepare，单独中位数会受排队和离群值影响，不能推广为稳定端到端加速。旧内容提前解析可能拖慢其他回退场景。双库结果继续记录在检查点，若发现不一致则撤回优化，保留导入修复。

### 2026-12-25 · V8-03 · 宿主 Reader 复用本轮授权视图（待 CI）

在现有 EvidenceResearchLoop 中增加显式、默认关闭的 reader_accepts_finalized_evidence 选项。仅限已声明零模型调用的可信宿主且不启用证明回放；复用当前 reader_input_guard 返回的 FinalizedEvidence 的独立副本，以关键字参数交给宿主。不增加补查或授权调用，不替代最终撤权检查，不作为模型输入或可转移授权令牌。旧三参数 Reader 保持兼容。扩展真实 SQLite 两波补查、交付前擦除对照及非法配置拒绝测试；检查每轮证据视图与守卫一致、两次搜索、三次守卫。复现 python -m pytest -q -o addopts= tests/test_v8_wave_budget_integration.py tests/test_evidence_research.py tests/test_architecture.py。当前只完成待验证的运行时接口，未接 #79 编译器、#71 求解器、真实 PostgreSQL 组合、实际 256 Token 或 QA；生产默认不变，回退本提交。CI 与测试结果另记，不视为通过。

### 2026-12-25 · V8-03 · 减少重复校验并比较双库端到端刷新

按原协议严格解码来源清单，单次构建复用独立序列化结果。连续正文读之间没有其他操作时，共享同一个边界的授权复验，不跨读缓存授权。仍在首个读取前、每次读取后、发布和返回前复验。新增跨正文撤权、授权版本跳变和事务回滚反例。16 组一次刷新源证明读 957→693，重算组数 16→0。未改持久化格式、权限、失效规则及默认开关。

复现时设置隔离测试库 DSN，AGENT_MEMORY_REFRESH_PAIRS=12 python -m pytest -o addopts= -o junit_family=legacy -q --junitxml=/tmp/v8-e2e.xml tests/test_v8_question_refresh.py -k registered_refresh_end_to_end。默认运行一组 AB/BA，严格验内容、支持、候选集和时效，不使用时延门槛。两份注册共享来源与时钟，全量臂仅将测试用增量状态标过期。计时从请求到读回，含抢占、快照、计算、发布、队列完成。样本为受控无关变更，不代表其他工作负载。

|第二轮各 12 对|1 组胜数|4 组胜数|16 组胜数|16 组增量 / 全量中位 ms|配对差 ms 和 95% 区间|
|---|---|---|---|---|---|
|SQLite|6|6|9|1217 / 1299|−64 [−183,−7]|
|PostgreSQL 16.2|6|5|8|1384 / 1501|−104 [−192,+51]|

第一轮三臂交错同版全量比较 16 组两库分别 9/12 和 10/12 胜。复测 PG 跨零，1/4 组未稳定，不宣称双库效果验收通过。扩展回归 461 通过，缺少 MCP 的跳过项在安装后复验，另含 PG 安全回归 53 通过、MCP 与 PG 端到端 11 通过。回退可还原本提交，必要时走现有全量再生成。

### 2026-12-25 · V8-10 / 04 · 跨任务联合缺口的独立对照

python -m pytest -qs experiments/public_longmemeval/tests/test_v8_joint_gap_skill.py 两项通过。只用获准 SQLite 原生动作的覆盖反馈，双轮五动作，先封存选择，失败样本同样要通过终验。包含撤销、用户、任务、工具、时序、授权和前缀隔离。原 28 题按固定策略回退，24 齐、4 冲突拒答，40 检索、136 调用，独立净收益 0。

另 6 项训练 60 检索 206 调用，预检正常与反转分别 30 检索 105 / 101 调用。合成表单 9+9 迁移，固定 3/9、3/9，学习 9/9、0/9，预检否决后 9/9、3/9，同数据直接表 9/9、9/9。各学习目标臂 18 检索 63 调用，未含训练和预检，整组对照的试验消耗另计。强对照下无独立正收益，未预告的映射反转仍有负迁移。离线全套 pytest 313 通过、2 跳过，378 子测试通过。合成表单按字节计，不能当作真实问答、256 模型 Token 验收或零维护成本。默认关闭，撤销指纹或不再导入该实验即可回退。

### 2026-12-25 · V8-03 · 单次授权检查内批量取来源证明，新增直接全量对照

此前全量臂仍需先检查历史再判定缺失基线。新增仅在测试中从当前输入直接全量计算的对照，保留当前授权、头版本比较、发布与受控读回。逐项、批量分别对照增量和直接全量，四臂轮换并镜像。限定同库、相同源与时钟、无关变更，逐次核对值、结构、支持、清单、查询覆盖和有效期。用 AGENT_MEMORY_BATCH_PAIRS=8 python -m pytest -o addopts= -o junit_family=legacy -q --junitxml=/tmp/v8-batch.xml tests/test_v8_source_batch.py 复现。默认每种规模跑一轮功能检查，不按耗时判断 CI。

|双库 16 组各 8 次|逐项增量 ms|批量增量 ms|逐项直接全量 ms|批量直接全量 ms|批量增量比逐项增量快|批量增量比批量直接全量快|
|---|---|---|---|---|---|---|
|SQLite|1672|1368|1425|1211|5/8|2/8|
|PostgreSQL 16.2|1485|1009|1103|842|8/8|1/8|

表中为各臂端到端中位数。PG 16 组批量增量相对逐项增量配对差 −414 ms，按 8 对重采样 95% 区间 [−666,−216]；相对批量直接全量 +112 ms [+32,+199]。SQLite 分别 −201 [−338,+314]、+198 [−12,+642]。4 组批量增量对批量全量 SQLite 4/8、PG 1/8。不能认定增量比全量快。

可选 batch_source_proofs 只合并当次检查中已授权的来源元数据和文档头。16 组完整链路中增量对存储的来源证明方法调用由 693 次降至 21 次，逻辑证明数不变，直接全量由 429 降至 13。每次守卫重新读取，无跨请求或跨正文授权缓存；缺失、错绑、过期、撤权和发布复验均有反例。显式关闭或缺少对应能力时沿用逐项验证，默认关闭。后续优先量化加载旧正文及再次授权的成本分界，继续保留直接全量对照。

SQLite 扩展 490 项通过，缺 MCP 的测试已在隔离依赖下另行复验。PG 批量读专项 10 项通过。基于五个分支代码的隔离合成环境再跑批量、架构及跨正文权限回滚，SQLite 与隔离 PostgreSQL 共 126 项通过，没有跳过。此组合未合入。

补验来源字段边界。SQLite 事务通过工作线程代理暴露连接，按原生连接类型判断会漏装测试用的列读取回调。现在按参数化后端安装，并在首次批读后断言已观察到事件摘要和元数据两列。其他事件列仍受白名单约束。双库执行 `python -m pytest -q tests/test_v8_source_batch.py -k matches_single`，2 项通过。仅修正测试和记录，运行路径不变。

### 2026-12-25 · V8-03/20 · 长期问题刷新写入成本配对（待 CI）

复用四臂真实 SQLite/PG 隔离刷新试验，风险组 1/4/16，状态变更后比较标量/批量证明复用与各自直接全量。计量实际 question_content/question_certificate put、不同 revision ID 数及提交后的真实记录增量；逻辑 JSON UTF-8 字节只在计时结束后计算，不等于数据库磁盘/WAL 字节。证明复用必须无内容 put，直接全量必须记录内容 put，不将重复同键写误算为新增版本；各臂继续校验值、结构、证书支持、时间覆盖、完整 guard/CAS 与读回。默认策略不变，禁止根据单次延迟或合成测试推断生产阈值。复现 `AGENT_MEMORY_BATCH_PAIRS=8 python -m pytest -q tests/test_v8_source_batch.py -k end_to_end --junitxml=refresh-cost.xml -o junit_family=legacy`，真实 PG 使用既有 postgres-live 配置。新测尚待 CI，较大组、真实持久化/WAL 成本、变更比例及独立配对区间待验证。回退本提交即可。

### 2027-01-01 · #80 增量与学习

- [x] 基于 8e02203b 的 SQLite 四臂、每档 8 对及 54 个静默轮换压力场景。增量时间 15/24 更快，各档区间跨零。近期拟合对同信息确定性策略净收益为零。命令和计量见[阶段记录](r12-batch-transfer.md)。
- [ ] PostgreSQL 重复配对和相关变更经济性仍待验证。先引入可观测版本和失效信号，再比较真实跨用户、跨时间与跨任务族迁移。学习不启用。
### 2026-12-23 · 01 · 独立接收库 /3 逐请求核对

只还原业务表时，旧版仍可能再次接收同一请求。宿主独立检查点现按请求键保存摘要，事务提交前、读取与确认时交叉核对，缺行、同数量换键或静默跳写均拒绝。独立接收与交接 36 项通过。旧格式不自动升级，独立存储开销随请求数增长，两侧同步回滚仍无法检测。

### 2026-12-23 · 01 · 进程中断与恢复演练

独立 spawn 子进程在双库写入未提交、提交后未确认两个时点强制退出。另测丢失确认后撤权再授权、单独擦除来源。Python 3.13 实库回归 40 项通过，新增四项重复三轮通过。仍不覆盖两侧同步回滚。

### 2026-12-23 · 01 · 并发接收与撤权

将同进程并发用例升级为父子进程独立竞争。两个接收实例只写入一条回执，检查点与业务库一致，重试确认前撤权再授权后双方均拒绝旧凭证。独立接收与交接 40 项通过，竞争用例另跑 10 轮通过。

### 2026-12-23 · 01 · 双库同步回滚保护 /4

旧版在提交后丢失确认并同时恢复两份旧库时，重试会再次接收。新版要求显式配置 anchor_path，独立保存版本头及逐请求摘要。三份文件须使用同一可持久化本地 SQLite VFS 与 DELETE 日志，锚文件须位于接收库及检查点恢复集之外。全三份同时回滚无法检测，旧格式不得自动升级。43 项通过，竞争与丢确认回滚各重复 5 次通过。

### 2026-12-23 · 01I · 恢复期三表完整性审计

同步局部恢复可使三份回执表都丢失记录而保留一致的提交头；原逐键核对不能阻止在新实例上重新受理。新实例首次受理或读回执在同一 SQLite 事务中核对三表基数与提交序号、逐键摘要及格式。宿主恢复前须停服并丢弃旧实例或显式调用 audit_recovery()；失败不自动修复。平常保持点读，不每次全扫。独立 SQLite 3.46.1 SQL 探针 8 项通过（含已知不可检测的全三表同值替换边界与性能测试），10 万行每表的全审计 12 次 P50 746.936 ms、P95 858.175 ms。新增原生集成测试 3 项待 CI，未计入通过。完整三份同时回滚或同值替换仍需恢复域外的独立权威，不提供分布式 exactly-once 保证。恢复失败重新核对独立权威后恢复一致快照，不得从可疑副本补造。

### 2026-12-23 · 01 · 恢复审计完整性

旧快照中，重复行替代丢失的请求以及摘要带空字符后缀均可能通过计数和文本匹配。审计增加请求主键核验、二进制比较和字节长度检查。两个反例已在旧版复现。SQLite 独立收件和交接 48 项通过，另外 5 组恢复等测试 81 项通过。停服恢复后必须重建实例或执行 audit_recovery。三份状态整体一致回滚的限制不变。

### 2026-12-23 · 01 · 同实例恢复下界

复现丢失提交确认后整体回退、同序号不同提交标识两类反例。收件实例串行化本地事务与提交观察，遇到已观察序号降低或同序号异标识时停止交付。实时授权回调不持锁。重启后仍需外部单调权威，也不保证检测高序号异支及同头同量替换。


### 2026-12-23 · 01I · 外部恢复权威接入（待完整验证）

新增显式 ExternallyAnchoredCensusReceiptInbox 及宿主 ReceiptAuthority 端口。外部权威固定独立身份，CAS 追加先于本地三库提交；每次收件及读回执核对当前外部头与业务摘要；恢复期校验本地完整有序前缀的头及全部逐键摘要，合法旧前缀在显式停服审计内补齐，等头替换、高序号异支、权威失联或旧模式绕过均拒绝。沿用收件前后原生实时授权检查，回放只有不透明回执，不授权访问。5 项真实原生 sender + 独立 SQLite 权威替身集成测试待 CI。默认模式不变；端口不自带不可回退远程服务，宿主仍须独立部署、认证、CAS 持久化和超时控制。真实远程、跨进程与断电故障、全链路撤权擦除及端到端延迟尚待验证；外部权威与本地一起回滚仍超出信任前提。不得在未完成验收前生产启用或合并。

### 2026-12-23 · 01I · 独立 PostgreSQL 权威适配器（待真实 CI）

可选 PostgreSQL 包新增显式单绑定 CAS 权威，使用独立连接、主库读写事务、共享/独占行锁、唯一请求键、同步提交和有限 SQL 超时。单次读、快照和追加共享同一提交头锁；只在显式 install 时建表，不在恢复或运行时自动重建。新增真实 PG CAS 并发、绑定隔离、重复键及 SQLite 原生 sender/receiver 的 PG 权威丢 ACK、三文件回退、恢复、撤权测试。当前云端无 psycopg/PG 服务，尚未运行新增用例；由 postgres-live 在测试专用随机 schema 验证。真实独立部署需宿主认证主库、备份域隔离、最小权限、网络期限和故障转移不回退；单个 PG 测试服务不证明生产拓扑。未启用默认、未合并、未完成阶段退出验收。

### 2026-12-23 · 01I · 真实 PostgreSQL 会话中断（待 CI）

复用独立测试 schema 与原生 sender/receiver，新增服务端 pg_terminate_backend 实际断开接收权威事务连接，覆盖 SQL 已执行但未提交时的回滚、拒绝确认、恢复后首次受理和幂等，以及已受理请求在实时权威点读中断时的拒绝和恢复后撤权。仅终止本测试自己的连接，不停止共享服务或修改权限；不模拟 psycopg 异常。待 postgres-live 运行，不计为通过；不等价于真实网络分区、已提交 ACK 丢失或独立生产故障切换。默认不变，未验收不得启用。

### 2026-12-24 · V8-18/01I · 独立认证运行角色与恢复权限边界（待 CI）

复用真实 PostgreSQL authority adapter 和本批原生接收路径；在明确的测试库隔离 schema 内创建唯一临时 LOGIN 角色及运行时随机密码，安装者完成 genesis，接收者仅授予 schema USAGE、head SELECT 与 sequence/nonce 列 UPDATE、append-only log SELECT/INSERT。验证真实运行连接的 current_user、正常接收/幂等、七项未授权 SQL（log DELETE/TRUNCATE/UPDATE、head binding UPDATE/INSERT、DROP、schema CREATE），意外授权的测试事务亦回滚；错误密码的接收/读取均拒绝。只回退三个本地文件，运行角色执行 audit/replay，复核实时撤权。临时角色和 schema 清理，不提交密码、不改生产权限、不启用默认。复现 python -m pytest -q tests/test_v8_independent_census_receipt.py -k postgres_authority_authenticated_runtime_role_and_restore；尚未执行，须真实 PG CI，非独立生产主机、TLS 身份、网络分区或故障切换验收。回退本批测试和台账指纹即可。

### 2026-12-24 · V8-18 / 01I · 实际 TCP 路径中断与恢复（待 CI）

在 #78 当前独立认证双库回归基础上，新增真实 PostgreSQL 的测试专用透明 TCP relay：正常通过转发路径接受和读取，切断接收方连接路径而不停止共享 PG，直连管理路径核验权威头仍完整；中断期间拒绝 accept/read/audit，三份本地 SQLite 回退后仍拒绝且不补写本地回执；恢复同一转发端点后显式审计、幂等重放并验证实时撤权。隔离测试数据库，保留原始 host 供证书检查，不读取或记录协议内容、不改变任何生产网络或权限。仅验证真实连接断开，不代表无响应网络分区、TLS 独立认证、独立生产故障域或 HA 切换验收。云端独立 echo relay 的连通/切断/恢复冒烟 3/3；本提交真实 PG 专项及完整 CI 待运行。复现 `python -m pytest -q tests/test_v8_independent_census_receipt.py -k postgres_authority_tcp_relay_cut_restore_fails_closed`。默认策略不变，回退本批测试、台账和 manifest。

### 2026-12-24 · V8-18/01I · TCP 可达但 PostgreSQL 启动静默（待 CI）

沿用 #78 已有真实 PostgreSQL relay 隔离测试，追加初次 accept、既有 read、audit 三个静默启动场景：本地 TCP 正常 accept，但不向服务端转发或返回任何协议字节；实际 libpq connect_timeout 终止连接，测试要求客户端先关闭且八秒应急 watchdog 未触发。初次受理仍无本地回执且独立直连权威头为零；恢复正常转发后受理，再静默时拒绝读取/审计，恢复后同权威头和回执，原三文件回退、断线、幂等与撤权断言保留。仅隔离 fixture 内操作，不改生产网络/权限、不改适配器默认。复现 python -m pytest -q tests/test_v8_independent_census_receipt.py -k postgres_authority_tcp_relay_cut_restore_fails_closed。新增分支尚未实测；仅验证连接启动 deadline，不代表已认证连接 SQL/COMMIT 阶段的黑洞、端到端网络期限、TLS 独立认证或 HA 故障域。后两种仍依赖宿主明确期限、独立权威部署与验收。回退本批测试和台账指纹即可。

### 2026-12-24 · V8-18/01I · 实际 PostgreSQL COMMIT 回包丢失（待 CI）

复用 #78 透明 TCP relay，在 append 的原生 INSERT/UPDATE 完成并返回后才为该连接标记下一段服务端响应丢弃；真实事务管理器继续发送 COMMIT，relay 不解析、不记录协议或密码，收到服务端字节即关闭两端。要求接收方失败、独立直连权威读证明提交头已推进恰好一次，显式 audit 恢复、相同业务键幂等重试、读回和实时撤权仍符合合同。保留启动静默、断线和三文件回退测试。该反例与模拟 append 后丢 ACK 区分，实际 PG 待 CI，不能提前计为通过。适配器源码明确 connect_timeout/statement_timeout/lock_timeout 不保证已认证连接黑洞下的端到端网络期限；宿主 deadline、TLS 及 HA 独立故障域仍未验，不以 relay 主动断开冒充。复现 `python -m pytest -q tests/test_v8_independent_census_receipt.py -k postgres_authority_tcp_relay_cut_restore_fails_closed`。只改隔离测试、台账和 manifest，不改生产路径或权限。

### 2026-12-24 · V8-18 / 01I · 恢复提交前核对回执内容

独立接收端补入缺失回执后，三份本地副本可能一致却同时偏离外部权威记录。恢复事务现在对已重放的整份业务键与证明映射再核对一次，失败回滚，不发布已恢复状态。复用事务开始时读取的不可变快照，保留提交前的权威代次复核。无后缀时沿用原检查，不新增外部请求。

test_external_replay_verifies_written_proofs_before_commit 在旧代码上失败，修复后覆盖回滚、再恢复及重复确认。Python 3.13.5、隔离 PostgreSQL 16.2 与 SQLite 下 python -m pytest tests/test_v8_{independent_census_receipt,census_handoff,census_roles,mvp}.py tests/test_architecture.py -ra 共 185 通过，含 5 项真实 PG 权威测试。额外映射复核仅在恢复写入时执行，时间与回执总数线性相关。仍需独立部署的备份、故障切换和权限撤回验收。保持默认路径不变，可停用外部恢复实例。

### 2026-12-24 · V8-18 / 01I · 权威库计划切换

在宿主停止写入后调用 cutover_checkpoint()，由宿主在恢复域之外可信保管与具体接收库、初始记录和全部有序回执绑定的检查点。核实新端点并隔离旧写入端后，以 open_after_cutover(path, checkpoint=..., ...) 打开已有接收库。外部记录与预定切换点必须完全一致，再执行原事务中的前缀核对、补写和最终代次复核。旧备份或更新代次不符都拒绝；保留旧入口用于未切换权威的常规恢复。失败时保持停写，核实目标备份与切换点后再试，不用待恢复库自行生成基准。该检查不负责自动选主、停写或分布式复制。

Python 3.13.5、SQLite、隔离 PG16.2 下 python -m pytest tests/test_v8_{independent_census_receipt,census_handoff,census_roles,mvp}.py tests/test_architecture.py 共 186 通过。追加真实 PG 回执丢失后的切换断言，-k 'cutover_checks or lost_ack_rollback_replay_and_revocation' 两项通过。另以两个本机隔离 PG16.2 实例做一次 pg_dump -Fc 和 pg_restore --single-transaction 的专用测试 schema 切换，恢复三份旧 SQLite 副本，旧检查点拒绝、最新检查点重放、重试 already_accepted、撤权后拒读均符合预期。未做跨主机生产故障切换。原策略与普通恢复路径不变。

### 2026-12-24 · V8-18 / 01I · 导出前确认权威没有回滚

修复 5 个失败反例。导出前在只读事务中核验接收库与独立见证、权威历史前缀和最终代次。允许权威已提交、本地尚未确认。实例保留前一次导出的长度与摘要，阻止仅存在于权威端的回执在后续导出中消失。仍需由宿主停写、隔离旧主并在恢复域外可信保管检查点，新进程不能依赖内存中的上次导出状态。若需撤回，停止计划切换并先核实独立历史。

SQLite、隔离 PostgreSQL 16.2 执行 python -m pytest -o addopts= -q tests/test_v8_{independent_census_receipt,census_handoff,census_roles,mvp}.py tests/test_architecture.py，第一批 190 通过。补齐导出后仅权威回滚的反例后，test_v8_independent_census_receipt.py -k 'cutover or external_commit_local_failure or lost_ack_rollback_replay_and_revocation' 共 8 通过，含 PG 独立模式对照。另在临时线程中推进 SQLite 权威并验证拒绝切换、重导、幂等与撤权。跨主机演练待验证。

### 2026-12-25 · V8-18 / 01J · 重启后验证权威历史前缀

新增可选 cutover_floor 和 at_authority_floor。宿主在停写时导出长度与有序摘要，独立持久保存最新值。在新进程中用它约束读、写、审计与再次导出，允许前缀后有新提交，拒绝三份备份一起回滚、分叉、错误长度、重新初始化以及丢失确认后切到落后副本。原精确切换契约不变。未被最新外部检查点覆盖的后续写入、跨主机隔离和宿主存储仍待验。撤回时停写并恢复精确切换流程，不能丢弃已有外部检查点。

SQLite 与独立 PostgreSQL 16.2 执行 python -m pytest -o addopts= -q tests/test_v8_{independent_census_receipt,census_handoff,census_roles,mvp}.py tests/test_architecture.py 共 193 通过，另 84 个子测试通过。先前缺少重启接口的失败已复现。未启用生产默认。


### 2027-01-01 · 01I 和 01J 同步

[903f3a8a](https://github.com/agent-memory-lab/agent-memory/commit/903f3a8a5955afb60aa266d94c28f8933c4d9e5c) 已合入 dev/v8。[CI](https://github.com/agent-memory-lab/agent-memory/actions/runs/51699901865) 24/24 和 [Container](https://github.com/agent-memory-lab/agent-memory/actions/runs/51699901866) 两架构通过。双库归档中独立回执 54 项通过。仅验收默认关闭的原型，阶段 01 继续。同步后工作分支的检查重新计算。
