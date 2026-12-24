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

### V8-26 · 固定坐标双 Reader 计量（2026-12-24，待执行）

在独立 #81 实验分支复用 #71 `428cac4f` 的原生选证和 #79 `41871cf6` 的完整时间分组渲染；旧 QA 接口固定 `ee526a6e`。三检索臂在重新冻结的同一有序 Top-8 候选中，保留实际原生选中的坐标或失败的强制组包坐标，分别计量旧完整输入与新完整输入，并报告预算穿越、退化和不可计量分母；无记忆臂为不变控制。只用固定 50 开发题无标签投影，原始数据校验后删除原始文件和 gold，不生成答案、不读取留出标签、不上传原文、候选或预测，公开日志只保留匿名编号、计数和摘要。旧候选归档已清理，因此重新冻结而非声称复用原有顺序；HF tokenizer 不替代 GGUF 认证。新脚本与专用工作流待 CI，未取得效果增益，不改默认策略；回退仅还原该诊断、测试、工作流和本条登记。

### V8-26 · 固定候选紧凑编码与联合选证消融（2026-12-24，待执行）

两次历史同坐标诊断 51541899439/51542037757 的 200 条匿名记录逐项一致，重新冻结的有序池 SHA256 一致；三检索臂原预算内55/149，分组36/149，94个原强制组包失败零恢复。保留负结果，不启用分组默认。下一消融复用 #81 compact transport 与 #71 focused_premises/minimum_evidence：固定原坐标先计完整紧凑 Chat 输入，只有 mandatory_update 原失败实例才尝试同一必要来源集合的非连续联合选择，任何替代方案不得改变该来源集合；结构可行不等于语义充分，不能用来自动确认答案。保留完整日期、角色、原文、限定与反证提示，16 分片上限，256 完整输入，记录紧凑恢复/退化、独立联合恢复及拒绝原因。无生成、无答案或留出标签、无默认策略改变，真实 HF 及独立裁判验收待执行。复现专项 `python -W error -m unittest -v experiments.public_longmemeval.tests.test_v8_grouped_meter_replay`，真实工作流按固定版本在临时私有目录执行，清理候选。回退本消融提交即可。

### 2026-12-24 · V8-26 · 按原精度序列化时间

固定 #71 428cac4f、#79 41871cf6、候选构建 ee526a6e 和 Qwen 分词器 5f9e4d49。保留原计划的所有来源、次序、原文区间和更正，按 UTC 整分钟可逆地省略零秒与冗余时区。非整分钟或非零偏移保持原值，逐条校验时刻和截止时间。非起始片段另带原始说话人。仅作输入计量，不修改默认路径。

按同一 50 题开发集的可见会话和 BM25 前八名，原有各诊断列与运行 51559999390 的 BM25 逐题一致。49 可计量、1 未形成计划。按完整聊天模板计算，256 内从 20 到 22，新增 03a285dd（274→254）及 08a6fce2（276→252），无退化。49 份计划合计 19759→18627，包含未发送的超限计划，不是推理用量。E5、RRF、无记忆按同一脚本另验。无回答生成或标签选策。复现见 v8-grouped-meter-replay 工作流及 python -m unittest experiments.public_longmemeval.tests.test_v8_grouped_meter_replay。HF 计量不证明部署分词一致、充分性或 QA 提升。回退时去除 minute 组。

### 2026-12-24 · V8-26 · 锁定原生必选区间后按余量补一轮

新增独立诊断，使用原生选中包或整个强制超限尝试。逐项复核版本、日期、原文和更新来源。保留全部区间和编号，用可逆的 UTC 分钟表示择短，最多追加一个相关整轮。完整聊天模板计量，超限不发送。没有替代审核、权限复核或语义充分性判定。默认路径和工作流不变，回退可移除两个实验模块及专项测试。

