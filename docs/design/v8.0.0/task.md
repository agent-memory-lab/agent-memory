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
| V8-03 | 03 | 部分实现 | 现有按轮预算、准入和无进展恢复。仍需与单轮、固定多轮在同一全局预算比较正确率、调用和 P95。 |
| V8-06 | 03 | 部分实现 | 测充分性、矛盾、精度、开放缺失、封闭枚举及拒答。补查必须可归因于缺失前提。 |
| V8-07 | 03 | 待验收 | 长期问题按依赖失效，分开测原文、缓存、增量与仅刷新证明。纳入空范围、维护费用、撤权和过期发布。 |
| V8-10 | 04 | 待实施 | 先回放，后分开测试技能、写入蒸馏、检索 GRPO 和动态记忆向量。越权动作不可选，版本可停用、删除后可重建。 |
| V8-20 | 04 | 待实施 | 冻结历史对与无关变化对照。分别测成对记忆、成对行动、误翻转和净收益，按用户、任务族、时间和工具版本留出。 |
| V8-09 | 02—04 | 待独立验收 | 同协议比较 BM25、Hindsight、Mem0、Graphiti 与强基线。记录 LongMemEval、LoCoMo、BEAM 两档原分、成本、P95。内部目标为 LongMemEval、LoCoMo 各 97%，BEAM 1M ≥93%、10M ≥88%（分档原始平均分）。达标后仍须同协议独立验证领先性。 |

## 登记规则

新增项从 V8-11 起编号。保留原 V8-01 至 V8-10 的工作范围和[历史状态](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)。每次提交同步补充对应测试、实际运行环境与失败样本。局部通过、完整 CI、真实后端并发和独立质量验收分别记录。当前没有本次修订的端到端质量或成本数据。

### V8-26 · Reader 开发诊断补充（待 CI）

基于 `f31d9e8b`（#69 已合入）。旧报告先计输入超限再跳过候选及交付归因。`reader-probe/2` 保留旧互斥计数供历史对照，新增独立观察、逐题匿名序号、首个可观察失败、所有尝试的 prompt token 与实际生成输入 token。候选未交齐不代表预算内可行；未运行 Reader 的词项命中记 null，词项命中不是语义 QA。存储保真、预算可行性、正式答案正确率仍未观察。无默认策略变更，无留出集或付费调用。新增反例见 `tests/test_v8_reader_probe_observations.py`，待 core / postgres-live / 完整 CI 验证；真实 Reader 重跑及同池选证与排序消融另验。回退本批仅还原诊断与对应测试、台账清单。

### V8-02 · 候选深度与长轮次准入诊断（待真实评测）

[诊断协议与回退](phase-02-candidate-depth.md)。同一 BM25 排名按 8/16/32/64 深度比较原始候选、4096 字符静态准入、有限补位。冻结后才评分，明确区分召回缺失、长度排除和补位收益。云端局部专项 6/6；真实开发集、原生存储校验、Reader 与完整 CI 仍待验收。无模型调用，无默认策略变更。

追加：5ab6dde1 专用工作流通过，Top-64 排名覆盖 76/79、41/44，四档长度过滤未损失标注轮次。下一步 [原生候选阶段追踪](phase-02-candidate-depth.md) 比较默认 1200 估算 token 组包与显式独立候选 cap；真实 SQLite 回放待新提交 CI。

2026-12-21 同步 `9c3fcb35`：保留 #73 的 BEAM 分档目标与 #62 的块授权条目。历史专用工作流 50063812891 已完成 50 道开发题原生 SQLite 回放（44 道非拒答、79 个标注轮次）：默认 Top-8 候选 60/79，组包与终验 57/79；显式候选 Top-8 为 60/79，Top-64 为 76/79，完整 41/44。均非严格 256 Token 的问答正确率。新 SHA 的 CI、容器及专用回归待验；不启用默认策略，不访问留出答案或进行付费模型调用。

### 2026-12-23 · V8-02/26/28 选证与独立语义诊断

