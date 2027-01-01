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


### V8-06 · R12 原生前提复核最小接入（待 CI、待真实 QA）

[设计和验收](r12-native-premise-veto.md)。基于 dev/v8 4d2903f4 独立分支，复用 EvidenceResearchLoop/ReaderAssessment/EvidenceUse/EvidenceGap，添加绑定请求的四状态复核，禁止提升、替换证据及绕过预算/原生终验。新增真实SQLite合同，待 CI；未执行新的模型、付费、留出或PostgreSQL性能实验。旧R10k负结果保留为历史诊断。生产默认不变。


2026-12-30 20:50 CST：#83 上一头 dd9b9881 完整 CI 24/24，容器两架构成功。新增 BoundedJsonPremiseVerifier 及9项传输和实际 SQLite 调用合同，待新 SHA CI；完整模板计数、实际回执与 stop 状态必要，不允许截断或回执不明后继续。模型本身未校准、未进行新 QA，PG 宿主专项尚未接入，生产默认、学习、450留出不变，无付费调用。


2026-12-30 22:56 CST：#83 be31c6bf 的 SQLite macOS 初始化有限重试成功，CI21/24，剩余3项取消日志404，容器2/2。追加严格 Reader 可选回执契约与10项回归（9个原生行为分支及构造校验），失败 typed reply 保存宿主脱敏计量而原运行时保持未知用量/预留；未执行新模型、无付费调用、留出未动，待新SHA完整CI。真实QA仍待验，不放宽解析/授权，不更改默认策略。

### 2027-01-01 · R12 原生 QA

- [x] #83 以 7dff0834 为起点，接入显式问题分解、精确引文复核、宿主相对日期、按缺口补查及独立回执。新增双连接失效回归和按对话配对工具。复现与限制见 [本批记录](r12-native-premise-veto.md)。
- [ ] 核对该提交的 CI、容器、真实模型冒烟和 PostgreSQL。完善跨句依赖、实体与时间绑定，验证主动补查的净收益。
- [ ] 封存 50 题的强原文 RAG 与 V8 盲预测，独立校准整包和引文两种支持，核对费用与延迟。未完成效果验收，留出集保持隔离。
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

- [x] 复现并修复前缀/标点造成的前提遗漏、时长降级和混合问题只交付天数。新增开发问题投影及路由预检，不预测答案。
- [ ] 复核盲路由、误拆与漏拆，继续接入逐项结论和原文绑定。保持双指标、同条件强基线和独立校准要求。

### 2027-01-01 · 隐含前提

- [x] 真实开发问题盲路由 50/50，新增并列拆分触发 0。前置 Qwen 三个合成场景两路结果一致。已将可选原文锚点规划接入共享预算的原生查询，保留完整问题。
- [ ] 核对新工作头的两条完整原文对照和 CI，分析额外拒答、错误引文及生成开销。正式强 RAG 验收仍未完成。见[运行记录](r12-native-premise-veto.md)。

- [x] 原生实验接入强原文排序器接口，核对同池全排列、首包一致、截止时间、实际引用、快照变更及未交付保留。24 项回归通过。受控编解码联调与真实权重实验分开。
- [ ] 确认宿主可私有审查盲预测，校准独立判定，核实账本。使用同一真实模型、排序器和硬件，验证两项同题差值及费用，另外测完整预算原文和等计算复答。

- [x] 489f0793 固定模型两源控制出现直答 2/2、规划复核 1/2，复核发生一次，另一次回调失败，原因未定位。已增加分阶段用量和失败计量，以及受控紧凑引用和两题流程检查。
- [ ] 核对紧凑引用新运行，若仍失败按真实失败阶段定位。即使两题均恢复，也保持正式强基线验收关闭。

### 2027-01-01 · 两轮真实失败复核

- [x] 36783f40 的 53109205768 失败。直答 2/2、规划复核 1/2，规划两次均为空。两次复核均有回执，一次回调失败，无输出触顶。短引用未恢复正确率，继续关闭默认。803 项本地通过，115 项依赖真实 PostgreSQL。
- [x] 验证独立 0b66fb34 的短引用预算计量与重组包。新增有界失败类别和无敏感文本回归，见[本批记录](r12-native-premise-veto.md)。
- [ ] 复核 #83 当前检查与分支后合并接续代码，优先在独立反证控制验证严格结构化复核、隐含前提产生与错误放行。不能通过减少分母或跳过核验恢复分数。