复现时按 v8-grouped-meter-replay 的 native-work 组装固定 #71 428cac4f、#79 41871cf6、QA ee526a6e 及本分支诊断，再将 v8_locked_refill.py 和 v8_locked_probe.py 放入同一实验包。执行 python -W error -m experiments.public_longmemeval.v8_locked_probe BLIND_DIR QWEN_TOKENIZER，可另加 --novel-only。专项及相关架构回归 134 通过。固定开发 50 题 SQLite BM25 Top-8，HF 5f9e4d49，256 完整输入。盲选后仅按标注坐标独立计分，未生成答案。普通补充与只补新查询词两组坐标摘要分别为 bc7f99f91041d1b1a10f4f41821418d7d0b5918943f1bee95f65939d6f8b7035 和 f97c3ac22c3193d09a8666955683e8429971219b4c3cfed6f4b70987852eab7c。

按原生、分钟、择短、锁定补充、只补新查询词顺序，可发送计划为 20/22/23/23/23，合计可发送输入 4360/4510/4610/5138/4931 Token。标注轮完整保留 7/7/7/9/8（分母 79），整题标注轮齐全 3/3/3/4/4（分母 44）。锁定补充新增 4082a1f9，零退化，按题一万次配对重采样种子 20261224，探索性 95% 区间为 0 至 3 题。原来 29 个超限救回 3 个，仍拦 26 个，另 1 题无计划。与上轮自由重选的 4/44 持平，保留全部原区间但增加输入。仅开发集结构指标，四路实测与独立 QA 另验。

### 2026-12-24 · V8-26 · 核对成功组包前的强制证据

补齐一个反例。即使最终所选片段与引文相符且保留所有更正，仍可能丢失原强制组中的主证据，或把必选原文截短。诊断在 #71 计量回调中捕获实际强制组包，要求选中的同版本证据逐项覆盖原始区间，拒绝同 Token 数替换、漏引和截短，允许扩展成整轮。回退当前诊断改动不影响默认策略。

新增反例先失败。复跑上一条专项及关联回归 135 通过，强化等长反例后 python -W error -m unittest experiments.public_longmemeval.tests.test_v8_locked_refill 共 9 通过。重跑固定 BM25 50 题，补充组坐标摘要、可发送计划和输入总量均与上一条相同。26 个超限计划中只将原文区间用换行拼接仍有 13 个超过 256 Token。在保持相同系统提示和问题、仅以空日期和编号原文对做临时成本拆分时仍有 21 个超限。拆分仅用于判断开销，未删除实际发送计划的时间或说话人。下一步在绑定阶段识别最小事实和依赖，不能在组包末端丢弃已要求的证据。

### 2026-12-24 · V8-26 · 超限归因复现

将只计原文的诊断接到 v8_locked_probe。仅针对已被完整模板拦截的计划，独立计算锁定区间换行拼接后的 Token 数，不允许以此缩短、发送或改变计划。只输出汇总数量。可选回调默认关闭，回退不影响选证。补登此前 5 个片段实验测试文件的 Git blob。

按前述固定版本重跑 50 题 BM25，固定与补充两组各有 26 个超限，其中 13 个只计原文即超限，锁定补充坐标摘要和 5138 个可用输入 Token 不变。执行 python -m pytest -o addopts= -q experiments/public_longmemeval/tests/test_v8_{locked_refill,compact_selection,fragment_packet,grouped_meter_replay,windowed_fragment_packet,fragment_obligations_probe,fragment_transport_probe}.py tests/test_architecture.py，153 通过。单独编码原文受分词边界影响，不是理论下界。

### 2026-12-24 · V8-26 · 固定有序池的锁定补充与分离计分

