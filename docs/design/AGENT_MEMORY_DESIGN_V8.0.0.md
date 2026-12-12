# Agent Memory v8.0.0 — 证据充分性驱动的自适应记忆运行时

- 设计状态：**PROPOSED_RESEARCH / 待验收**；日期：2026-12-12。
- 继承：[v7.3 证据驱动查询与可撤回经验](AGENT_MEMORY_DESIGN_V7.3.0.md)及[v7.0 完整目标合同](AGENT_MEMORY_DESIGN_V7.0.0.md)。源码基线：`87154e98511c06a38b223b85f53365e6633f0983`。
- 本文是新架构研究版本，不是软件、API、数据库版本发布，不替换现有默认策略。实施与验收分别见 [plan](v8.0.0/plan.md)、[task](v8.0.0/task.md)、[validation](v8.0.0/validation.md)、[manifest](v8.0.0/manifest.json)。

## 1. 核心目标与设计依据

从“检索若干记忆”转为“在授权、时间语义和资源约束下，为问题取得充分、可追溯的证据，并交付可验证答案”。保留 V7 的原文、事实接纳、双时态、可刷新问题、依赖失效、内容/新鲜度证书分离、增量维护、proof-only、撤权擦除与恢复合同。V8 重组读取算法及其与长期知识的连接，不新建第二套记忆库、权限系统、任务队列或模型网关。

历史真实开发集实验（50 dev / 44 有标注非拒答题 / 79 个 labelled turns，512 估算 token 窗口、2048 内容 token / 10 items）给出如下瓶颈。指标是证据覆盖，不是 QA accuracy。

| 机制 | Session Recall@10 | Full-turn macro | All-turns-full |
| --- | ---: | ---: | ---: |
| Turn-aligned BM25 | 94.9242% | 81.0606% | 70.4545% |
| Turn-aligned native RRF | 92.6515% | 79.9242% | 70.4545% |
| E5 rank-only | 94.9242% | 77.6515% | 70.4545% |

候选及 RRF 后完整覆盖 78/79 个标注 turn，最终只完整交付 58/79；21 个未完整交付中有 20 个在候选中已经完整存在。至少 5/13 道 native 未完整题存在同预算、同候选范围内的历史完整交付见证，但不能由此认定全部可修复或已实现该选择器。E5 重排未通过质量门槛；不盲目扩大候选池或重复全量 E5。

