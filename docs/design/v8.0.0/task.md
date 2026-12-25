# V8.0.0 任务台账 · 修订 12

2026-12-25　|　[需求与设计](requirements.md) · [实施计划](plan.md) · [架构](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [PR #49](https://github.com/agent-memory-lab/agent-memory/pull/49) · [上次台账](https://github.com/agent-memory-lab/agent-memory/blob/4d2903f4056d5bc170fb24bb3fbc47b6fe43e5f0/docs/design/v8.0.0/task.md)

## R12 当前任务 · 主动问答

**第一优先级**　把认知状态、充分性判断与主动检索接入同一次真实问答。[架构](architecture-r12.md)规定责任边界，[计划](plan.md)规定对照。当前基线为 [4d2903f4](https://github.com/agent-memory-lab/agent-memory/tree/4d2903f4056d5bc170fb24bb3fbc47b6fe43e5f0)。阶段 01 保持开放，02 与 03 联合研发。未通过正式问答、质量和费用验收，保持默认行为。

| 编号及关联项 | 状态 | 本轮交付与可核查的完成条件 |
| --- | --- | --- |
| R12-A · V8-01、02、28 | 复用冻结协议，待本版全量核对 | [协议](../../../experiments/public_longmemeval/protocol/manifest.json)与投影只提供开发 50 题，先过滤未来来源。逐题核对紧凑组与主动组首包一致，答案冻结前不可读取标签 |
| R12-B · V8-06、12、13 | 实验接入，模型表现待验 | [真实问答](../../../experiments/public_longmemeval/v8_active_qa.py)记录初始支持、未决原因和补查选择。构造只改变主体、日期、更正或回答精度的配对反例，报告过早停止与无效补查 |
| R12-C · V8-03、11、26 | 实验接入，生产双库待验 | 同一问题最多一次定向补查，按新材料复答。核对初始材料已经可装但缺前提的情况、无新增、过期、无预算与被撤权。逐轮记录真实调用与终验 |
| R12-D · V8-09、26 | 首批真实诊断完成，负收益，正式验收未通过 | [工作流](../../../.github/workflows/v8-active-qa.yml)运行紧凑 BM25、主动决策、全预算 BM25。[评分](../../../experiments/public_longmemeval/v8_active_score.py)在冻结后执行。记录 50 题逐题增退、44/6 分项、引用、独立诊断与完整成本，未通过校准不得报告正式 QA |
| R12-E · V8-02、03、28 | 后续对照 | 增加相同调用数无补查、固定补查、256 Token 压力档、无记忆、E5、RRF 和原文强基线。按来源缺失、冲突、压缩、阅读和评分归因，按同成本比较有据答案净收益 |
| R12-F · V8-09、10、20 | 验收待条件满足 | 校准独立裁判，冻结方法和成本上限，再启用 450 题独立留出。学习只在独立任务族、时序和工具版本上评估。无净收益则保持停用 |

### 修订 12 实施记录

- [PR #82](https://github.com/agent-memory-lab/agent-memory/pull/82) 的 [ca6b4bce](https://github.com/agent-memory-lab/agent-memory/commit/ca6b4bcee719c9659dddec7b6140a010b7028e76) 已启动[三组真实问答](https://github.com/agent-memory-lab/agent-memory/actions/runs/51746367897/job/159968876008)。评测按该提交冻结，结果按原运行登记。后续增加原生验证和日志复盘，不重复触发。计入真实模型预测前仍需核对 50 题封存清单、计量及独立判分。
- R12-B、C 已另接[原生事件问答](../../../experiments/public_longmemeval/v8_active_native.py)。[SQLite 回归](../../../experiments/public_longmemeval/tests/test_v8_active_native.py)使用真实临时库和受控 Reader，核对补查、作用域、预算、冲突、回执、注册事实分流及引用与非引用材料的擦除。未跑原生 PostgreSQL 问答与原生模型质量验收。
- R12-D 已有[配对复盘工具](../../../experiments/public_longmemeval/v8_active_triage.py)。先比较紧凑与全预算基线，再检查主动组何时过早停止、补查未增益或补证后仍误答。50 题配对以同一份预测为准，判分未决不算作修复或退化。首次提交后新增代码仅用于原生验证和离线分析，当前开发结果仍待核对。

### R12-D / E 复核记录

- 2026-12-25 21:55 CST：实现匹配对照的受控私有提案恢复，并补单元反例：无效评估、充分且固定补查无新增、恢复时拒答/无效引用、读后失效。保持原始交付门槛，记录原停止原因；未决缺证无进展仍停止。未改原三臂已封存实验。CI 与真实配对收益待验，不计为质量改善。

- 2026-12-25 20:49 CST：固定 ca6b4bce 的[原三组真实问答](https://github.com/agent-memory-lab/agent-memory/actions/runs/51746367897/job/159968876008)已成功结束。原日志 ACTIVE_CONTROL/RESULT 封存摘要一致（21ec53965c70237f9b17307be4d6e8cdaf5352f95443f95f5ba367d27defe512），数据 d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442；协议及开发 ID SHA256 一致，50/50 覆盖与 50/50 判分逐题匹配，44 可答/6 拒答/79 标注轮，未决 0。通过连接器复现 triage 的输入、边界及配对检查，未执行原 Python CLI（云端容器 DNS 受阻）。独立 GPT-OSS-20B 未正式校准，formal_gate=false、qa_accuracy=null、actual_cost=null。
- **R12-D 负结果**：紧凑 BM25 / 全预算 BM25 / 主动组诊断 yes 为 17/16/7（50题）；可答 12/12/3（44题），拒答 5/4/4（6题），no_delivery 1/2/25；标注来源最终送齐 26/26/21，引用齐全 17/20/4（44题），yes且全部标注引用 10/9/2。主动对紧凑 +1/-11，差 -20pp，探索性配对 95% CI [-32,-8]；对全预算 +2/-11，-18pp [-32,-6]。Reader calls 50/50/89，input 31131/50304/72453，output 421/547/1210；每 yes token 1856/3178.19/10523.29；P50 63.80/102.39/171.21s、P95 67.78/112.78/178.20s，检索 P95 186.94/278.92/632.38ms。裁判 79 calls，19002/3236 input/output。以上为诊断和实际计量而非正式准确率、语义引用充分性或货币成本；非严格256档。
- 失败归因（匿名评分后）：39/50补查，34/44可答，5/6拒答；可答补查中18题初始标注齐全，29/34未新增标注轮，5/34新增，3/34补齐。19 道初始标注齐全的可答题最终未交付；7 道最终送齐的可答题被裁判否定。停止为 review_invalid 11、unsupported 11、invalid 3、abstain 15、answered 10。主动相对紧凑唯一修复 case-0d03f8a5e6f40550a344546c（时间题，1→2/2），11 退化中 5 review_invalid、3 unsupported、1 abstain、2 answered；10 为可答且初始标注齐全，1 为拒答。标注齐全仅表示来源覆盖，不能证明前提充分，未公开原始问答。
- R12-E 优先分离评估协议不可解析、补查是否有用、交付门槛及真实语义支持。冻结旧三组不重跑；先以配对反例复核 review_invalid 的受控恢复（同样的原始证据仍经授权终验，不把解析失败当作事实充分），以及 sufficient/no-progress 原包复答、无关新增来源不应被迫引用的匹配诊断；缺失/冲突未解决仍不得交付无据结论。用相同两次调用上限和模板比较 review_only/fixed_probe/adaptive 的原始提案与统一前提级门槛，记录真实用量、应拒误返、误拒、逐题增退；未核实时费用、裁判及新冻结协议，不启动新推理、不触碰450。当前 CI 51766364328 二次复测22/24（两个macOS再次cancelled），容器2/2；保持实验隔离和未合并。

- 2026-12-25 17:50 CST：为 R12-E 接入调用上限匹配的 `review_only`、`fixed_probe`、`adaptive` 实验入口及四项受控 Reader 回归。原三组 CLI 和评分不变，不重复启动 [51746367897](https://github.com/agent-memory-lab/agent-memory/actions/runs/51746367897)。本批新增测试待 CI；未执行匹配三组真实推理。已解析提案仅作为私有诊断，与交付分别计量，不证明前提级语义支持。仍需绑定主体、属性、时态、版本的前提级语义核验及匹配三组独立冻结评分。

- [60bc745a 的 CI](https://github.com/agent-memory-lab/agent-memory/actions/runs/51747278730) 24/24 通过，[容器](https://github.com/agent-memory-lab/agent-memory/actions/runs/51747278675)两个架构通过。[双库归档](https://github.com/agent-memory-lab/agent-memory/actions/runs/51747278730/artifacts/17835936544)共 8,947 项，8,946 通过，SQLite 跳过 1 项 PostgreSQL 专用锁交错测试，另有 2 项升级回滚演练通过。29 项新增回归在 Linux、Windows 和 macOS 分别通过。此处只记录该提交。
- 接续[同成本对照复核](https://github.com/agent-memory-lab/agent-memory/pull/82#issuecomment-8060221500)。增加同一问题两属性、跨主体词义碰撞和缺口词退回原问题的受控反例。原生入口可阻断遗漏初始来源的提案。但两条引用齐全、模型错误合并不同主体时，仍可能产生未验证的候选答复。后续要检验前提与主体、时态及修订的对应关系。引用齐全不得记作语义支持。
- 脱敏复盘增加 16 种两组裁判结果组合、单侧及双侧未决、预测摘要不一致和开发 ID 变动的验证。使用 `resolved_pairs` 和 `full_delta_pp` 并列汇报。首轮三组和下一轮匹配调用上限的检验分别登记，禁止混用。

### 诊断起点

- [12 月 25 日预算与坐标回放](https://github.com/agent-memory-lab/agent-memory/actions/runs/51735285473/job/159933393550)的 `packed` 在 BM25、E5、RRF 上分别有 14、10、13 题保留全部标注整轮，分母为 44 道可答题。新增无损分组与原补查方案等分。此轮没有运行真实问答，不能转记到 R12-D。
- 用匿名编号与[早期四路记录](https://github.com/agent-memory-lab/agent-memory/actions/runs/51234653392/job/158256139638)对齐题型、应拒答标志及可见性。BM25 初始能容纳的 33 道可答题中，26 道缺完整标注整轮，原补查未修复这些题。应盲跑全部 50 题，再在评分端分析这个子集。禁止在运行时使用匿名编号、题型或标注筛选策略。
- 优先复核知识更新、跨会话及时间题。6 道历史标注均可见的知识更新题中，没有一个现成方案覆盖同一题两条标注来源。两条都命中也不保证知道哪一条有效，需按问题分别判定新值、历史值与变更解释。

### 并行任务和交接

[PR #78](https://github.com/agent-memory-lab/agent-memory/pull/78) 继续核对独立接收与恢复。[#71](https://github.com/agent-memory-lab/agent-memory/pull/71)、[#72](https://github.com/agent-memory-lab/agent-memory/pull/72)、[#79](https://github.com/agent-memory-lab/agent-memory/pull/79)、[#80](https://github.com/agent-memory-lab/agent-memory/pull/80)、[#81](https://github.com/agent-memory-lab/agent-memory/pull/81) 分别跟踪最小选证、候选预算、语义诊断、分波预留和补查实验。各分支能力在合入并复测前独立记录。每轮先查现有运行和提交，避免同分支并发修改、重复推理或覆盖结果。

同一组实验结束后，登记基线和工作 SHA、处理协议、实际参数、运行链接、可判分分母、修复与退化、费用和 P95、CI 与审查、风险和回退。已实现、已验证、已合入、效果达标分别记录。缺证时将对应项标为待验证。

**当前阶段 01 · 可信状态**。[dev/v8](https://github.com/agent-memory-lab/agent-memory/tree/dev/v8) 已接收 PR #49，后续按该分支核对。01F 和 01G 已覆盖 SQLite 与 PostgreSQL 原生恢复、现行来源修订、范围失效及受限登记。[联合回归](phase-01g-validation.json)按同一次测试运行计数。[01H](phase-01h-validation.json) 已验证同库单角色交接。[MVP 示例](../../../examples/v8_mvp.py)已接通写入、更正、历史引用、受限复核和撤权。V8-22 已将遗忘后写入引起的错误引用固定为回归。每批按[复核步骤](plan.md)复跑旧模块并检查新反例。01I 独立接收与恢复按在研分支单独复核。独立接收端、外部授权和真实效果仍待验收。历史结果见[前期验证](validation.md)与[12 月 12 日记录](followup-2026-12-12.md)。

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

### V8-26 · Reader 开发诊断补充（历史记录）

基于 `f31d9e8b`（#69 已合入）。旧报告先计输入超限再跳过候选及交付归因。`reader-probe/2` 保留旧互斥计数供历史对照，新增独立观察、逐题匿名序号、首个可观察失败、所有尝试的 prompt token 与实际生成输入 token。候选未交齐不代表预算内可行；未运行 Reader 的词项命中记 null，词项命中不是语义 QA。存储保真、预算可行性、正式答案正确率仍未观察。无默认策略变更，无留出集或付费调用。新增反例见 `tests/test_v8_reader_probe_observations.py`，待 core / postgres-live / 完整 CI 验证；真实 Reader 重跑及同池选证与排序消融另验。回退本批仅还原诊断与对应测试、台账清单。

### V8-02 · 候选深度与长轮次准入诊断（历史记录）

[诊断协议与回退](phase-02-candidate-depth.md)。同一 BM25 排名按 8/16/32/64 深度比较原始候选、4096 字符静态准入、有限补位。冻结后才评分，明确区分召回缺失、长度排除和补位收益。云端局部专项 6/6；真实开发集、原生存储校验、Reader 与完整 CI 仍待验收。无模型调用，无默认策略变更。

追加：5ab6dde1 专用工作流通过，Top-64 排名覆盖 76/79、41/44，四档长度过滤未损失标注轮次。下一步 [原生候选阶段追踪](phase-02-candidate-depth.md) 比较默认 1200 估算 token 组包与显式独立候选 cap；真实 SQLite 回放待新提交 CI。

2026-12-21 同步 `9c3fcb35`：保留 #73 的 BEAM 分档目标与 #62 的块授权条目。历史专用工作流 50063812891 已完成 50 道开发题原生 SQLite 回放（44 道非拒答、79 个标注轮次）：默认 Top-8 候选 60/79，组包与终验 57/79；显式候选 Top-8 为 60/79，Top-64 为 76/79，完整 41/44。均非严格 256 Token 的问答正确率。新 SHA 的 CI、容器及专用回归待验；不启用默认策略，不访问留出答案或进行付费模型调用。


<details>
<summary>R11 预算、索引、历史交付记录和 R10 工作包</summary>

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

</details>

- R12-E 独立预测封存准备：新增 `v8_matched_qa.py` 与 `test_v8_matched_qa.py`，共享冻结 Reader pin 和盲开发输入；显式 300 调用上限、原 R12-D 默认 200 不变。三臂逐题身份、首包、评估输入长度、dispatch 总账、可见来源、引用子集、恢复提案与交付分离均进入封存验证。离线测试覆盖篡改账本、跨来源、重复 ID、恢复越权交付和摘要漂移；本提交待 CI 验证。独立评分/裁判校准、真实 QA、费用账本及原生双库 QA 未验，450 留出不动，不发起模型实验。

**R12-E 运行预占与独立诊断（2026-12-25）**：匹配入口在盲输入核验后、Reader 初始化前按输出路径独占创建 `.attempted`，即使崩溃也保留，已有预测或已尝试路径禁止重新推理。此机制只覆盖同一共享文件系统同一规范化输出路径，跨 runner 仍需工作流身份、预算账本和预占协调；不能借换路径重复实验。新增 `v8_matched_score` 校验封存摘要、固定开发集合、可见来源、44/6 与 79 标注轮次；同题私有 proposal 和原守卫 delivery 分开诊断，同题同状态/文本复用裁判，未决单列且报告配对上下界。当前仅提供离线覆盖 CLI 和注入裁判接口，真实裁判适配、校准及工作流待接入。六项新增专项测试待 CI。无真实 QA 质量提升声明，旧 R12-D 协议和默认策略不变。

**R12-E 固定裁判接口**：在第一批独立封存评分基础上复用 R12-D 的固定 GPT-OSS 裁判与官方评价提示；真实裁判依赖仍从原工作流所列的固定历史 SHA 组装。仅显式同时提供 `--upstream` 与 `--judge-weights` 后启用，输入封存、标签集合和可见来源全部通过后才懒加载。封存约束保证交付答案等于对应提案，同题状态/文本去重后至多 150 次裁判请求，实际物理调用、预填与生成账本单列校验；提前拒绝及未决不伪造调用。正式 QA、引用语义充分性和货币成本仍未知。本批只接诊断接口及离线反例，不修改或触发真实实验工作流；待核验跨 runner 防重复、预算与裁判校准。

**R12-E 同首包精确核验与离线组装（2026-12-26）**：匹配封存升级为 `v8-matched-qa/2`，逐次物理回执绑定实际渲染 prompt 的 SHA256，三臂首轮同时核对长度和摘要，拒绝同长度异内容及缺失/非法摘要。摘要仅保留在私有封存内，不输出原文。新增独立 `v8-matched-preflight.yml`，复用历史固定裁判依赖与官方提示，使用替身后端验证签名、提示构建、懒加载和计量；不下载数据、权重、不进行模型推理，不改变原三组工作流。待 CI 和离线组装结果；正式运行仍需跨 Runner 唯一预占、实际预算和裁判验收。

**R12-D 后验输出包络与 R12-E 运行时限（2026-12-26）**：回读 [原始真实作业](https://github.com/agent-memory-lab/agent-memory/actions/runs/51746367897/job/159968876008)，50 道开发 ID 完整、44 可答/6 拒答、79 标注轮、CONTROL/RESULT 预测摘要一致。对已经生成并诊断判分的三个输出取逐题 yes 并集：21/50（可答 16/44），29 题无一臂判 yes；不是正式准确率、不是可部署选择器或未来算法上界。26 道紧凑 BM25 初包标注齐题中，三臂并集 13/26；18 道不齐题并集 3/18。全预算 BM25 相对紧凑增加 19299 Reader tokens，修复 3、退化 4；主动增加 42111，修复 1、退化 11。表明不能只靠路由既有策略或扩大输入解决质量。新增离线 triage 包络与初包分层，区分 no_delivery 与 unresolved；测试待 CI。不得以金标选择运行策略。
 
原作业实际 Reader review 50 次共 3461.242s、33838 tokens，主动 answer 39 次共 4016.102s、39825 tokens。按历史均值估算，三臂分别 150 次 review 与 150 次 answer 单 runner 模型时间约 7.17h，超过原 330min 工作流限制（未含裁判和准备）；同题精确首包、固定种子下共享一次评估可将上限物理 Reader 从 300 降至 200，估算约 5.25h，仍需独立验证与分段资源规划。共享须记录实际物理用量及每臂独立部署逻辑用量、同一评估输出摘要与授权终验，不直接改变现有 R12-E 封存协议。先验证按需 Answer-first/原包提案和前提级语义支持，再安排真实同调用对照；450 留出隔离，未启动新推理。
