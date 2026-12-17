# V8.0.0 任务台账 · 修订 11

2026-12-16　|　[需求与设计](requirements.md) · [实施计划](plan.md) · [架构](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [PR #49](https://github.com/agent-memory-lab/agent-memory/pull/49) · [上次台账](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)

## 预算选证和模型诊断

[四组对照与失败复盘](compact-evidence.md) · P0 四路选证和真实 Reader 开发测试已运行，限定条件只提供保留提示。P1 已有问题分解接口、完整事件压缩、多语种部署、写后索引与授权别名解析。已新增[终验后原文片段最小集合](compact-evidence.md#终验后的最小原文集合)，依赖宿主声明且仅按给定计数器选优。当前查询支持跨索引窗口选证与计数后原生复核。自动跨事件推断、持久实体归并和正式 QA 仍待验收。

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

**当前阶段 01 · 可信状态**。[dev/v8](https://github.com/agent-memory-lab/agent-memory/tree/dev/v8) 已接收 PR #49，后续按该分支核对。01F 和 01G 已覆盖 SQLite 与 PostgreSQL 原生恢复、现行来源修订、范围失效及受限登记。[联合回归](phase-01g-validation.json)按同一次测试运行计数。[01H](phase-01h-validation.json) 已验证同库单角色交接。[MVP 示例](../../../examples/v8_mvp.py)已接通写入、更正、历史引用、受限复核和撤权。V8-22 已将遗忘后写入引起的错误引用固定为回归。每批按[复核步骤](plan.md)复跑旧模块并检查新反例。01I 独立接收库后移。独立接收端、外部授权和真实效果仍待验收。历史结果见[前期验证](validation.md)与[12 月 12 日记录](followup-2026-12-12.md)。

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
| V8-18 | 01E、01H | 双后端同库子集 | [两库契约](../../../tests/test_v8_census_roles.py)与[SQLite 故障回归](../../../tests/test_v8_census_handoff.py)覆盖单请求单角色、双方授权、进程重启、去重、过期、更正和恢复。仅暴露受限聚合值与证明摘要。独立接收库、多来源权限交集、反证与分歧传播待验收。 |
| V8-19 | 01D、01F、01G | 双后端原生子集 | [SQLite 门禁](../../../src/agent_memory/operations/sqlite_restore_readiness.py)及 [PG 门禁](../../../packages/postgres/src/agent_memory_postgres/restore_readiness.py)复用删除日志和持久恢复代次。PG 专项覆盖真实 pg_dump 备份、缺失修订、空登记分区、双连接、进程退出、在途结果、typed/forget 提交终验、重复读默认配置与过时重放回滚，见[本批验证](phase-01.md)。SQLite 同步补重放事务内代次与清单检查。PG 恢复轮换票据并关闭授权，保留请求历史。独立队列和完整跨角色链路仍待验收。 |
| V8-25a | 01 普通事件幂等 | 双库功能回归通过 | [同键冲突与原样重试](../../../tests/test_v8_event_retry.py)核对抽取前、事务内、MCP、工具结果、作用域和遗忘后重放。详见[复现记录](phase-01-event-retry.md)。V8-25b 跨范围块删除已复现，待核对授权与回执 |

| V8-25b1 | 01 删除选择器 | 已合入 #61（0940a475），合入后 CI 另验 | [删除选择器及目标快照](phase-01-forget-selector.md)要求两类选择器互斥、严格布尔和不可变 ID 快照。双库真实路径、旧待办保护和调用方迁移须按新提交验收；跨范围块授权和回执见 [PR #62](https://github.com/agent-memory-lab/agent-memory/pull/62)。 |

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
| V8-09 | 02—04 | 待独立验收 | 同协议比较 BM25、Hindsight、Mem0、Graphiti 与强基线。记录 LongMemEval、LoCoMo、BEAM 两档原分、成本、P95。97% 和 60% 是目标。 |

## 登记规则

新增项从 V8-11 起编号。保留原 V8-01 至 V8-10 的工作范围和[历史状态](https://github.com/agent-memory-lab/agent-memory/blob/0fb07806a00b2fa7ea122eff6e95d4dea24715c0/docs/design/v8.0.0/task.md)。每次提交同步补充对应测试、实际运行环境与失败样本。局部通过、完整 CI、真实后端并发和独立质量验收分别记录。当前没有本次修订的端到端质量或成本数据。

### V8-26 · Reader 开发诊断补充（#70 已合入）

基于 `f31d9e8b`（#69 已合入）。旧报告先计输入超限再跳过候选及交付归因。`reader-probe/2` 保留旧互斥计数供历史对照，新增独立观察、逐题匿名序号、首个可观察失败、所有尝试的 prompt token 与实际生成输入 token。候选未交齐不代表预算内可行；未运行 Reader 的词项命中记 null，词项命中不是语义 QA。存储保真、预算可行性、正式答案正确率仍未观察。无默认策略变更，无留出集或付费调用。新增反例见 `tests/test_v8_reader_probe_observations.py`，[CI 24/24](https://github.com/agent-memory-lab/agent-memory/actions/runs/49800811833) 与 [双架构 2/2](https://github.com/agent-memory-lab/agent-memory/actions/runs/49800811854) 通过，双库归档 17004154898；真实 Reader 重跑及同池选证与排序消融另验。回退本批仅还原诊断与对应测试、台账清单。

### 最小原文片段 · #71 集成复核

同步 #70 合入提交 `e2b86fb9`，保留原诊断与源码指纹。新增预算分离反例，明确当前选择器在全事件组包后工作，无法恢复已被前置预算丢弃的候选；不将该状态计为真实证据缺失。新增测试待 CI。后续在同一授权候选快照上分离候选读取预算和 Reader 输入预算，选择后再次原生终验；真实时间前提、最终发送竞争、真实 QA 与独立留出仍待验。默认策略不变。

### V8-02 / V8-26 · #71 当前事件问答

显式入口 answer_from_evidence 串联召回、最小选证、模型授权、原生复核、单次 Reader 调用及回答前复核。新增反例见 [双库用例](../../../tests/test_v8_evidence_answer.py)。云端 PostgreSQL 首次因疑问句全词匹配缺失候选而失败三项，限定在此入口为空时按问题内容词补查，SQLite 与 PostgreSQL 复测通过。另测跨事件更正、预算独立、授权期间与生成期间擦除。真实模型验证见 [CPU 示例与边界](compact-evidence.md#一次调用完成当前事件问答)。前提仍由宿主声明。真实 QA、费用和独立验收待完成，不改变默认策略。

V8-26 追加验证。首轮 FLAN 读整包 JSON 时三题返回空数组，补充文本抽取适配器、空答及片段匹配测试。用相同事件与预算交叉比较两种模板和两种选证方式。实验只覆盖合成开发样例。

V8-26 限定条件回归。真实 CPU Reader 的短答遗漏节假日例外。抽取模式增加宿主原文交付、模型原答分列和输出超限拒答，设置固定合成例外验收。生成模型自身是否正确与宿主保留证据分别记录。

### V8-26 · 数值完整性及最终答案预算

#71 的文本抽取 Reader 按来源内数值词元的完整边界检查候选答案。小数、负号、指数、时间、比例、千分位、百分号及 Unicode 数字不得被部分引用；存在另一个独立完整匹配时仍可交付。单段无保留提示的答案也按本地计数器和实际输出额度检查，超限不交付残缺答案。新增字面边界与 SQLite/PostgreSQL 真实入口回归。该机制不推断单位、事实真值或语义充分性，不改变默认策略。当前提交待 CI 与双库验证；未使用付费模型或留出集。

### V8-26 · 问题驱动的证据提案

新增可选的自动前提发现入口，复用线上候选、最小原文选证、模型授权与两次来源复核。对同主体不同属性、跨事件一跳、修订顺序、跨窗例外、撤权和预算不足做回归。合成诊断按召回、送入模型与最终交付分别统计，详见[调用方式与局限](compact-evidence.md#从问题和候选事件生成证据提案)。语义充分性、真实 QA、独立留出集及公开基准仍待验证。

### V8-26 · 同候选语义选证和总输入预算

在 16 题合成开发诊断中，[四路对照](https://github.com/agent-memory-lab/agent-memory/actions/runs/50040546346)显示 Hybrid 已进入自动选证的来源齐全数为 16，最终带齐来源且命中词面锚点为 12。[增加可拒选的语义模型](https://github.com/agent-memory-lab/agent-memory/actions/runs/50041666211)后为 15，额外选证 3 次、113 输入 token，最终 Reader 15 次、519 输入 token。牙科保险限定与预约问题存在词项重叠，保守拒选。该观察来自用于开发的合成样例。新增合并输入上限、恰好可用和差一 token 的双库验证。不能据此报告公开 QA 成绩或成本优势。

### V8-26 · 只取证据与抽取式输出可行性

为 [#71](https://github.com/agent-memory-lab/agent-memory/pull/71) 增加独立取证入口，区分声明前提齐全与未验证的排序材料。抽取式回答在派发前检查强制输出，保留派发后校验。固定开发题和候选池，按 128、256、512 token 分档，分别计量只取证据、实际派发与最终引用。详见[独立取证与输出预算](compact-evidence.md#独立取证与输出预算)。不能据此判定公开 QA 达标。

### V8-26 · 固定候选与 Reader 预算分离

[PR #75 原生 SQLite 对照](https://github.com/agent-memory-lab/agent-memory/actions/runs/50063700315) 在开发集 79 标注轮次中复现 60 轮提交、57 轮默认组包、57 轮终验；独立 8 条候选 cap 为 60/60/60。确认丢失发生于默认组包而非长度或终验。本批迁移同一显式候选 cap 到真实 Reader 回放，协议升 /4，保留 Reader 128/256/512 模板预算、48 输出上限及重新授权。新增 8 条长轮次反例；局部编译通过，真实 Reader 和全量 CI 待新提交验证。无生产默认变更或放宽授权。旧 /3 工件独立保留，比较时分开候选预算与真实模型用量。