原始记录：[候选归因](https://github.com/agent-memory-lab/agent-memory/actions/runs/48724591706/artifacts/16491939242)、[E5 三臂](https://github.com/agent-memory-lab/agent-memory/actions/runs/48740835862/artifacts/16500620406)。当前优先级是证据组合与交付完整性，然后验证真实 QA、长期知识与成本收益。

## 2. 总体架构

```mermaid
flowchart TB
  Host["可信宿主：身份、Scope、时间、预算"] --> QC["Query Compiler / QueryContract"]
  Host --> Capture["V7 Capture / Admission / 生命周期"]
  Capture --> Raw["L0 原文与版本化来源"]
  Raw --> Facts["L1 事实、实体、本体及双时态"]
  Facts --> Views["QuestionService / L2 / L3"]
  Views <--> Refresh["依赖、Delta、Proof-only 与刷新队列"]
  QC --> Route{"注册问题？"}
  Route -->|是| ReadView["受治理精确视图读取"]
  Views --> ReadView
  ReadView --> Guard["Final Delivery Guard"]
  Route -->|否| Alloc["Wave Budget Allocator"]
  Alloc --> Recall["Native / 可选独立 Dense / Hybrid"]
  Raw --> Recall
  Facts --> Recall
  Recall --> Portfolio["Evidence Portfolio：互补性、完整性、预算"]
  Portfolio --> InputGuard["模型输入权限与来源重验"]
  InputGuard --> Assess["Reader / Evidence Sufficiency"]
  Assess -->|合法缺口且有预算| Alloc
  Assess -->|充分性候选| Guard
  Assess -->|不足、冲突或预算耗尽| Partial["Partial / Unknown / Conflict"]
  ReadView -->|不可用| Partial
  Guard -->|有效| Answer["答案、证据引用及范围说明"]
  Guard -->|失效| Partial
  Assess --> Replay["Decision Record / Trace / Replay"]
  Replay --> Eval["独立配对评测与成本门控"]
  Eval --> Policy["离线学习与政策候选（后续）"]
  Policy -.经宿主批准和验收.-> Alloc
```

| 模块 | 目标职责 | 现状及边界 |
| --- | --- | --- |
| Query Compiler | 问题分解为可信义务、实体、关系、时间、精度及允许路由 | 复用 `QueryContract`、`EvidenceRequirement`、`coverage_plan`；扩展尚待实现 |
| Wave Budget Allocator | 在多轮补证之间保留与分配证据容量 | 本次 opt-in 研究补丁；真实 SQLite 集成待跑 |
| Evidence Portfolio | 同候选池内选择互补证据及合法正文片段 | Anchored Portfolio 研究路线；独立真实消融待执行，不纳入本次代码 |
| Evidence Sufficiency | 需求支持、冲突、缺口、时态与闭合覆盖检查 | 复用 ReaderAssessment、typed gaps、CoverageReceipt、TemporalResolution；语义充分性仍待验证 |
| Continuous Knowledge | 长期问题实例、依赖、水位、即时失效、内容/证书、proof-only | 继承 QuestionService 和 V7 刷新合同；新增效果验收待做 |
| Learned Memory Policy | 在可审计轨迹上离线学习查询与停止策略 | 后续 SFT / GRPO 研究；不在本次训练或部署 |

## 3. Query Compiler 与四时态

输入为可信宿主冻结的 QueryContract；输出为有限需求图：需求 ID、查询文本、实体/属性/事件关系、时间约束、精度、允许路由与覆盖域。模型可以提出需求或选择合法 route，由宿主审核绑定；不能直接扩大 scope、身份、查询时间或自签完整性。沿用已有实体候选、别名及本体接纳机制，不能将词面相等当作实体消歧。存在歧义或矛盾时保留候选及来源，不强行合并。

区分以下四个时间坐标，不用检索系统当前时间替代业务事件日期：

- 对话/记录时间：来源何时被说出或记录；
- 事件/有效时间：事实何时发生、成立或失效；从正文和业务语义取得；
- 问题时间：相对时间的参照点及用户要求查询的时间；
- 系统知识时间：系统何时接纳/更正事实及指定知识快照。

保留 V7 的 `valid_at` / `known_at` 双时态读取语义，事件日期推导不能仅依赖 `occurred_at`，交付仍使用当前授权与擦除状态。现有 SQLite 原文 research adapter 不支持完整双时态历史重建，继续明确返回 partial，而非降低语义。

## 4. 有界预算分配：第一阶段实际改造

现有 `EvidenceResearchLoop.answer` 每次向 backend 传递原始完整 token budget，累积证据超过总预算时终止。新开关：

```python
EvidenceResearchLoop(backend, reader, reserve_research_budget=True)
```

仅适用于有输入守卫、当前开放式多需求、native-only、关闭 current-state、没有精确 reader-budget 的查询；至少两轮、128 估算内容 token、两个全局证据位置。注册问题、历史查询、封闭枚举/否定、semantic/census route、精确 reader-input 合同及默认 False 路径不变。宿主必须保证 backend 遵守较小的子查询预算。

令全局内容预算为 B、唯一证据条数上限为 K，当前唯一证据集合 S。剩余预算 b = B - sum(token_estimate(e.text))，k = K - |S|。首轮取约一半；后续按本轮尚待搜索数 d 均分剩余容量。每次查询 cap = min(b, max(64, floor(b/d)))，条数受 k、原 query.limit 和 max(1, floor(k/d)) 约束；首轮 d=2。b 不足 64 或 k 耗尽时不再发新搜索。首轮比例是固定可证伪假设，不是已校准最优值。

- 子 contract 只缩小预算和 limit；原始 contract 仍绑定 reader、planner、所有授权重验和最终交付。
- 以正文与来源版本绑定后的精确 key 去重；后端超出子预算或返回意外 coverage receipt 时拒绝。
- 有新证据但后续缺口容量不足时，允许 reader 先评价已取得的证据；未执行搜索不记为 attempted。
- 原有全局证据预算、轮数、调用、模型调用、transport reservation、deadline、最终 guard 调用槽全部保留。真实 tokenizer 与 API 账本仍由宿主提供。
- 不裁剪封闭 census 后保留原 receipt；不绕过最终来源/权限守卫；不以支持引用存在证明答案语义蕴含。

## 5. Evidence Portfolio：候选内组合选择

与第 4 节分开消融。固定同一候选池、来源版本、排序、授权及 2048/10 cap，对已合法的证据片段或 whole-window 建立多个候选方案；以需求覆盖、互补性、语义关联、可靠来源与时间一致性作为待验证目标，避免重叠及重复内容消耗。保持关键首命中约束，在预算内寻找组合而非只对单片段排序。输出 exact span/identity、成本、引用证明、fallback reason。任何新方案重新经过 Delivery Guard，不复用已不适用的旧证书。

现有 rank-discounted utility 只是实验 proxy，历史回放 83.3333% 不是新的端到端检索成绩；逻辑区间分析存在潜在退化。先做 evaluator-only whole-window budget oracle，再执行冻结的 anchored + acceptance-overlay 三臂 BM25/native/portfolio。决策阶段不得读取 gold；不扫描阈值或利用失败 case ID 路由，不将未来标签提供给选择器。

## 6. Evidence Sufficiency 与停止算法

Reader 只提出支持引用、答案候选与 typed gaps；支持 key 必须属于当前证据集合，gap 必须属于宿主已声明需求及允许路由。跨会话关联保留不同事件、日期、主体及来源，避免同名实体和重复记录造成伪支持。针对 temporal 使用宿主精度策略；针对 enumeration/absence 必须由后端验证闭合覆盖域及有效 CoverageReceipt，零检索不等于不存在。

循环在全部必需需求有支持、时间和覆盖合同满足时提交最终重验；无新证据、无合法新路由、预算/截止时间耗尽或冲突无法解决时返回 partial。final guard 后不再调用模型、写外部日志或扩大正文交付。现有 `entailment_verified=False` 保持真实；未来独立语义校验能力未实现，不宣称“所有答案已被证明”。

## 7. Continuous Knowledge 与长期问题

优先读取已有合法注册问题实例；视图缺失/失效时依据原合同返回不可用或进入独立获授权刷新，不偷偷降级为无证明的普通召回。复用 V7 QuestionService、RefreshDemandQueue、反向依赖、版本和 CAS 发布：

- 不可变答案内容及实际生成输入谱系，与当前新鲜度/覆盖/授权证书分离。
- 来源版本、缺席或覆盖范围的依赖、问题定义与政策版本均进入可追溯依赖；变化立即使相关答案证书失效。
- 有确定性局部变化时执行 delta；已证明内容不变且新鲜度条件满足时 proof-only，不能借此重写旧内容来源或隐瞒旧处理依赖。
- 撤权、擦除、归档或恢复前后都执行当前授权与版本检查；迟到写入不得复活已擦除派生索引。向量模型隔离、内容绑定、发布竞态属于独立工程修复，需真实 PG/恢复验收，本次不改变该路径。

## 8. Learned Memory Policy 与成本

在真实 QA、治理、账本及基线通过后，记录查询义务、预算、候选、选择、补查、停止、最终结果及模型费用的脱敏可重放轨迹。先验证确定性策略，再在独立训练集上比较监督学习或 GRPO 的路由/停止策略；硬预算与权限始终由宿主执行，不允许策略修改守卫。收益包括正确答案、充分证据、合理拒答，惩罚不必要检索、模型调用及 latency；不得用仅引用数量或 rank utility 替代真实 QA。训练/开发/最终留出严格分离。

## 9. 评测与发布门槛

固定 LongMemEval-S cleaned revision `98d7416c24c778c2fee6e6f3006e7a073259d48f`，raw SHA-256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`。50 dev、450 holdout 冻结；holdout 不调参。真实原始数据、独立执行环境及费用授权未恢复前，不做新收费调用或声称实测指标。

先完成真实同机 BM25/native/anchored portfolio：候选及历史控制复现，full-turn macro 至少 82.9242%，session recall 至少 92.6515%，all-turns-full 至少 70.4545%，且 full-turn 超同机 BM25。另行比较原 EvidenceResearchLoop 与 budgeted waves，控制同模型、Reader、原始查询、全局预算、split、守卫和会话集，报告不同题型、调用、实际 token、费用、P50/P95、拒答/错答及失败原因。预算拆分可能改变候选生成，所以不得混入固定池 portfolio 消融。

最终 QA 门槛：LongMemEval ≥97%、LoCoMo ≥97%、BEAM 1M / 10M 各 ≥60%；同协议优于 BM25，并对比 Hindsight、Mem0、Graphiti 和当期最强可比系统的质量、成本、P95 与鲁棒性。外部自报成绩不构成同协议证据。完整权限/时间/证据/撤权擦除/恢复回归及必要 CI 通过后才讨论默认策略。功能闭环、效果闭环、Pareto 优势分别验收。

## 10. 迁移与非目标

先保持默认 False，不修改旧 API 语义、数据库 schema、发布工作流、包版本或原设计正文。单机制、可回退、独立消融。此阶段不实现新的全局向量存储、不训练模型、不宣称 SOTA；不将历史 CI 或替身测试视为 V8 生产验收。