[已审核关系原型](../../../experiments/public_longmemeval/v8_reviewed_amendments.py)仅供宿主在同一权限范围内提供带版本的整轮审核。按主体、属性和业务有效期保留更正、反证和前置依赖。缺少审核时保留来源，预算不足不交付。云端 Python 3.13 单测 5 项通过，固定 #71 预览接口的探针连同上述单测共 6 项通过。探针使用字节代理，不代表模型预算、自动识别能力或正式交付授权。

[四路开发集诊断](../../../.github/workflows/v8-sprint-semantic.yml)单独冻结无记忆、BM25、E5、RRF 的 50 题预测，不使用上述原型。封存测试 3 项通过。独立语义判定尚未校准，正式 QA 留空，450 题留出集未用于调参。11 题时间提示诊断有 2 题可配对，按全组计通过数从 2 降至 1，不启用。

### 2026-12-23 · 02 · 调用期间候选变化

固定 #71 的 answer_reviewed 仅供显式实验。授权后发送前与读取后再次检索原生候选，并复核来源。新增更正在两个时点原先都可返回旧答案，现分别阻止发送和阻止交付。python -m experiments.public_longmemeval.v8_reviewed_probe 共 11 项通过（含前述 6 项），使用模拟适配器和四字节分块计量。额外两次检索有时延成本，只覆盖可见候选变化，不能保证事务级隔离或候选外更正召回。未接入四路基线。

### 2026-12-23 · 02 · 显式更正自动识别

新增 [infer_changes](../../../experiments/public_longmemeval/v8_explicit_changes.py)。显式传入 vocabulary 取代逐条宿主审核，按预先声明的主体和属性识别中英文原子值及更正，保留整轮和逐级前置来源。时间并列、旧值冲突、缺前置和冲突断言拒绝自动选择。未知语句保留整池。8 项 SQLite 测试及固定 #71 的 12 项探针通过。只识别限定句式，事件顺序不代表业务有效期，不判定陈述真伪，未进入四路开发集基线。

### 2026-12-23 · 02 · 连续对话中的省略与更正

[DialogueWindow](../../../experiments/public_longmemeval/v8_dialogue_changes.py) 要求宿主提供同一会话、同一说话者连续 2 至 8 个事件的有序 ID，不提供指代边。原生召回用中英文提示词扩展，保留原问题与独立检索请求号。多个指代对象必须有唯一匹配的旧值。缺轮、越界、条件或歧义拒绝推断。6 项实库测试通过，固定 #71 的 v8_reviewed_probe 共 13 项通过。受控三轮中原问题只召回首轮，扩展后全部交付。仅验证证据链和模拟适配器，不代表开放对话 QA。

### 2026-12-23 · 02 · 自动获取连续窗口和成对指代

在 #71 的原生 Reader 实验传入 auto_dialogue=True 及 vocabulary。仅读取精确 SQLite 会话的成员信息，按时间排序，并在发送及交付时重新核对。正文仍经过原生检索与权限校验。仅接受同一 actor、2 至 8 条未归档普通事件，发现墓碑、时间并列、额外轮次和混合说话者时拒绝。支持成对的前者、后者、former、latter，保留两项先行证据，不推断已经转移话题或不可比较的对象。对话单测 12 项、#71 探针 14 项通过。实际说话者须由宿主可靠记录。

### 2026-12-23 · 02 · 自动切分和交错说话者

auto_dialogue=True 从最近九条元数据寻找至少 30 分钟的间隔，最多保留最近八轮，无法确定边界时不直接截尾。需要完整的原生召回与会话成员复核，旧片段同样命中时保守拒绝。显式 speaker_local=True 仅在可信 actor 与规范主体完全匹配的混合会话中处理第一人称更正。无主语跨说话者更正需复核。15 项对话测试和固定 #71 的 15 项 Reader 探针通过，包含 16 轮分段和两说话者交错测试。时间间隔为实验参数，模拟适配器不计为真实 QA。

### 2026-12-23 · 256 Token 四路复测

[共同超预算 23 题逐题诊断](phase-02-budget-23.md)。在独立实验中复用原读者、模板、检索深度和裁判，仅对超预算空包执行原文窗口组合。核对有序候选摘要、实际计量、遗漏更正和引用。未变更生产默认策略，待实测验收。

CI 158347786496 暴露 5 项测试夹具隐式编码错误。显式指定 UTF-8，严格警告下复测。评测算法、工作流与输入不变，继续沿用运行 51262521053。

