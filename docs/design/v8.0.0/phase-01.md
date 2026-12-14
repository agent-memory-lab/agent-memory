# 阶段 01 · 可信状态验证记录

2026-12-14　|　[架构第 12 章及完整方案](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [计划](plan.md) · [任务](task.md) · [文件校验清单](manifest.json) · [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks)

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

## 01D · V8-19 SQLite 恢复屏障与派发、发布检查

基线为 [9c753c40](https://github.com/agent-memory-lab/agent-memory/commit/9c753c4063d69cac8ecf3563983920110e94e29c)。本批在完整仓库和 Python 3.13.5 开发环境中通过 pytest 收集运行，使用实际 SQLite 存储和原生工作单元。模型阶段使用受控本地回调或既有 RuleBased 适配器；没有执行外部模型。

### 基线问题与修复

用 `sqlite3.Connection.backup` 制作带有旧清单授权、交付票和既有恢复回执的备份。外部删除日志保持空集，head 为 0。随后在当前库撤权，旧票得到 `stale_decision`；打开该备份并使用相同外部 pin 和旧 `RestoreReadiness`，旧票又得到 `accepted`。这说明已有删除日志就绪检查不能单独识别整库恢复带回的权限与票据。

[新恢复接口](../../../src/agent_memory/operations/sqlite_restore_readiness.py)在原生库内保存恢复代次与 pending 状态，复用既有删除日志，不引入第二套存储。begin 同事务轮换清单 store 身份并停用旧清单授权，保留请求去重历史。complete 同事务核验全部日志、回执和分区覆盖后写 ready。宿主必须使用新的外部恢复 ID，重放最新日志后显式重授当前权限，旧票仍不可用。

| 原生验收场景 | 本批行为 |
| --- | --- |
| 空日志、已有回执、恢复旧备份 | pending 期间拒绝使用；ready 后缺 gate 或旧票仍拒绝。当前授权与新请求正常。 |
| 同 ID 重试、普通重启、新代次替代旧代次 | 相同 ID 不重复轮换/撤权；缺失或错误 ID 不可服务；已被替代的旧 ID 不可重新激活。 |
| 另一事件分区、显式空范围或共享父范围遗漏 pin | complete 拒绝，不能用部分 manifest 开放整个服务实例。 |
| 日志截断、pin 前移、当前来源修订被擦除 | 无部分重放；使用新日志后才可服务；旧修订不复活。 |
| begin / complete 提交前后退出进程 | 4 项 spawn + os._exit 试验验证事务回滚或持久提交，重开数据库后按原 ID 重试。 |
| 普通读取遗漏 gate，或读取中开始恢复 | 已接入的 kernel 路径拒绝，旧结果不返回。 |
| 同步抽取、typed admission、幂等重试、审核和撤回 | 入口及实际写事务检查。恢复期间不写入事件/原子事实；恢复后正确配置的正常操作成功。 |
| 生成完成后开始恢复，或 checkpoint 后开始恢复 | 不再派发审核；已有旧材料不能继续原子/分批发布。 |
| 刷新快照后开始恢复，或工具核验中开始恢复 | 内容、head 和 coverage 在真实事务中回滚；过期核验不调用 publisher。换成新 gate 不能放行旧任务。 |

### 测试与可复核证据

恢复部分新增四个核心测试模块，共 57 项。

| 模块 | 项数 | 主要范围 |
| --- | ---: | --- |
| [test_v8_census_restore.py](../../../tests/test_v8_census_restore.py) | 27 | 真实备份、生命周期、pin、全分区与进程退出 |
| [test_v8_restore_kernel_guard.py](../../../tests/test_v8_restore_kernel_guard.py) | 9 | 普通读取、重开实例与返回边界 |
| [test_v8_restore_dispatch.py](../../../tests/test_v8_restore_dispatch.py) | 9 | 同步派发、typed 写入与实际提交竞态 |
| [test_v8_restore_worker_guard.py](../../../tests/test_v8_restore_worker_guard.py) | 12 | 后台抽取、刷新、分批发布与工具核验 |

复跑初版补丁后，原有 828 项通过。复核又找到两类缺陷，新增的五个用例在修复前全部失败。

1. 备份只含第 1 版，第 2 版在备份之后写入并擦除。日志只有删除目标 ID，不能推断它替代了哪个来源。完整重放后，旧逻辑仍可把第 1 版当作当前记录。现在首次开放和已开放后的增量日志都核对同一分区内的归档行或删除凭据。无法对应时抛出 `purge_restore_identity_missing`。另测正常归档、整分区擦除和不同分区的同名删除凭据。
2. 外部清单在授权、准备或登记写入后、事务提交前变更。原逻辑向调用方报错，却提交了本地写入。现在事务退出前再次确认进入时的清单，失败即回滚。恢复完成标志也在写入后、提交前复核。提交后的清单变化仍由服务边界拦截。

修复后，53 个模块联合运行 **835 passed / 0 failed / 0 skipped / 377 deselected**。排除项由 `-k 'not postgres'` 选择器明确排除。完整命令、版本、源文件校验和测试计数见 [phase-01d-validation.json](phase-01d-validation.json)。不同轮次的重叠测试不相加。

MCP 包独立运行 **50 passed**，含 [6 个新增场景](../../../packages/mcp-server/tests/test_restore_cli.py)。覆盖真实备份和 stdio 子进程、运行中撤下清单、HTTP 启动配置、重复分区、错误恢复代次和旧版兼容。

一次中间联合运行得到 525 passed / 1 failed。唯一失败用例把 SQLite 读取、恢复检查和 Reader 一共限制为 50 ms，可能在 Reader 启动前就正确返回 deadline_exceeded。该用例现为 Reader 等待事件并在 finally 记录取消，给予 1000 ms 总预算；继续断言只派发一次、无重试、无答案返回，并新增实际取消断言。这里验证取消语义，未将 1000 ms 定为产品延迟指标，也未改变生产超时配置。

```bash
python3.13 -m pytest -q tests/test_v8_census_restore.py tests/test_v8_restore_kernel_guard.py tests/test_v8_restore_dispatch.py tests/test_v8_restore_worker_guard.py
```

完整联合命令见验证 JSON；不选择 PostgreSQL 参数，因为本工作区没有可用的真实 PG 服务。远端 [CI #235](https://github.com/agent-memory-lab/agent-memory/actions/runs/49088504942) 的 24 个作业已通过，含 postgres-live；该结果仅对应本批基线。

### 保留边界

- 这是 V8-19 的 SQLite 部分实现。宿主须先将备份保持离线；恢复 ID 在内容备份之外保存。不能检测未声明的文件替换、旧程序回退、外部 pin 权威回滚或宿主违规复用 ID。
- 正常读取边界使用只读检查，实际写入复核复用已有事务。新增检查的 P50/P95、吞吐和锁竞争尚未测量。历史去重摘要的容量与回收协议仍待设计。
- 恢复管理由可信 Python 宿主执行。MCP 已支持外部检查点与恢复 ID 共同配置。直接调用派生服务时，按[接入说明](requirements.md)显式使用同 repository 的 gate.access 上下文。
- PostgreSQL 恢复、跨服务角色交接、外部授权同步与收发去重待验收。没有变更软件版本、默认检索策略或阶段验收状态，也没有新增真实问答、成本或 SOTA 成绩。

## 01E · 单一角色交接与派生向量校验

本批接续 [01D 恢复提交](https://github.com/agent-memory-lab/agent-memory/commit/3785f0c829ffde4b7f3963933761b8ef390b1129)。可复核命令、源文件清单摘要与测试计数见 [phase-01e-validation.json](phase-01e-validation.json)。01D 的 835 项包含在下表首行中，两轮不累加。

| 运行范围 | 云工作区结果 | 适用范围 |
| --- | --- | --- |
| 54 个核心模块 | 851 通过，377 项由选择器排除 | 包括 [16 个交接测试](../../../tests/test_v8_census_handoff.py)，使用文件型 SQLite、独立连接和真实子进程 |
| PostgreSQL 包、受控来源嵌入与运行时隔离 | 179 通过，117 跳过 | 缺少真实 PG 测试连接。仅记录实际执行的单元测试和 SQLite 路径。真实后端按 [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks) 核验 |

### 交接时序

- 两个宿主同时准备和确认，只有一个首次接收。若进程在接收提交后、返回确认前退出，重启后再次确认只能得到 `already_accepted`。外部清单在接收事务内不可用时回滚接收时间。
- 换接收人、角色、用途、请求、策略、数据库或分区都不能转用旧交接。来源跨窗更正、擦除、范围新增、发送方或接收方撤权重授后，旧摘要不可再次交付。
- 恢复后双方分别重新授权，新请求才能交接。只存请求和绑定摘要及接收时间。测试没有向外部系统发送数据，也没有证明独立接收库的投递语义。

### 向量检索与发布

- 同维度的异模型近邻会占用结果名额。模型约束现进入排序前的 SQL 条件。高层检索剔除缺少版本绑定的旧行，并复核主存的精确内容。直接修改主存后，旧向量无法命中新文本，重新索引后恢复命中。
- 嵌入调用前后检查主存。索引冲突条件拒绝低版本、同版本不同摘要及无绑定写入覆盖已绑定行。可选向量表升级、重复初始化、同一块并发更新和精确范围清理见[真实 PG 用例](../../../packages/postgres/tests/test_vector.py)。
- 独立运行时在模型等待期间撤权再重授，旧结果必须以 `model_input_changed` 拒绝，头部和正文均过期。下一次调用重新计算，随后才能复用缓存，见[双后端参数化回归](../../../tests/test_source_embedding_runtime_isolation.py)。
- 现有设计每个块只保留一个向量。主库与向量索引分开提交，末次检查后发生删除可能留下不可读的孤立向量。尚未测量批量回填、跨库清理延迟或召回率影响。

## 01E 回归修复 · 历史能力与并发版本

[首次完整 CI](https://github.com/agent-memory-lab/agent-memory/actions/runs/49122845165) 在 `634abfc9` 暴露两项未被定向测试覆盖的问题。

1. 缺少双时态实现的提供方已经拒绝历史请求，但恢复检查会在拒绝之前打开并创建 SQLite 文件。现在在进入数据库之前先判定历史能力。状态、普通问题和合同问题均验证拒绝后没有数据库文件。受支持的查询仍须经过恢复检查。注册事实保留独立的时间查询路径。
2. 同一键的六次写入中，业务生效最晚的值为 6，提交版本按实际写入排序。原测试只约束两组先后，组内却假定值 6 固定第三个提交。强制它第一个提交时，在本批和旧基线均可复现。现在分别验证自由竞争、最晚事实第一个提交、最晚事实第三个提交。每次检查六行、连续版本、唯一活动行、完整前后关系，以及返回事实与持久行的 ID 和版本一致。保留原来第三个提交的精确版本断言，不改变生产写入顺序。

云工作区使用 Python 3.13.5 运行下列回归，97 项通过，33 项因缺少 PostgreSQL 测试环境跳过。另对三种调度各重复 20 次，60 次都满足六行及当前值约束。远端完整验收按修复提交的 [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks) 核对。

```bash
python3.13 -m pytest -q tests/test_provider_configuration_contract.py tests/test_regressions.py \
  tests/test_v8_history_routing.py tests/test_v8_historical_projection.py \
  tests/test_v8_restore_kernel_guard.py tests/test_registered_fact_lookup.py \
  tests/test_memory_retrieval_regression.py tests/test_v8_census_handoff.py \
  tests/test_bitemporal_claims.py
```

另做同库交接压力检查。16 个独立实例、8 个不同请求，每个请求并发确认 16 次。累计首次接收 8 次，重复 120 次。撤权重授后，旧请求的 128 次确认和 128 次读取都被拒绝。SQLite 完整性检查返回 `ok`。这次临时演练单独记录，不计入仓库测试数量。


## 01F · PostgreSQL 持久恢复与事务终验

本批以 [c98bfb2b](https://github.com/agent-memory-lab/agent-memory/commit/c98bfb2b05fd420ae90c9e077cca9d6294a56932) 为基线。实现 [PostgresRestoreReadiness](../../../packages/postgres/src/agent_memory_postgres/restore_readiness.py)、[持久恢复状态](../../../packages/postgres/src/agent_memory_postgres/restore_state.py)和 [026 增量迁移](../../../packages/postgres/migrations/026_restore_barrier.sql)。复用原生删除日志与恢复回执，不新增一套删除协议。软件版本、检索默认策略和阶段验收状态保持原值。

### 行为与复核发现

| 场景 | 本批行为与证据 |
| --- | --- |
| 恢复开始、进程重启、同 ID 重试 | 持久 `pending → ready`；同 ID 幂等，已被替代 ID 无法复活。子进程提交 begin 后 `os._exit(23)`，新进程仍必须回放并完成恢复。 |
| 忘记配置 gate、旧版 gate、错误 ID | 已打开的原生读取、同步写入和 typed admission 均拒绝；相同 ID 的新实例可在 ready 后正常读取和写入。 |
| 旧备份与缺失修订 | 实际 `pg_dump` 备份经过删除重放后才能使用。日志游标正确但缺少原生删除身份仍拒绝，不能把未知 ID 人工补成已证明修订。 |
| 空登记分区 | 覆盖 33 张核心分区表，包括只有长期问题定义、document/interpretation 头而没有 events 的分区。漏 pin 时不能完成恢复。 |
| 多命名空间和调度时钟 | 全部 namespace 先按固定顺序加锁，再读取单例时钟；保留普通调度事务的单 namespace 限制。双 pool、逆序 manifest 的并发 verify 均完成。 |
| 隔离级别与锁等待 | 原生 UoW 在首次锁 SQL 前设置 READ COMMITTED；真实默认 REPEATABLE READ 连接等待新恢复提交后，仍读到新代次并拒绝旧请求。 |
| 读取或生成中切换恢复代次 | 旧结果不能借宿主后来换上的新 gate 发布；正常的新请求仍可成功。 |
| 重放验证完成后被新恢复替代 | 代次与外部 pin 在真正 replay UoW 的进入和可回滚退出处检查；旧 replay 不删来源、不推进日志、不写回执。重复回执也执行退出检查。 |
| 删除入口检查后开始恢复 | Kernel 的 forget/forget_block 进入原生 `guarded_forget`，在实际删除事务内再次核对捕获的代次。SQLite 同步补齐此边界。 |
| 恢复 marker 丢失 | 普通 initialize 不重新插入 unmanaged；保持拒绝，交由宿主处理损坏。 |

两库共用恢复状态机，适配器只实现锁、存储和事务调用。入口首尾核对代次，写事务在提交前再次核对外部清单。恢复声明和完成使用独占锁，普通事务使用共享锁。新增 SQLite 反例覆盖元数据分区、丢失标记、旧门禁直调与写入中换 pin。

### 已执行验证

Python 3.13.5、PostgreSQL 16.2 和 pgvector 0.6.2 临时实例上，恢复专项共 **122 通过，0 失败，0 跳过**。其中 [PG 恢复](../../../tests/test_v8_postgres_restore.py) 25 项，包含真实逻辑备份还原、独立连接池、锁等待与子进程退出。完整命令和源码摘要见 [phase-01f-validation.json](phase-01f-validation.json)。GitHub Actions 的 PostgreSQL 17 结果按[实际提交](https://github.com/agent-memory-lab/agent-memory/pull/49/checks)单独核对。

### 本批边界与下一步

- 已实现原生恢复子集。PG 受限登记与授权轮换接续至 01G。独立接收端待实施。
- 恢复 ID 与最新 pin 必须独立于内容备份保管。宿主须在开放服务前声明物理恢复，不能靠库内元数据检测未声明的备份替换。当前实际备份用例使用 pg_dump 逻辑导出与恢复，未验证 pg_basebackup、WAL 或文件级物理备份。
- 原始 repository/UoW 是可信维护接口；独立 `PostgresConsolidationQueue`、pgvector 和 ontology 适配器有独立生命周期。恢复期间由宿主停止这些入口，本批不声称已覆盖其所有直接操作。
- 026 为增量迁移；启用恢复门禁后，不允许以删表、清 marker 或直接切回旧二进制作为回退。须先停止宿主，再使用理解该门禁的版本恢复服务。
- 完整恢复期间的吞吐、锁等待和 P95 尚未实测。没有运行收费模型、使用留出集选策略或产生新的 QA/SOTA 成绩。

## 01G · 现行修订清单与受限登记

[共享规则](../../../src/agent_memory/retrieval/census.py)决定来源身份、连续修订、授权键、票据、时限与重复登记状态。[PostgreSQL](../../../packages/postgres/src/agent_memory_postgres/census.py) 保留原生锁、来源核对与持久化。[027 迁移](../../../packages/postgres/migrations/027_census.sql)增加范围、修订、授权、库标识和请求记录。数据库只对登记过的分区与事件类型推进版本。触发器本身在每次相关写入运行。

| 复核发现 | 修复与验证 |
| --- | --- |
| 同一时刻在不同时区的连接中会得到不同摘要 | 来源时刻先归一化为 UTC。跨连接池切换至 Asia/Shanghai 后原票仍有效。 |
| 空父分区可在登记中途换 pin | 注册加入原生写事务，成功退出后才启用。SQLite 在新范围写入后换 pin，验证回滚。 |
| 尚无授权表时尝试准备，可能暴露数据库异常 | 返回权限拒绝。缺票、错库、伪造摘要或到期时不读取清单正文。 |
| 窗外原文、受保护父来源或预算超限可能让清单不完整 | 未登记原文先于时间过滤检查。用原生保护记录阻断旧票和新准备。分开限制扫描量、结果行数、字节与 token。 |
| 事件变更触发器缺失或只覆盖部分列 | 拒绝签发，修复时轮换范围标识。事件表、修订表即使为空，TRUNCATE 也使旧票失效。 |
| 提交中断或确认丢失 | 双连接只有一次首次受理。真实事务上分别注入提交前异常和提交后确认丢失，用独立连接重试。锁等待跨过原期限后拒绝登记。 |
| 还原旧副本可能恢复旧权限 | 真实 pg_dump 还原后，恢复代次轮换库标识，撤掉本地授权，保留请求去重。重启沿用恢复代次，新代次再次撤权。 |

[专项回归](../../../tests/test_v8_postgres_census.py)和全部 V8 用例均计入[联合验证](phase-01g-validation.json)。各轮选择范围重叠，数量不累加。

### 单客户端延迟观察

独立临时 PostgreSQL 16.2 实例，单客户端顺序调用，连接池上限 2，同机回环连接，与联合回归共享计算资源。每档预热 10 次，随后使用 100 个新请求，按耗时排序取第 50 和第 95 个值。复用专项测试的 8 月窗口、父分区、审计授权及短文本。空集请求验证缺席，其余按同一来源连续写入修订，仅 1 条现行记录。所有样本均首次登记成功。

| 活跃修订总量 | 准备 P95，毫秒 | 提交 P95，毫秒 | 两步 P50，毫秒 | 两步 P95，毫秒 |
| --- | --- | --- | --- | --- |
| 0 | 4.411 | 4.417 | 6.961 | 8.654 |
| 1 | 4.790 | 5.586 | 7.831 | 9.686 |
| 128 | 7.638 | 6.602 | 10.050 | 15.575 |
| 1024 | 9.726 | 10.657 | 15.146 | 19.641 |

同一实例依次增加修订与请求记录，两步合计按每个请求直接计时。时长不含写入、模型、恢复重放与角色交接。样本未覆盖大量授权依赖或并发争用，不能外推生产吞吐。下一次性能复核分别控制修订量、保护来源规模和锁等待，再决定是否值得改变查询。

## 01H · 同库单角色交接

两库共享 [CensusRoute、CensusSummary 与交接规则](../../../src/agent_memory/retrieval/census_handoff.py)。SQLite 继续读取原收件表。PostgreSQL 的 [028 迁移](../../../packages/postgres/migrations/028_census_recipient.sql)仅在已有请求行增加两个可空字段。两端共用授权表，恢复时一起撤销授权。宿主保管请求、票据和双方身份，接收人只能取得经过核对的汇总。

[同一组契约用例](../../../tests/test_v8_census_roles.py)覆盖两库的待登记拒绝、接收前不可读、双方授权代次、原期限、跨窗更正、两个已授权接收人争用与并发确认。PG 额外验证真实逻辑备份还原后，单独重授发送权限仍不足以交接，双方重新授权后原票保持失效。

本批共 **487 通过，0 失败，0 跳过**，包含全部 V8 用例和原生恢复、删除与授权回归。实际运行集与耗时见[01H 记录](phase-01h-validation.json)。与 01F 和 01G 有重叠。真实网络传输、独立接收库和外部身份系统尚未验收，阶段 01 保持开放。

## MVP · 注册事实的历史与复核

**2026-12-14** · 基线 [22d6e83b](https://github.com/agent-memory-lab/agent-memory/commit/22d6e83bd3e484ca88e5f7f8495ea5e961f64f07)。[可执行示例](../../../examples/v8_mvp.py)与[两库测试](../../../tests/test_v8_mvp.py)使用原生读写、授权和恢复检查。示例使用真实时钟，双库反例固定业务和认知时间以核对边界。

| 检查 | 复现和修复 |
| --- | --- |
| 来源与历史 | 同一业务日按两个截止日看到 A、B。核对声明和来源 ID。更正失败后旧的空结果仍有效，成功后旧票失效，重试不多算。 |
| 分区 | 只按字段名分组曾使租户的更正进入同名会话计数。分区和字段一起绑定后，两个后端均保持 0，直到目标会话发生更正。 |
| 归档与擦除 | 已归档的历史目标曾能被再次更正。两库在同一更新中检查归档。仅忘记声明时也拒绝重放，避免空回执或已归档 ID。 |
| 访问与恢复 | 拒绝冒用保留事件类型、扩大作用域、超限和策略改变后的重放。撤权阻止读取，恢复未完成时阻止注册写入。 |

改动前 357 项 V8 测试通过。按测试类名和用例名比对，原有 357 项均在改动后的结果中通过。新增 12 项覆盖 MVP，合计 28 个 V8 测试模块、369 项。另有 381 项覆盖架构、普通注册读取、双时态、检索、原子事实、恢复与存储，共 **750 通过，0 失败，0 跳过**。耗时 123.61 秒，环境为 Python 3.13.5、SQLite 和真实临时 PostgreSQL 16.2。172 项快检与上述用例重叠。

[运行命令、分模块计数和摘要](phase-01-mvp-validation.json)只描述本批云端回归。GitHub CI 按[对应提交](https://github.com/agent-memory-lab/agent-memory/pull/49/checks)另查。真实业务准确率、独立接收端、外部授权和生产负载尚未验收。

## V8-22 · 历史更正、遗忘与断开重开

基线为 [33a1add5](https://github.com/agent-memory-lab/agent-memory/commit/33a1add54526388cc0790a3926ddce840e12fc2a)。改动前 369 项 V8 用例通过。新增反例在 SQLite、PostgreSQL 上分别测试归档和擦除，初次运行 4 项全部失败。

**失败路径**　原断言 A 从 1 日生效。B 的切换日从 9 日提前到 5 日，删除更正后，查 7 日应为未知。重启后写入 16 日生效的 C，两库曾错误显示 A。原因是重新计算区间时只取了剩余原始观察，丢失 A 先前的结束边界。

**复核方法**　使用同一套[公开接口测试](../../../tests/test_v8_mvp.py)在新连接重开，查空档、再更正 C、核对旧截止时间的 A 和新来源填补的部分区间。[双时态测试](../../../tests/test_bitemporal_claims.py)另查临时值到期、清理部分来源、区间上限与事务回滚。处理原则和升级约束见[双时态说明](../../BITEMPORAL_MEMORY.md)。

**实际项目回放**　[旧计划](https://github.com/agent-memory-lab/agent-memory/blob/33a1add54526388cc0790a3926ddce840e12fc2a/docs/design/v8.0.0/plan.md#L5)在合并时仍写着草稿。[PR #49](https://github.com/agent-memory-lab/agent-memory/pull/49) 于 2026-12-14 北京时间 11:43:07 合入开发分支。测试把计划状态和合并记录归一为中文文本，模拟先读计划、再收到合并记录。两库对三个时间组合共六次读取均返回预期值与准确的声明和来源 ID。记录和生效时间来自仓库，入库顺序与知识截止时间由测试设定。尚未验证生产会话或通用问答准确率。

**回归结果**　本批共 802 项通过，0 失败，0 跳过，耗时 132.15 秒。按类名与用例名对照，原有 369 项全部保留，V8 合计 375 项。快检 175 项和上述结果重叠。[环境、命令、用例计数与摘要](phase-01-replay-validation.json)按同一份双库测试报告记录。GitHub CI 另按本次 PR 提交核对。

### 延迟抽样

先跑基线，再连续两次运行本批代码，最后再跑基线。每轮使用新测试库，一个会话、一个字段。初始写入两条记录，随后对同一字段交替更正日期。预热 5 次后记录 30 次写入。重开后预热 10 次，再记录 100 次带来源核验的点查。下表为两轮各自的 P95 毫秒值，未合并样本。

| 后端 | 基线读取 | 本批读取 | 基线更正 | 本批更正 |
| --- | --- | --- | --- | --- |
| SQLite | 14.353、11.634 | 13.365、10.795 | 13.203、10.461 | 9.680、11.711 |
| PostgreSQL | 9.950、14.694 | 9.053、14.993 | 26.199、25.491 | 14.373、16.765 |

同机各轮波动较大。抽样覆盖常规更正和读取，未测大量片段收窄、并发争用或存储放大，不能据此认定提速。
