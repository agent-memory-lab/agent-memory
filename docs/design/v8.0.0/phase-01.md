# 阶段 01 · 可信状态验证记录

2026-12-13　|　[架构第 12 章及完整方案](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [计划](plan.md) · [任务](task.md) · [文件校验清单](manifest.json) · [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks)

## 01A　Reader 输入终验与冲突判定

基线为 [0fb07806](https://github.com/agent-memory-lab/agent-memory/commit/0fb07806a00b2fa7ea122eff6e95d4dea24715c0)。将[新增的普通事实测试](../../../tests/test_v8_delivery_inputs.py)置于该基线运行，六例中三例失败。用相同数据与断言运行修改后的检索循环，六例全部通过。

| 测试条件 | 原行为 | 修复后 |
| --- | --- | --- |
| 单轮读取后删除未引用的标签，回答仍含标签文本 | answered | partial，processing_evidence_changed_before_delivery |
| 首轮读到标签，第二轮补足办公地点后删除标签 | answered | partial，processing_evidence_changed_before_delivery |
| 同一需求同时有支持和缺口 | answered | partial，contradictory_reader_assessment |
| 直接引用的负责人记录被删除 | partial | 保留 evidence_changed_before_delivery |
| 来源未变，或不同需求分别有支持与缺口 | 两个正例均能交付 | 仍能交付，后者允许补查 |

[检索循环](../../../src/agent_memory/retrieval/evidence_research.py)的实际输入按来源、正文、修订和时间绑定。每一轮核对上一轮依赖，终验先保留既有引用和覆盖错误，再核对全部输入。失效时返回空证据和空正文，不产生交付事件。此项对进入该循环的普通 Reader 和图模式都生效，无需额外模型调用。注册问题走单独的视图路径。

### 可选能力与约束

- `reader_model_calls=0` 由可信宿主显式声明，后端必须提供读取前检查。仍保留调用、输入、超时、检索和终验预算。默认 Reader 预留一次模型调用。见[预算测试](../../../tests/test_v8_deterministic_reader.py)。
- [EvidenceRequirementGraph](../../../src/agent_memory/retrieval/requirement_graph.py)绑定问题合同，只处理有界时态依赖。禁止环、未知依赖和同时配置外部 planner。缺少叶子证据时不能通过搜索派生节点凑齐前提。
- [EvidenceProofGraph](../../../src/agent_memory/retrieval/evidence_proof.py)需要零模型 Reader、显式需求图和宿主上下文摘要。保留支持证据、实际输入、输入顺序和本次终验关联。只检查结构。不得将其当作跨请求可复用的授权、新鲜度证书或语义证明。
- 01A 遗留审核身份在计算后撤回、互换父节点引用、错误算子输出、跨库一致性与范围新增等场景。下文 01B 先覆盖显式校验的日期算子。在这些约束完成前，禁止用本次证明直接授权外部动作。

### 01A 已运行的检查

在 Python 3.13 的源码工作区执行 87 个 unittest 测试，全部通过。另在临时 SQLite 库上按参数直接调用现有测试函数，保留原始断言。13 个实例全部通过，分别为预算 2、日期 2、身份 6、证明 3。本地调用没有经过 pytest 收集。完整仓库测试以本次提交的 GitHub Actions 为准。

独立 [SQLite 实验](Memory_Delivery_Lab.py)通过 16 项检查与 100 轮双连接竞争，每轮只登记一次。该实验未接入原生交付事务。没有执行收费模型、留出集调参、真实 QA 或成本评测。

## 01B　Orion 回放与独立日期校验

以 [01A 实现](https://github.com/agent-memory-lab/agent-memory/commit/3b34cf42a6f2d22866bec3c2662df45dc39f4153) 为基线。两个实验独立运行，分别验证状态读取和算子校验。尚未打通从历史事实自动产生日期见证、审核身份、提交外部动作的整条路径。

### 已登记的单值事实

[Orion 回放](../../../tests/test_v8_orion.py)使用实际的 `AgentMemory.local`、`remember`、`recall_fact` 与 `forget`。只控制写入时钟。按项目约定将切换日期写入有效时间，将更正通过 `corrects_id` 关联原始登记。测试核对结论、声明 ID 和来源事件 ID。

| 业务日 | 10 月 1 日所知 | 12 月 1 日所知 |
| --- | --- | --- |
| 8 月 20 日 | A，7 月登记 | B，11 月更正 |
| 9 月 3 日 | B，9 月登记 | B，11 月更正 |
| 8 月 20 日，擦除更正来源之后 | A，7 月登记 | 未知，无正文与引用 |

另外检查 8 月 15 日和 11 月 1 日的区间边界、同一修订重放、另一会话的访问隔离。原始事件检索仍拒绝不支持的历史查询。通用历史对象可能包含事后关闭的系统区间，不能直接作为模型输入。这里验证的是受限的结构化 `FactAnswer`。

### 两个日期操作数

对已编译的日期计划，宿主可以在 [EvidenceResearchLoop](../../../src/agent_memory/retrieval/evidence_research.py) 配置 `day_join_verifier=DayJoinResolver(plan, host_witnesses)`，保留原 `temporal_resolver` 作为待核对的提案来源。`host_witnesses` 必须独立于提案，使用已授权的原文标注日期与事件，不能调用模型、获取新来源或修改状态。

[复算器](../../../src/agent_memory/retrieval/temporal_join.py)核对问题指纹、操作数、日期位置与来源版本，逐一比较父节点引用后，再核对数值和全部依据。校验占用一次运行时调用，预留模型调用为零，保留最终来源检查。任一失败不发出答案或证明。未配置复算器的通用图路径仍只提供结构校验。

[原生测试](../../../tests/test_v8_verified_days.py)分别输入 9 月 1 日、8 月 15 日两组切换依据，对 9 月 3 日得到 2 天和 19 天。交换前提、伪造 999 天、缺失一端的独立依据均拒绝。另测问题指纹错配和调用预算不足。

**本轮结果**　Python 3.13 运行下列 8 个模块共 97 个 unittest 测试全部通过，其中 Orion 6 例、日期校验 4 例。重新直接执行 13 个原生 SQLite 参数实例，全部通过。未新增 PostgreSQL 原子发布或跨库身份撤回的验证。

### 复现命令

在仓库根目录使用 Python 3.13 并安装项目的 dev 依赖后运行。第一组复现单元测试，第二组通过标准 pytest 运行四个集成文件，第三组单独运行架构实验。

```bash
git rev-parse HEAD
PYTHONPATH=src:tests python3.13 -W error::ResourceWarning -m unittest -q \
  test_v8_orion test_v8_verified_days test_v8_delivery_inputs test_v8_temporal_join test_v8_identity_join \
  test_v8_deterministic_reader test_v8_evidence_proof test_v8_requirement_graph
python3.13 -m pytest -q tests/test_v8_*_integration.py
python3.13 docs/design/v8.0.0/Memory_Delivery_Lab.py --race
```

## 01B · V8-15 历史输入与身份终验

基线为 [073cef70](https://github.com/agent-memory-lab/agent-memory/commit/073cef70245f1d8a68a5bf158487c80e196bb572)。完整机制、适配器约束和后续需求见[需求与设计](requirements.md)。本节的运行统计独立于前文。

| 复现路径 | 修复前或对照 | 本轮验证 |
| --- | --- | --- |
| 10 月视角复查 Orion，11 月才发生更正 | A 的答案保持正确，但重排、预算计量和返回对象暴露 11 月的系统区间终点 | 未来终点在上述位置均为空，审计读仍有记录，已知业务结束日保留 |
| 当前视图收到带历史条件的问题 | 自定义视图被调用并交付当前答案 | 未声明历史能力时零次调用，返回 historical_view_unsupported |
| 候选日志内撤回身份依据 | 日期已经算完，交付时仍可返回旧答案 | 联合终验发现变更，返回 identity_changed_before_delivery，不发出正文、证据或证明 |
| 身份来源改变但实体编号不变，或本体索引滞后 | 刻意保持两份日期原文不变 | 原来源被另一来源替换、非日期身份事件被擦除，均阻断交付 |
| 竞争写入、共享文件与审核不匹配 | 两种 Reader 预留各执行一轮 | 先有写者时停止。终验期间两个身份文件均拒绝其他写者，结束后可写。共享单文件正例通过。更换审核记录时拒绝。 |

**Python 3.13 工作区验证**　10 个 unittest 模块共 108 个测试通过。四个 SQLite 集成文件按参数直接执行 39 个实例，其中受审核身份连接 32 个，其余 7 个。原有检索循环另直接执行 20 个实例，均通过。直接执行保留断言，未在本地使用 pytest 收集。完整仓库与真实 PostgreSQL 工作流以 [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks) 的提交号为准。

在完整仓库和项目开发环境中复现本批次可执行以下命令。

```bash
git rev-parse HEAD
python3.13 -m pytest -q tests/test_v8_*.py tests/test_evidence_research.py
```

[时间投影测试](../../../tests/test_v8_historical_projection.py) · [历史路由和合同测试](../../../tests/test_v8_history_routing.py) · [SQLite 身份终验](../../../tests/test_v8_identity_join_integration.py) · [终验实现](../../../src/agent_memory/retrieval/sqlite_identity_guard.py)

范围限制包括外部审批活性、相同来源撤回再原样重建、PostgreSQL 对等实现、摘要缓存隔离与恢复。未运行真实问答、独立留出或费用实验。V8-15 保留部分实现状态。

## 01C · V8-16 身份范围版本与 V8-15 输入复核

以 [ee4af7ef](https://github.com/agent-memory-lab/agent-memory/commit/ee4af7ef8efd22754220018c1c14bbc0f8e23691) 为对照，在受审核日期连接中重现以下问题。正文日期和已选实体编号保持不变。上节关于同值恢复的限制已在 SQLite 身份索引内解决。

| 场景 | 基线表现 | 本批验证 |
| --- | --- | --- |
| 终验时第三方连接申请记忆库写入 | 分库时可以获得写锁 | 三个文件分别拒绝竞争写者。已有写者时旧答案不交付。共享文件正常。 |
| 本体版本号一致但类别定义不同 | 仍能给出日期差 | 在 Reader 收到输入前停止。 |
| 身份映射撤回后原样重建 | 依据摘要与旧值相同，旧审核仍可用 | 版本前移，旧结果失效。不同作用域写入保持正常交付。 |
| 审核后、首次读取前或候选日志写入时改写身份来源正文及内容哈希 | 保持相同事件编号时仍能交付 | 分别在 Reader 输入前、交付前识别修订。未绑定来源版本的审核也不向 Reader 提供输入。 |

[版本单测](../../../tests/test_v8_identity_epoch.py)覆盖旧库初始化、重复初始化、空范围、同值更新、跨分区迁移、版本隔离和事务回滚。[集成用例](../../../tests/test_v8_identity_join_integration.py)对 23 个场景分别预留 0 和 1 次 Reader 模型调用。这里检查预算路径，不调用外部模型。

**Python 3.13 工作区验证**　11 个 unittest 模块共 112 个测试通过。四个 SQLite 集成文件按参数直接执行 53 个实例，含身份连接 46 个。另直接执行原有检索回归 20 个实例，均通过。以上是本批完整重跑，不能和上节相加。完整仓库复现命令同上。CI 结果按 [PR #49 的当前提交](https://github.com/agent-memory-lab/agent-memory/pull/49/checks) 单列。

**操作边界**　旧 SQLite 本体索引需先执行常规初始化，再取得新的审核快照。复核只在短事务中核对输入与交付候选。外部发送、通用空集证明、撤权后恢复与 PostgreSQL 对等能力仍待验证。未测真实问答效果、写入开销或锁冲突率。

## 01C · V8-16 登记清单与空结果

以 [469b5cda](https://github.com/agent-memory-lab/agent-memory/commit/469b5cdaba3aedd040dee92a875e43353fbb1667) 为基线。复用相同的原生清单查询与断言，基线省去新增的启用调用。七项对照中有三项在交付前没有识别中途发生的变更。新路径显式启用后，七项均符合预期。

| 在交付候选写入时改变数据 | 基线 | 启用范围版本 |
| --- | --- | --- |
| 初始为空，写入首条项目并保留 | 拒绝旧结果 | 拒绝旧结果 |
| 在当前会话写入后擦除 | 接受旧空凭据 | 拒绝旧结果，新查询可交付空清单 |
| 在共享父范围写入后擦除 | 接受旧空凭据 | 拒绝旧结果 |
| 已有项目正文改变再恢复 | 接受旧凭据 | 拒绝旧结果，新查询可交付当前清单 |
| 无变化、只写其他会话、只写其他类型 | 均正常交付 | 均正常交付 |

另六项测试覆盖初始化失败后拒绝降级、登记缺失、触发器丢失及重建、回滚、重启、归档、跨类型迁移、稀疏共享分区、错误作用域和默认后端未安装跟踪。完整 [13 项测试](../../../tests/test_v8_census_epochs.py)使用原生 SQLite 临时数据库，无外部模型。

**Python 3.13 工作区验证**　12 个 unittest 模块共 125 个测试通过。四个参数化 SQLite 集成文件另直接执行 53 个实例，原检索测试直接执行 20 个实例，均通过。计数不与前几批相加。完整仓库命令同上，按 [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks) 区分不同提交。

**边界**　[接入方式](requirements.md)要求作用域绑定、宿主显式登记及原生写入者维护正确的分区键。登记项会跨进程保留，只有新后端再次显式启用后才检查版本。仍需评估长期登记容量、可回收策略、写入延迟和恢复水位。该机制不涵盖任意谓词、历史时窗、跨库同步或持久交付登记。

## 01C · V8-16 来源修订与业务时间窗

基线 [e0801c9e](https://github.com/agent-memory-lab/agent-memory/commit/e0801c9e688b9248645de2907dd161c207159ce3)。普通事件入口用调用方提供的幂等键去重。同键重投不同正文可返回旧编号，更换键则形成新事件。普通入口合同保持不变。[显式修订入口](requirements.md)单独从作用域、事件类型、来源和修订生成稳定键，同时核对内容、主体和发生时刻。

| 实验 | 验证结果 |
| --- | --- |
| 两个原生 SQLite 实例同时写入相同修订 | 相同输入仅一次新增。正文冲突只有一个成功。重启后仍能识别重试。 |
| 在原生工作单元提交前注入失败 | 原文和当前映射共同回滚。下一次仍能合法提交该修订。 |
| 8 月 → 9 月 → 8 月，重放旧版 | 两个窗口始终只计现行事件。时间等价的不同偏移可以重放。 |
| 初轮检索或拼错清单域 | 旧循环即使只允许清单也先走普通检索。现受限路径不执行普通检索，域缺失、混合需求和替代路由不调用 Reader。 |
| 清单为空时写入、更正跨窗、映射移除再恢复 | 交付时旧凭据失效。完整重读按新版本计算。 |
| 微秒边界、超出扫描预算、混入无登记来源、擦除现行版本 | 起点计入，终点排除。无法确认覆盖时拒绝完整结果。擦除后旧版不复活。 |

两个新增 unittest 模块共 22 个用例。[修订测试](../../../tests/test_v8_census_revision_inputs.py)覆盖写入与竞争，[窗口测试](../../../tests/test_v8_census_windows.py)覆盖真实读取和交付。完整命令同上。范围不含历史截止重建、跨库修订、默认检索对旧原文的筛除或外部授权。

## 01C · V8-17 原生 SQLite 交付登记

从 [V8-16 修订与窗口](https://github.com/agent-memory-lab/agent-memory/commit/5d3c97560f23d88e6ac34710870721ab05b5a292) 继续。第 13 章的独立实验保留作教学对照。本批 [17 项测试](../../../tests/test_v8_census_delivery.py) 使用实际 `AgentMemory.local` 事件、SQLite 工作单元和清单校验器。登记只涵盖明确启用的单一清单计数或空结果。授权由可信宿主管理。

| 场景 | 观察结果 |
| --- | --- |
| 两个后端同时准备并登记 100 个请求 | 每次得到同一张票。200 次提交共 100 次首次登记和 100 次已登记。库中恰有 100 个不同请求，完整性及外键检查通过。 |
| 子进程更新登记行后、提交事务前退出 | 原事务回滚。同一张票重试首次登记成功，再试只返回已登记。 |
| 子进程提交事务后、返回确认前退出 | 按同票重试只返回已登记。单独关闭连接并重新打开也可重试。 |
| 替换查询、请求号、主体、用途、库标识或结果摘要 | 拒绝替换，原票仍可按其权限使用。相同请求不能另行准备其他查询。 |
| 撤权再恢复、改变清单策略、跨窗更正、相同计数往返 | 旧票不能登记。重新核权后用新请求重新准备。 |
| 期限边界与数据最小化 | 重试不续期，到期即拒绝。测试检查授权和登记表不含样例身份、原文及答案明文。 |

**工作区重跑**　Python 3.13 的 15 个 unittest 模块共 164 项通过，其中本轮新增 39 项。四个 SQLite 参数化集成文件按参数直接调用 53 个实例，既有检索回归另直接执行 20 个实例，均保留原断言。以上是本批完整计数。GitHub 完整 CI 按[提交对应的检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks)核对。

```bash
python3.13 -m pytest -q tests/test_v8_census_revision_inputs.py tests/test_v8_census_windows.py tests/test_v8_census_delivery.py
python3.13 -m pytest -q tests/test_v8_*.py tests/test_evidence_research.py
```

**未验证**　当前工作流没有进行外部发送或付费模型问答。原生进程中断试验不覆盖整库回滚、分布式授权、日志回收、跨服务消息去重及 PostgreSQL 新能力。登记行保留摘要和时间，仍需确定容量、保留和清理机制。CI 通过不能代替上述验收。