### 2026-12-23 · V8-02/26 · 显式必要区间的选证与终验

实验 rescue 增加可选 required_spans，调用方必须提供已审核的原始来源半开区间；候选存在或来源键命中不代表必要原文已交付。有限 beam 优先补足义务，保留不同来源的同文必需事件，不能以词项相似度剪掉明确义务。最终交付重新核对每项区间；预算或候选不满足时不返回部分包，且搜索失败不证明不可行。沿用旧协议每来源最多一窗口，不冒充 #71 分组 Reader 集成。默认路径及冻结四路工作流不变，未启动模型推理。新增 4 个测试方法，待 CI；复现 python -m unittest experiments.public_longmemeval.tests.test_v8_budget_portfolio experiments.public_longmemeval.tests.test_v8_budget_delivery。代理计量不代表真实 Token、QA 或成本验收。回退本批选证/交付、相应测试及台账清单。

### 2026-12-24 · V8-02/26 · 在窗口生成阶段保留已审核义务

上一提交 required_spans 只进入选证器，词项 Top-7 窗口可能先丢掉已审核的必要原文。本批仅在显式义务模式下优先保留覆盖必要区间的候选，并使用原有合并后的句段边界生成不超过 900 字符的同源连续包络（保留相邻更正及限定）；不截取未经审核的任意片段。超出冻结候选池或来源长度时拒绝，不读取新来源。无词项但明确必要的窗口不再被词项过滤。保持默认窗口顺序和每源一连续窗口限制，不修改固定四路工作流，不代表跨分片原生集成。新增 4 个测试方法，待 CI，复现 python -m unittest experiments.public_longmemeval.tests.test_v8_budget_windows experiments.public_longmemeval.tests.test_v8_budget_portfolio experiments.public_longmemeval.tests.test_v8_budget_delivery。代理计量不是实际 Token、QA 或成本验收；回退本批三个实验文件、测试及台账清单。

### 2026-12-24 · V8-02/26 · 已审核区间接入原生分组 Reader（待 CI）

在 #79 的现有 Review 中增加可选 fragments，可信宿主必须对整轮声明、限定、更正、反证及依赖的联合充分性负责；原文修订、来源长度、区间、重复/重叠校验，未知审核存在时整个候选池恢复整轮。只在已审核闭合候选池中将必要来源编译为同一 Premise 的全部必要区间，不增加独立选择器。原有 answer_reviewed 仍调用 #71 BoundReader、minimum_evidence、候选刷新及交付 Guard；新增轻量工作流固定 #71 7a6b8ab3f5f10fe7e57daa5429510163670dd817，用真实 SQLite 和原生 GroupedGenerativeEvidenceReader 对照整轮超预算、分片交付、差一预算、派发前/中擦除。模拟传输和完整模板字节代理，不是实际 Tokenizer、真实 QA 或成本验收。新增两项编译回归及四项原生调用专项，均待 CI；不改变既有四路工作流，不读取留出或启动模型。回退本批 Review 扩展、对应测试、轻量工作流及台账清单。

### 2026-12-24 · V8-02/26 · 固定 Qwen Tokenizer 的原生预算边界（待 CI）

复用真实 SQLite 与固定 #71 分组 Reader 探针，新增恰好等于完整输入计数的正边界，与差一拒绝、派发前/中擦除对照。原有四字节代理保留，独立轻量工作流额外下载 Qwen/Qwen3.5-9B 固定修订 3770784d47152821ff8b46455b3abc794854235b 的 tokenizer.json（SHA256 5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42），使用 tokenizers==0.21.4 对完整原生渲染字符串计量，模拟传输记录相同计数。只下载 tokenizer，不载入权重、不启动四路推理、不访问评测数据；仅验证 raw completion 输入约定，尚不证明 GGUF tokenizer 一致、额外 chat 模板开销或真实模型 QA、成本与时延。待轻量工作流及完整 CI。回退本批探针、工作流及台账清单。

### V8-26 · 分片 Reader 绑定受审角色与观察日期（2026-12-24，待验收）