[原分钟编码运行 51571886015](https://github.com/agent-memory-lab/agent-memory/actions/runs/51571886015) 已成功，200 行旧列逐项一致。三路原有 55/149→67/149（BM25 20→22、E5 17→24、RRF 18→21），新增 12 份，0 退化，无记忆 50→50。原 23 题中 3 题至少一臂新增，20 题仍三路超限。[增退与用量明细](https://github.com/agent-memory-lab/agent-memory/pull/81#issuecomment-8032149394)。仅计量，无问答正确率。

新一轮要检验来源锁定后补充是否实际增加完整标注轮次。复用原有只读工作流，一个候选池内对照原生、分钟、可逆择短、锁定补充。旧运行已清理候选，重建后有序 Top-8 SHA256 必须与 51571886015 相同。强制包与实际送入 Reader 的编号、原文区间和时间绑定。无标签选择进程只将计数和坐标写入 runner 的私有临时路径，冻结摘要后另一个进程才取得原始公开数据，仅匹配固定 50 个开发 ID 的标注轮，非开发题不参与计分。按 44 题、79 轮核验分母。超限不计交付，不推断语义支持、回答或拒答。输出匿名计数，无生成和预测上传，结束清除临时文件。未改变默认路径。回退本次工作流、计分模块和可选冻结参数可恢复原计量。

复现见 v8-grouped-meter-replay.yml。固定 #71 428cac4f、#79 41871cf6、ee526a6e 的 Python 3.13 环境，python -W error -m unittest experiments.public_longmemeval.tests.test_v8_{locked_refill,locked_score,grouped_meter_replay} 共 24 通过。当前分支相关八个实验文件与架构共 157 通过。云端单臂用新增 pair 计量及独立计分函数复核 BM25，四方案依次可发 20/22/23/23，完整标注轮 7/7/7/9，整题齐 3/3/3/4，完整输入合计 4360/4510/4610/5138。新四路与独立语义 QA 待验证。

### 2026-12-24 · V8-26 · 自述范围与提示压缩分离验证

[四路 51581243056](https://github.com/agent-memory-lab/agent-memory/actions/runs/51581243056) 冻结后独立计分，200 行旧列一致。旧版、分钟、择短、锁定补充在三路有计划的 149 项中分别 55、67、71、71 可发。补充比择短多用 769 个可发输入 Token，仅 BM25 4082a1f9 多一题标注整轮齐全。原 20 题仅 22e829d1 的 E5 进入预算且标注触及 0。

另做 BM25 开发集离线反事实。建议中的否定触发了更正保护。只在主机预先指定本人陈述为来源域、原尝试超限时枚举至多 256 个组合，保留每个原用户片段并可扩为整轮，显式更正整轮保留。外部强制锁不可删除，遇到必要助手证据或显式助手更正退出。按查询覆盖、完整主证、完整输入开销择优。仅作为独立候选，不能把原生已锁定输出降格，不能用英语词面判断代替主机授权或语义审查。

按 v8-grouped-meter-replay 的三个固定版本准备 native-work，叠加本分支 v8_firsthand_*.py 和 v8_locked_score.py。用 python -W error -m experiments.public_longmemeval.v8_firsthand_probe PREPARED TOKENIZER PRIVATE，另进程 python -W error -m experiments.public_longmemeval.v8_firsthand_score PRIVATE SHA256 DATASET。只输出脱敏计数，私有坐标在计分后清理。两次实现的 50 条坐标文件逐字节一致，SHA256 cafc35fc91c2299e8dcca366557c0e6f7dd61e4c09cd914a54315e04611718f3。锁定补充对照与四路 BM25 50/50 一致。原提示、仅自述、仅短提示、两者同时，预算内 23/35/24/37 题，标注原文整轮 9/18/9/18（共 79），整题齐全 4/6/5/7（共 44）。原 20 题仅自述可装 11，整题新增 004dd310、07a48927。短提示会令 0f520805 丢一轮，不提升默认。无生成、无留出，语义充分、拒答、独立效果均未验。

python -W error -m unittest experiments.public_longmemeval.tests.test_v8_{locked_refill,locked_score,firsthand_plan,grouped_meter_replay} 32 项通过，新增模块及修改文件 ruff 通过。回退只需停用独立探针，原路径默认不变。