复用 #71 原生 Grouped Reader 与 #81 的每来源角色/日期思路。新增 `SourceBoundGroupedReader` 实验适配器：宿主显式提供整源 revision、角色及可选观察日期，不从正文推断角色，不把观察日期当成业务生效日期；沿用原生分片序号、原文区间、完整模板计量和派发前后授权刷新。未绑定或修订不匹配拒绝渲染；日期可省略，默认路径不变。新增四项真实 SQLite/渲染专项，固定 #71 428cac4f，复用真实 Qwen tokenizer 轻量工作流，不触发长四路推理。复现 `python -W error -m unittest -v experiments.public_longmemeval.v8_reviewed_grouped_probe`（PYTHONPATH 指向固定 #71）。本提交尚未执行，GGUF、开放语义义务、独立 QA、成本与时延仍待验证。回退为停用该实验适配器；宿主负责元数据授权及变动后重新绑定。


### 2026-12-24 · V8-26 · 原生分片 Reader 完整 Chat 封装（待 CI）

在现有 SourceBoundGroupedReader 上新增显式 QwenChatSourceBoundGroupedReader：完整渲染包括 system/user/assistant 角色控制标记和冻结四路 Qwen 采用的无思考起始布局；父类继续检查原文控制标记、修订、坐标和角色。原生 ModelRuntime 同一 render 用于规划计量与实际派发，宿主必须使用相同部署分词器、special=True/add_bos=False 及预分词 ID，不重复应用模板。旧 raw Reader 不变。新增真实 SQLite 测试覆盖完整模板精确边界、差一拒绝、派发中撤权，固定 tokenizer.json 检查控制符为单 token。复现仍为 python -W error -m unittest -v experiments.public_longmemeval.v8_reviewed_grouped_probe，需固定 #71 src 及原 workflow Qwen tokenizer。待当前 SHA 实测；不等价于实际 GGUF 分词器、真实生成或固定 50 题质量收益，不启动付费推理或留出集，不改变默认策略。回退实验适配器、测试及台账指纹即可。

### 2026-12-24 · V8-26 · 实际部署 Token ID 一致性门禁（待验收）

完整 Chat 计量不能仅比较 HF 和 GGUF 的长度。本批在现有实验 Reader 增加精确 ID 比对，长度相同但 ID 不同、额外 BOS、无效序列均拒绝。原生 SQLite 分组探针支持显式 V8_QWEN_GGUF，必须同时提供既有固定 V8_QWEN_TOKENIZER；验证四路既有 GGUF 完整 SHA256 和 llama-cpp-python==0.3.23，vocab_only 加载，不下载权重、不调用生成。每次完整 render 计量均用 special=True/add_bos=False 比对同一字符串，只有一致才取部署计数；日志只记长度与一致性，不记录正文或 ID。新增三项独立控制测试，轻量原工作流执行，不修改长四路推理工作流。实际 GGUF 验收须在已授权且已有该工件的 runner 用 V8_QWEN_GGUF=/path/to/verified.gguf V8_QWEN_TOKENIZER=/path/to/verified/tokenizer.json PYTHONPATH=path/to/pinned71/src:src python -W error -m unittest -v experiments.public_longmemeval.v8_reviewed_grouped_probe。当前未核实该工件可用性和账本，真实 GGUF 一致、真实 QA、费用和时延待验证；模拟传输不证明实际生成。回退本批实验代码、探针和台账指纹即可，生产默认不变。

### 2026-12-24 · V8-26 · Reader 解码输出计量独立验收（待 CI）

原完整 Chat 探针虽用固定 tokenizer 计量输入，Reader 本地 count_output 仍按空白词数计，不能验证 48 输出 Token 限额在供应商未回报输出用量时的行为。探针改用同一固定 tokenizer 的无额外特殊符号输出计量（显式 GGUF 时逐 ID 对齐；无 tokenizer 时仅为字节代理），新增单词数很少但实际分词超预算、输出用量未知的模拟回复，要求原生 Reader 拒绝交付、保留一次调用和未知用量、审计 rendered_count_over_budget。既有 256 输入/授权/引用断言不变。只改实验探针，不改生产或裁判门槛，不下载 GGUF、不运行生成、不访问留出。复现使用既有 v8-reviewed-grouped.yml 和 pinned #71；当前 SHA 结果待 CI。

### 2026-12-24 · V8-02/26 · 固定候选同坐标分组 Reader 渲染桥（待 CI）

固定四路旧模板包含完整 question_date 和每源 occurred_at；原生分组实验只绑定日粒度源日期，缺少查询时间，不能直接作为同信息量对照。本批增加显式 question_time/observed_at 模式及 render_frozen_grouped：接受已校验盲投影单题、冻结 Top-8、有序原文坐标；按既有 role + ": " + content 还原来源和 revision，绑定完整观察时间与查询截止，保留原始区间/顺序与原生序号，支持同源非连续分片。拒绝标签、未来或缺失候选、越界重叠区间及保留控制符。旧模式与生产默认不变；仅渲染，不决定证据义务、授权、生成或充分性。新增四项受控测试（真实固定 HF tokenizer 时核对完整输入；已授权 staged GGUF 可选逐 ID 检查）。复用原轻量 v8-reviewed-grouped.yml，不修改长四路工作流。实际固定 50 题必须先核对开发集和有序候选/预测 SHA，再使用同坐标和同部署分词器计量；旧单源一片限制不支持多片时单列不可比，不能当效果增益。新 SHA 专项和 CI 待验；未访问留出、未发起推理。回退本批实验适配器、探针与台账指纹即可。

### 2026-12-24 · V8-02 / 26 · 业务时间对照的选证与引用

在 #71 428cac4f 的原生选择和 Reader 入口，显式提供 compare_from 与 at 时按主体、属性、两个有序时点逐项要求有日期边界的宿主审阅证据。保留中间版本、未定日期的相关说法、反证和传递依赖。缺一端拒绝组包。按 UTC 比较时刻，避免夏令时回拨导致顺序错误。已选必要片段若有漏引则拒绝该提案，保留实际用量记录。单时点保持原入口。业务有效时间不授予历史访问权限。关闭比较可回退。

原三个新用例均失败，修复后 Python 3.13.5 在固定原生路径的 8 个实验测试文件共 67 通过。另用 PYTHONPATH 指向 #71 的 src，执行 python -W error -m unittest experiments.public_longmemeval.v8_reviewed_grouped_probe，固定 Qwen tokenizer 32 通过。对照样例完整输入 128 token，漏引拒答及双引提案均经过 SQLite 和原生 Reader，模型输出为模拟。不同套件有重复覆盖，不相加。尚未验证从开放对话自动构造义务、答案语义方向、真实 GGUF 及独立 QA。

### 2026-12-24 · V8-02 / 26 · 同一轮的声明级选证

可选的 Claim.fragments 将每条经宿主审阅的声明绑定到原文区间。启用后每条声明都要有片段，并集须与审阅清单完全相同。按主体和属性选取时保留该字段在本来源中的全部版本、共享限定词及反证。跨来源依赖保留整份审阅证据，未审阅来源仍会触发全池保留。涉及绑定的实际输入及显式比较必须引齐所有必要区间。未入选的无关绑定不能改变普通查询引用规则。回退可撤销字段绑定，继续使用来源级清单。

复现使用 #71 428cac4f 的 src，执行 python -W error -m unittest experiments.public_longmemeval.v8_reviewed_grouped_probe，38 通过。令 V8_QWEN_TOKENIZER 指向固定 Qwen HF 分词器执行 -k field_bound，4 通过。SQLite 合成混合更正场景的完整输入为 511→128 Token，127 预算下无模型调用，128 下双引提案通过且保留例外，漏引拒绝。另 8 个相关实验文件 69 通过。以上套件不相加。宿主须审阅完整的语义依赖，不能从区间并集推断事实充分性。非自动选证，使用模拟模型回复，实际 QA 仍待验证。

### 2026-12-24 · V8-02 / 26 · 独立记录自动绑定

在显式宿主声明 independent_lines=True 时，按已注册的主体与属性识别最多 16 行独立记录，中文值需给出受限的 chinese_values。按行绑定原文和更正前驱，同字段版本全部保留，跨轮同刻冲突拒绝。任意一行未解析则不提交该轮的局部审阅，交由原有全池保护。漏掉必要引文时拒绝提案。不开启这项选择即可回退。不能用该模式处理任意多说话人对话或推定业务生效日。

沿用 #71 428cac4f 原生 src 和固定 V8_QWEN_TOKENIZER，执行 python -W error -m unittest experiments.public_longmemeval.v8_reviewed_grouped_probe，41 通过。相关实验八个文件 74 通过，范围有交叉。真实 SQLite 与 HF 分词下，英文 16 行合成样例完整聊天输入 495→126 Token。额外中文 16 行临时对照 328→127，地点原值、更正两条均需引用。输出使用模拟提案。开放对话泛化、真实模型及正式正确率待验。

### 2026-12-24 · V8-02/26 · 原生路径的独立强制区间

原先按查询字段筛选时，宿主无法额外指定一段必须交付的跨字段反证。新增可选 required 元组，按当次授权快照核验来源、修订、长度和坐标。锁定的审阅片段连带同一来源同字段的其他版本与限定，并递归保留来源依赖。锁整轮或遇到未审阅的间隙就保留整轮，不完整审阅仍退回全池。不能用强制项充当缺失字段的有效期证明。原生区间并集与完整输入共同计量，超 256 不调用，缺少必要引用时清空提案并保留调用回执。默认为空，不改变未指定锁定的调用。

固定 native-work #71 428cac4f。两项新编译用例先失败，修复后按 v8-reviewed-grouped.yml 的 PYTHONPATH 与固定 Qwen 分词器执行 python -W error -m unittest experiments.public_longmemeval.tests.test_v8_reviewed_amendments experiments.public_longmemeval.v8_reviewed_grouped_probe，合计 59 通过（含继承用例）。未加载分词器时另跑两个新增调用链反例通过。含跨字段反证、前序依赖、限定、过期版本、长度漂移、间隙及缺引。长样例完整输入 511→128 Token，显式锁回长字段则拦截且 0 调用。调用使用模拟传输，未生成回答。此为功能验证，角色域试验须独立验收，不能通过撤掉必要锁来回退。恢复旧调用方时关闭试验并保留原完整审阅。

### V8-26 / V8-03 · 已审核证据缺口接口（待验证）

在有效且非空的候选清单内，主体/属性及业务时间的审核支持缺失时，`MissingReviewedField` 返回有序的宿主请求字段和 UTC 时间对，继承 `ValueError` 保持既有拒绝行为。它不代表事实不存在、不授权补查；外域、失效来源、重复清单仍按原校验失败。补查动作和完整预算守卫尚未接入。新增真实 SQLite 候选回归区分缺端点与外域/陈旧清单。复现：`PYTHONPATH=native-work/src:src python -W error -m unittest -v experiments.public_longmemeval.tests.test_v8_reviewed_amendments`（native-work 固定 #71 的 428cac4f）。本提交尚未验证，不改默认路径，无付费推理及留出输入。

### V8-26 / V8-03 · 宿主端点绑定与部分 ReaderAssessment 桥接（待 CI）

新增可选 `prepare_reviewed_research`：在同一授权候选包上编译，完整时返回原前提；仅明确缺端点时按宿主固定 QueryContract 指纹、字段/UTC 时刻到独立 fact 需求的一一映射，生成已获准 native/semantic 缺口提案。已有支持必须由宿主独立评估且引用当前包中实际 evidence_records 键，不自动推断支持；矛盾、漏支持、外域、失效和错误映射拒绝。部分提案清空答案并保留实际调用计量。复用现有循环规划和终验，不创建新检索器，不改默认路径。新增真实 SQLite 夹具测试：成功映射、保留支持和计量、错误绑定/陈旧合同/缺支持/矛盾/虚构键/外域拒绝以及完整编译路径。复现沿用 #71 固定 native-work，`PYTHONPATH=native-work/src:src python -W error -m unittest -v experiments.public_longmemeval.tests.test_v8_reviewed_amendments`。本提交未执行专项测试，完整回调接入、256 实际分词、真实 QA、成本与留出均待验证；回退此提交。

### V8-26 / V8-03 · 补查完成轮的合同一致性与新来源复编译（待 CI）

上一版完整编译路径提前返回，未核验宿主字段/时点绑定，可能与缺口轮采用不同合同约束。统一完整和缺口路径的绑定校验，仍保留已有编译错误及独立支持要求。新增完整路径非法映射回归，并用真实 SQLite 新写入来源、重新取得授权候选的独立快照验证缺口到完整前提、保留先前锁定反证及旧快照拒绝新来源。此测试不是生产多波回调，不重复检索来替代现有运行时累计快照。下一步由研究循环提供与累计 records 严格绑定的宿主授权证据视图。复现沿用 #71 固定 native-work，`PYTHONPATH=native-work/src:src python -W error -m unittest -v experiments.public_longmemeval.tests.test_v8_reviewed_amendments`。本提交尚未跑专项，真实分词、QA、成本、留出均待验证；回退此提交。默认路径不变。

### V8-26 / V8-03 · 同一输入守卫的累计证据编译（待 CI）

试验编译器接受可信宿主当前波次同一次终验返回的 FinalizedEvidence，而非合成 MemoryBundle。逐包要求原生交付已验证，只支持无闭集回执的整原文事件；按首次出现顺序去重相同来源，正文、版本、授权身份或发生时间冲突即拒绝，累计唯一来源仍限 16。部分支持键从同一累计包计算；单包调用兼容。FinalizedEvidence 不是可复用授权令牌，调用方不得跨快照拼装或由模型提供；生产 research loop 的输入守卫到宿主回调仍待接入。扩展真实 SQLite 新来源回归：实际 backend.finalize 在同一读事务重新核对两包，验证重叠来源去重、缺口补齐、反证锁和同 ID 时间冲突拒绝。复用固定 #71 native-work 专项工作流，尚未实测，不改默认路径，不访问留出或启动付费生成。回退本提交。

### V8-26 / V8-03 · 跨 PR 原生两波补查组合回归（待 CI）

固定 #80 的 fe30e3d087e596de6916814ef8e377ba699c0a36，使用真实 SQLiteResearchBackend 与 opt-in 宿主 Reader，在同一轮 FinalizedEvidence 内运行 #79 编译及缺口桥接。新增正常两波、交付前擦除两项组合回归；独立支持来自受控夹具的当前记录，保留锁定原文，最终答案是确定性夹具而非模型推理。无新增生产开关，既有 #71 原生验证仍独立保留。#71 minimum_evidence 仍只接受单个 MemoryBundle；累计精确求解、真实 256 Token、PG 组合、独立 QA 尚待验证，不伪造合成授权包。复现：`PYTHONPATH=research-work/src:src python -W error -m unittest -v experiments.public_longmemeval.v8_reviewed_research_loop_probe`。本提交尚未跑新组合回归；不访问留出及付费推理，回退本提交。

独立组合测试仅适用于固定 #80 运行时。首次提交的专项工作流正常，但默认离线套件误发现了依赖未合入 #80 接口的两项测试，报 unexpected keyword argument；移到显式 probe 模块并继续由固定 #80 的只读专项步骤执行。旧离线测试、旧 #71 专项与 tokenizer 校验全部保留，不改任何 CI 门槛；新提交须重验。

### 2026-12-25 · V8-26 / V8-03 · 累计授权视图内的最小充分证据

在 #71 79b78f0c 与 #80 fe30e3d0 的隔离组合中，补查每轮使用当前 FinalizedEvidence 重新核对来源、独立支持和反证。按完整 Qwen 输入计费，强制引用全部区间并在交付前重新授权。两轮受控夹具从整轮 352 缩至 256，三处必引原文均保留；257 时提案零次。覆盖两轮间和交付前撤权、首轮旧快照、丢失支持、锁失效、例外漏引及重复引用。

复现见 .github/workflows/v8-reviewed-grouped.yml。独立组 17+48 通过，固定分词器再跑 48 通过，组合 SQLite 12 通过。隔离 PostgreSQL 16.2 指定测试 DSN，在组合环境的 PYTHONPATH 加入 native-work/packages/postgres/src，运行 python -W error -m unittest -v experiments.public_longmemeval.v8_reviewed_research_postgres_probe 共 10 通过。PG 仅为测试适配，长窗口、闭集回执及独立语义 QA 待验证。无模型调用，未改生产路径；可回退本提交恢复原两波探针。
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
