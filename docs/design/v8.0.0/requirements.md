# Agent Memory V8 · 从需求到交付

2026-12-15　|　[完整设计](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [计划](plan.md) · [台账](task.md) · [运行证据](phase-01.md)

## 修订 11 · 可执行边界

[架构和算法](architecture-r11.md) · [实测范围](runtime-r11-validation.md)

- 同一绑定 SDK 的旧方法不得绕过运行时上限或检索配置。无法表达的通道限制必须报错。遗忘继续检查擦除权限。
- 模型执行前按实际参数重验权限。开放模式不得隐式附带固定谓词表。来源处理授权撤销后不可发布已提取的候选。
- 联合选证不得超出条数、字符、token 和分散度限制。只有完整原文可计入提示覆盖，交付时应移除失效引用。提示全部命中仍不能断言完整或不存在。
- 跨撤权间隙、到期、空范围及日志不全时不能直接沿用旧结论。历史分页必须保持原有租户范围和删除闭包。
- 评测结果须标明试验分母、跳过原因与未执行项。标签只参与独立事后评测，策略不能据此直接上线。

## 修订 10 · 新增验收要求

[接口与状态图](architecture-r10.md) · [代码去留](code-actions-r10.md) · [实测范围](runtime-r10-validation.md)

- **模型选择**　同一部署在事实提议、时间消解和冲突识别上的成绩独立。预算或授权不满足时不得自动切换目的端。
- **候选获取**　可仅检索词法，也可独立获取语义候选并按需追加实体和时间。硬范围与历史坐标不可被排序或降级放宽。交付时再核对来源。
- **统一操作**　旧入口与新入口共享事件身份和事务。无模型仍能写入和查询。批量归并不得扩大范围或发布无来源记录。
- **三种抽取**　控制提议范围与准入范围。重复引文、否定、越权、冲突及类型不符不得暗中改写现行事实。
- **效果证据**　固定候选与固定选择器两组消融分别报告。冻结配置后再以独立数据比较真实问答，不能以来源覆盖替代回答质量。

**核心决策**　智能体应能解释自己当时知道什么、今天为什么改口、哪条原文支持建议，以及现在是否仍有权使用这些材料。系统以受授权的来源修订为依据，可更正的状态承担日常查询，证据选择与学习策略分别优化质量和成本。

## 先运行 V8 MVP

在 V8 分支仓库根目录使用 Python 3.13。示例创建临时 SQLite 库，退出时清理。无需模型、密钥或网络服务。

```bash
python -m pip install -e .
python examples/v8_mvp.py
```

[完整示例](../../../examples/v8_mvp.py)的输出是宿主诊断。生产接入时分开宿主与接收人接口，禁止向接收人转发宿主结果、数据库连接、写入口或授权能力。

| 宿主操作 | 契约 |
| --- | --- |
| 注册 | 用 `fact_questions` 把明确问题绑定到 `FactGroup` 的普通文本键。写入会话必须与目标分区一致。模板、类型化事实与自由文本抽取另走已有路径。 |
| 写入与更正 | `remember_fact` 接受文本、带时区的 `valid_from` 和稳定的 `idempotency_key`。用原回执的 `claim_ids[0]` 作为 `corrects_id`。同键重试需保持字段、操作者、值、生效时刻和目标一致。拒绝已归档或已擦除的声明。 |
| 历史与来源 | `recall_fact` 用 `valid_at` 指定业务日，`known_at` 指定知识截止时刻。只使用 `supported` 且来源匹配的回答。示例擦除更正来源后返回 `unknown`，不擅自恢复旧值。 |
| 复核 | `group.correction_event_type(memory.scope)` 绑定分区和字段。清单使用显式左闭右开的记录时间窗，保持 `current_revisions=False`。授权、登记和接收沿用第 6、8 节。 |

复核计数只覆盖本入口写入、当前仍可见的更正来源。普通新增、幂等重试和 `remember(..., claims=...)` 的历史更正均不计入。按声明 ID 删除时来源可能保留。需要撤销来源时用回执的 `event_id`。接入方若希望覆盖该字段全部更正，须统一写入口。调用者身份、授权配置和可信时钟由宿主提供。

当前重点为第一阶段。图中包含规划能力，具体可用范围见下表和任务台账。

### 更正与遗忘的区别

| 操作 | 仍有权使用的材料 | 历史查询结果 |
| --- | --- | --- |
| 将 B 的生效日从 5 日更正为 8 日 | A 与更正关系仍有效 | 5 日至 8 日之前可以显示 A |
| 擦除唯一支持 5 日至 8 日之前取值的来源 | 这一段缺少依据，前后的材料仍可用 | 返回 `unknown`，值和引用均空 |
| 之后写入 16 日生效的 C | 新材料只支持 16 日及之后 | 5 日至 8 日之前仍然未知 |
| 新增独立证据，从 6 日开始生效 | 新材料明确覆盖 6 日 | 6 日可引用新来源，5 日仍未知 |

[回放测试](../../../tests/test_v8_mvp.py)同时核对答案、声明 ID 和来源 ID。已删来源在任何知识截止时刻均不可读取。旧断言在当时确有依据的历史快照中仍可用。升级前已经重建错误的历史，需回到可核验的来源和删除记录进行复核。

## 1　用户需求如何进入架构

| 需求 | 设计选择 | 验收依据 | 进度 |
| --- | --- | --- | --- |
| 更正过去的事实，保留当时的认知 | 同时指定业务生效日和知识截止日。保留原始事件与更正关系 | 同一业务日按两个截止日分别返回 A 和 B，核对各自来源 | V8-05、21，SQLite 和 PostgreSQL 注册文本事实已验证 |
| 历史查询不能靠未来信息得出正确答案 | 检索、重排、计量、摘要、别名与交付使用同一时间边界 | 更正前后对同一截止日的可见输入一致，审计仍能追踪真实修订 | V8-15，已覆盖原生声明和视图入口，摘要与缓存待扩展 |
| 跨会话、同名实体不能误合并 | 宿主审核身份，绑定候选和来源。提交前核对可见性、身份及输入 | 同名候选改变、别名依据撤回和无权限来源均阻断交付 | V8-15、16，SQLite 受审日期连接与身份范围已验证 |
| 多步问题需要能复算的证据 | 需求图记录前提，证据图记录本次引用与实际输入，确定性算子分别核对操作数 | 互换前提、错误日期差、读后擦除和矛盾判定均拒绝 | V8-11 至 14，逐项受限支持 |
| 同一工单更正日期后不重复计数 | 按稳定来源标识登记修订。仅对现行修订判断发生时间 | 8 月单据更正至 9 月后，8 月计数从 1 变 0，9 月从 0 变 1。旧修订重放不回退 | V8-16，两库显式启用 |
| 查询空清单时给出有效依据 | 明确登记作用域及事件类型。清单内容和范围版本一起验证 | 空清单写入后擦除，拒绝旧结果。重新读取仍可正确报告空清单 | V8-16，两库支持已登记修订 |
| 重试不能重复登记或冒用旧授权 | 将请求绑定主体、用途、策略和范围版本，提交时重新检查并复算 | 双连接只有一个首次登记。进程退出后重试得到正确状态。撤权后重新授予不能复用旧票 | V8-17，两库受限登记 |
| 团队协作与长期问题可持续更新 | 私有记录留在授权域，交接受控结论。依赖覆盖来源、实际输入和完整查询范围 | 新证据使旧结论失效。撤权后摘要、索引和备份不可复活信息 | V8-17、18 两库同库受限交接已接入，长期问题与跨库验收待完成 |
| 资源有限时正确选择证据 | 固定候选、阅读器和预算，先选满足全部前提的组合，再根据缺口补查 | 与同预算强基线做配对比较，分别计量修复、退化、P95 和费用 | 阶段 02 与 03 |
| 经验能改善后续行动 | 用成对历史回放验证技能，再独立评估写入、检索和决策策略 | 两题都正确才记成对成功。验证无关变化不会翻转正确动作 | 阶段 04 |

## 2　一次读取的决策路径

```mermaid
flowchart TD
    Q["问题、主体、用途、日期、预算"] --> R{"能否满足访问与时间约束"}
    R -->|否| X["停止或要求澄清"]
    R -->|是| T{"问题类型"}
    T -->|单值事实| S["按可见修订取状态"]
    T -->|长期问题| V["检查范围与新鲜度"]
    T -->|多步问题| D["拆分有依赖的证据需求"]
    D --> E["联合选择有效原文"]
    E --> C{"前提足够且结果可复核"}
    C -->|有缺口且仍有预算| E
    C -->|冲突或预算耗尽| X
    V -->|失效| X
    S --> G["按路径复核来源与权限"]
    V -->|有效| G
    C -->|通过| G
    G -->|复核失败| X
    G -->|通过| A["交付有出处的答案"]
```

普通单值问题优先走精确查询。多步问题仅对未满足的前提补查。长期问题依赖失效后需要按策略刷新。答案交付、持久登记、发出动作三个时点各自有授权要求。当前 SQLite 在受限清单上另有持久登记接口，执行器仍应在动作前独立核权。

## 3　V8-15 与 V8-16 的具体行为

### 查询过去时，隔离事后才知道的变化

Orion 7 月登记 A，9 月登记切换 B，11 月更正为 8 月 15 日已切换。问 8 月 20 日使用哪个池，10 月所知为 A，12 月所知为 B。10 月的读取也不能泄露 11 月将发生一次更正。

| 字段或路径 | 行为 |
| --- | --- |
| `valid_at`、`known_at` | 前者指定目标业务时点，后者指定可使用的知识截止时点。查询历史仍须通过当前授权。 |
| `valid_to` | 截止日已声明的业务结束时间可以保留，包括预定于未来结束的安排。 |
| `system_to` | 之后写入才产生的系统区间终点，在历史检索结果、重排输入和计量回调中隐藏。底层审计记录保留原值。 |
| 当前视图与历史视图 | 研究循环只将历史请求交给明确声明 `supports_history=True` 的适配器。声明是宿主的能力约定，需独立验证实现。缺少该能力时不调用视图，不回落到普通检索。 |
| 当前别名索引 | 不提供历史别名解析。收到历史条件就停止，避免拿今天的别名解释过去。 |

### 计算后发生撤回时，终验必须看到变化

```mermaid
flowchart TD
    A["审核候选与身份来源"] --> B["绑定问题、审核、实体和日期前提"]
    B --> C{"三库复核身份与全部输入"}
    C -->|失败或忙| F["返回 partial，不交付旧结果"]
    C -->|通过| D["释放锁后读取或规划"]
    D -->|需要补查| C
    D -->|完成| E["复算日期并记录交付候选"]
    E --> G{"复核三库与审核时的来源版本"}
    G -->|变化或忙| F
    G -->|通过| I["返回结论与证据"]
```

1. `compile_reviewed_day_join` 将审核记录摘要放入查询合同。即使选中同一个人，换了审核记录也会改变问题指纹。
2. 原生 SQLite 对一组拼写执行一次有界扫描。候选摘要绑定实体、类型、名称、别名和来源事件。资料不足或扫描不完整时不裁决唯一身份。
3. 在 Reader、Planner 收到输入前，以及交付候选日志写入后，`finalize_reviewed` 按文件路径顺序对本体登记库、索引库和记忆库申请短时写保留锁。同一文件只保留一个连接。遇到竞争写者即停止。每次复核后释放锁，模型调用期间不持锁。
4. 复查启用代次、登记与索引中的本体定义、索引实例、身份范围版本、候选及来源摘要。按当前可见性核对身份事件和所有实际输入。审核快照已绑定可见身份来源的编号、内容哈希和发生时间，后续每次检查都与审核快照比较。
5. 由宿主提供的原生绑定方法 `temporal_resolver=typed.resolve` 自动携带审核对象。包装解析器时显式传入 `identity_reader=typed`。缺少审核对象或后端缺少终验能力时，结果为 `partial`。身份依据须能在当前可见的记忆事件中复核，外部来源没有对应凭据时禁止交付。

**SQLite 接入约定**　宿主从已初始化的记忆实例创建 `backend = SQLiteResearchBackend.from_memory(memory)`，在 `read_identity_snapshot` 和 `ReviewedDayJoinReader` 都传入 `backend=backend`，再由同一研究后端执行。审核前按当前作用域绑定来源版本。缺少后端的候选可供查找，不能在原生 SQLite 路径交付。见[可运行示例](../../../tests/test_v8_identity_join_integration.py)。

### 身份范围版本如何阻断同值重建

假设审核时项目 P 的别名 Alex 指向实体 A，范围版本为 7。撤回映射使版本升为 8，按原值重建使版本升为 9。最终候选、实体编号与来源都相同，旧审核绑定的版本 7 已失效，调用方需重新解析和审核。

- [SQLite 本体索引](../../../src/agent_memory/ontology/store.py)初始化时创建 `ontology_identity_epochs` 和四个触发器。已有文件走常规初始化，未改动范围从 0 起算。部署前生成的审核快照应重取，升级不能推断此前的变更历史。
- 范围由分区、本体标识和本体版本确定。插入、删除和影响身份的更新与计数同事务提交或回滚。跨范围移动同时影响两边。按原值执行更新不会增加计数。
- 同一范围内无关实体变化也会使旧审核失效。这一粒度优先避免误放行，后续用重查率和 P95 评估代价。不同分区、不同版本单独计数。

### 哪些条件仍不能由本轮保证

- 身份范围版本只覆盖该 SQLite 身份索引。仅在事件表中撤回再原样恢复、授权变化或备份回退，仍需各自独立的修订与恢复机制。空身份范围的计数不证明任意查询结果为空。
- `review_id` 绑定审核记录。独立审批服务中的即时撤回仍需权威版本或轮询协议。SQLite 读取终验不能替代持久的交付决定和外部发送去重。
- PostgreSQL 的对应终验、离线副本恢复、跨角色摘要和缓存的历史隔离仍需单独验收。当前状态不能据此开放默认策略。

## 4　V8-16 如何验证“项目清单为空”

假设从读取到交付期间，有人登记 Orion 随后又擦除它。两次读取的列表都为空，第一次的处理依据却已经过期。调用方应先丢弃草稿，再用新凭据读取。新查询仍可得出空清单。

**启用范围**　适用于单个作用域下按事件类型登记的完整 SQLite 清单。宿主在服务启动时用已初始化的记忆实例配置后端。每次创建新后端都需显式启用，无需在用户查询中执行建表操作。启动失败时停止提供依赖版本的查询。

```python
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy, SQLiteResearchBackend,
)

backend = SQLiteResearchBackend.from_memory(
    memory, census_policies=(SQLiteCensusPolicy("projects", "project"),)
)
await backend.enable_census_epochs(memory.scope)
```

| 环节 | 行为 |
| --- | --- |
| 登记 | 按租户和命名空间隔离。用户、智能体、工作区、会话四个维度分别可共享，最多 16 个可见分区。为登记的事件类型建立范围版本。 |
| 变更 | 同一事务内更新受影响的计数，写入失败一起回滚。跨分区或类型移动时更新两侧。无关类型和不可见的兄弟会话不使查询失效。 |
| 签发 | 在同一读事务中取得清单、登记标识、各分区版本。签名范围还包括问题合同、策略和来源修订。空清单保留空来源列表。 |
| 复核 | Reader 输入前和交付前都要复核。清单相同但版本不同时丢弃旧草稿。登记项或触发器丢失时不得沿用旧凭据。 |

[原生实现](../../../src/agent_memory/retrieval/sqlite_census_epochs.py)仅在显式启用后安装持久表和四个触发器。普通后端保持原有清单复查语义。计数表仅保存分区键、登记的事件类型、随机登记标识与版本，擦除事件后保留计数。部署时应使用固定业务类型，避免将个人标识放入类型名。历史备份整体回退仍需外部恢复版本防护。

这个凭据只说明该登记范围内保留的记录在检查时成立。它不能证明现实中从未发生某事，也不能证明跨来源同步完整。开放语义搜索没有命中时应回答未知。

## 5　V8-16 来源修订与业务时间窗

**场景**　同一工单最初记录在 8 月 31 日，后更正至 9 月 1 日。若先过滤 8 月，再从过滤结果里选最新版本，第一版会错误地留在 8 月。原生 SQLite 现在先确定每个来源的现行事件，再应用左闭右开的发生时间窗。

| 操作 | 8 月现行数 | 9 月现行数 | 解释 |
| --- | --- | --- | --- |
| 工单 R 的修订 1，发生于 8 月 31 日 | 1 | 0 | 第一次写入 |
| 同一工单修订 2，更正至 9 月 1 日 | 0 | 1 | 同一事务关闭旧映射，写入新原文、映射和版本 |
| 再次投递完全相同的修订 1 | 0 | 1 | 返回旧事件编号和重复标识，当前映射不回退 |
| 保持修订 2 的编号，改正文或时刻 | 0 | 1 | 拒绝冲突，原结果不变 |
| 擦除修订 2 | 0 | 0 | 当前清单不复活修订 1。旧原文仍遵守各自的保留和擦除规则 |

### 宿主接入

```python
from datetime import UTC, datetime
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy, SQLiteCensusWindow, SQLiteResearchBackend,
)

aug = SQLiteCensusWindow(datetime(2026, 8, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC))
policy = SQLiteCensusPolicy("aug", "project", window=aug, current_revisions=True)
backend = SQLiteResearchBackend.from_memory(memory, census_policies=(policy,))
await backend.enable_census_epochs(memory.scope)
await backend.observe_census_revision(
    "aug", source_id="R", revision=1, actor="host", content="Orion accepted",
    occurred_at=datetime(2026, 8, 31, tzinfo=UTC),
)
```

- 写入入口接收宿主已授权、已清洗的原文。普通记忆、受保护的原子事实和文档接收流程继续使用各自接口。这个试点不调用模型和声明抽取器。新事件进入原生事件库，普通检索仍可能找到历史原文。只应把可进入该作用域的材料交给此接口。
- 同一分区和事件类型下，来源标识跨窗口保持稳定。修订从 1 开始连续递增，主体不可替换。不同分区的相同业务标识各自独立。宿主负责提供稳定标识，不从相似文本推断同一业务事件。
- 时间必须带时区，统一转为 UTC，保留微秒。仅指定窗口时，按原始事件逐条统计。启用 `current_revisions=True` 后，要求范围内所有活跃事件均有登记，混入未登记原文时拒绝完整计数。这里只查询当前所知的发生时刻，不支持历史 `known_at`、持续区间交叠或任意自然语言断言。
- 查询用单个 `enumeration` 或 `absence` 需求并限定 `allowed_routes=("census",)`。不经过普通检索、语义补查或视图回落。缺少范围版本、路由不符或超出预算时，停止并返回缺失状态，Reader 不接收部分集合。
- 显式启用时创建范围索引。受限查询以分区和类型为单位预检活跃行，默认 `max_scan=4096`，含窗外和历史修订。再用 `max_rows`、正文和 token 预算限制窗内结果。该上限约束清单候选，不代表整次请求的 SQL 工作量上限。相同分区和类型内的窗外变化也会保守地使旧凭据失效。
- 启用当前修订时另建修订映射表、唯一索引和变更触发器。范围版本是失效信号，单次业务提交可能前进多次。删除原文会级联移除对应映射，不把上一版自动恢复为当前值。

[修订实现](../../../src/agent_memory/retrieval/sqlite_census_revisions.py) · [写入回归](../../../tests/test_v8_census_revision_inputs.py) · [时间窗回归](../../../tests/test_v8_census_windows.py)

## 6　V8-17 交付决定如何只登记一次

首批支持第 5 节的单个受限清单。计数和空结果都能由程序独立计算。宿主在原生库中登记决定。票据只含库标识、尝试编号和结果摘要，不授予读取、执行或发送权限。

```mermaid
flowchart TD
    A["宿主确认主体、用途和受限清单"] --> B{"授权与清单覆盖有效"}
    B -->|否| X["拒绝或重新读取"]
    B -->|是| C["绑定请求、版本、摘要和到期时间"]
    C --> D["保存凭据并释放事务"]
    D --> E{"提交时在新事务内复核并复算"}
    E -->|失效| X
    E -->|有效| F{"该请求已登记"}
    F -->|是| G["返回 already_registered"]
    F -->|否| H["登记一次并返回 accepted"]
```

### 接入示例

沿用第 5 节已启用范围跟踪的 `backend`。示例中的身份和用途由可信宿主提供。授权配置只在宿主确认策略后执行，不得在每次用户查询时自动授予，也不能作为模型工具开放。

```python
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery

ledger = SQLiteCensusDelivery(backend)
await ledger.set_access(actor="Lin", purpose="audit", domain="aug", allowed=True)

query = MemoryQuery(memory.scope, "8 月登记了多少项目", request_id="report-001")
rows = EvidenceRequirement("rows", "projects", "enumeration", ("census",), "aug")
contract = QueryContract(query, (rows,), actor="Lin")
ticket = await ledger.prepare(contract, actor="Lin", purpose="audit", ttl_seconds=60)
status = await ledger.commit(ticket, contract, actor="Lin", purpose="audit")
```

| 操作 | 含义 |
| --- | --- |
| `set_access` | 仅供可信宿主管理本地登记权限。授权绑定当前作用域、主体、用途、清单和策略。撤回再恢复推进版本。 |
| `prepare` | 校验后端能力和授权，在同一事务内复用原生清单读取、输入保护与确定性渲染，存储摘要。重复准备同一请求不会延长有效期。 |
| `commit` | 在新的写事务核对库、尝试、主体、用途、请求、期限和授权，复算当前清单。首次成功返回 `accepted`。仍然有效的重复请求返回 `already_registered`。 |
| 发生冲突或过期 | 不覆盖原决定。清单或权限变化时重新获取授权和证据，使用新请求号。遇到提交结果未知时使用原票重试。 |

授权按清单定义隔离，唯一请求键按分区和请求号生成。两个角色即使都有权限，也不能互换同一请求。首次配置时创建实例、授权、登记三张表。登记表不保存问题、原文、答案及主体明文，元数据摘要仍应纳入保留治理。时限采用宿主时间，默认 60 秒，允许 1 至 3600 秒，达到到期时刻即拒绝。生产接入前仍需验证可信时间来源和时钟跳变。

**适用边界**　这是自愿接入的本地决定登记。普通 `answer()` 保留原有读取行为，不自动替调用方登记。当前不接收自由文本答案，不进行网络发送。不同数据库文件的独立初始化由实例标识隔离。完整备份复制了旧实例标识和状态，需要外部恢复代次、撤权及擦除日志才能排除回退风险。

[原生登记](../../../src/agent_memory/retrieval/sqlite_census_delivery.py) · [并发与故障注入测试](../../../tests/test_v8_census_delivery.py)

### PostgreSQL 的接入范围

[PostgresCensusDelivery](../../../packages/postgres/src/agent_memory_postgres/census.py) 绑定已初始化的 AgentMemory、一个作用域及一项不可变策略。宿主按[示例](../../../packages/postgres/README.md#closed-census-registration)调用 `register`、`observe` 和 `set_access`，再使用上面的单项查询契约。显式修订集合启用 `current_revisions=True`，时间窗可选，左闭右开。前述 MVP 更正集合由写入事务直接产生，必须提供时间窗，无需调用 `observe`。宿主负责输入授权与清洗，清单策略只约束受限登记。写入的历史原文仍可能被普通检索读取。

两库共享修订身份、授权键、票据和到期规则。PostgreSQL 在锁定命名空间、登记范围、授权行和请求后重新计算。受保护的父分区来源也会阻止登记。不同连接使用不同会话时区时，来源时刻统一按 UTC 计算摘要。票据绑定原生实例，不能跨库使用。

`max_scan` 默认 4096，统计当前可见的该类型活跃事件头，包括历史修订和窗外事件。额外读取一项用于判断超限。先检查当前行数与字节数，再读取正文计算 token。保护来源检查会遍历可见依赖，其成本还取决于授权记录和关联数。未测得生产吞吐前保留完整检查。

## 7　V8-19 · 双后端显式恢复与服务阻断

新接口 `SQLiteRestoreReadiness(latest, recovery_id=...)` 继承现有 `RestoreReadiness`，继续使用 `PurgeRestore` 的完整流验证、签名校验、原子删除重放与恢复回执。恢复元数据写在同一个原生数据库，不增加独立日志或依赖存储。

### 宿主流程

1. 将内容备份保持离线，初始化原生 repository。可信宿主在备份之外登记新的 `recovery_id`，并取得所有写入分区的最新删除 pin 与日志。实际物理恢复必须新建 ID，重试和普通服务重启复用本次 ID。
2. `await gate.begin(repository)` 在一个原生事务中登记 `pending`、轮换交付 store 身份、停用备份内全部清单授权。旧请求登记保留，不能通过恢复清空去重历史。相同 ID 重试不再次轮换；被新代次替代的旧 ID 禁止重新激活。
3. 对 manifest 内的每个分区调用既有 `gate.replay(operator, stream, reason=...)`。日志流必须完整、与外部 pin 一致。缺页、篡改或错误重放合同不产生部分删除。已有 checkpoint 回执的重试保留原 actor/reason 合同。
4. `await gate.complete(repository)` 在同一个 SQLite 工作单元中完整复核全部日志、恢复回执、水位、时钟下界和分区覆盖，然后写入 ready。显式登记的空范围、共享父分区和数据库中已有事件/删除分区同样必须有 pin。
5. 以同一个外部恢复 ID 和当前 pin 读取器配置所有服务进程。只有当前可信宿主重新 `set_access` 后，新请求才允许准备和登记；备份中的旧票仍拒绝。

```python
from agent_memory import AgentMemory
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.sqlite import SQLiteMemoryRepository

# restore_id, latest_pins 和逐分区的 operator/日志由可信离线恢复宿主提供。
repository = SQLiteMemoryRepository(restored_path)
await repository.initialize()
gate = SQLiteRestoreReadiness(latest_pins, recovery_id=restore_id)
await gate.begin(repository)
for operator, journal in pinned_partition_journals:
    await gate.replay(operator, journal, reason="offline-recovery")
await gate.complete(repository)

async with AgentMemory.local(restored_path, scope=scope, restore_readiness=gate) as memory:
    # 之后初始化原有 census backend，再由宿主按当前权限显式授权。
    ...
```

### 阻断与兼容性

恢复状态由已接入的原生 kernel、宿主与 worker 入口检查。恢复开始后，遗漏 gate、只挂旧版 `RestoreReadiness`、使用错误恢复 ID 都不能绕过这些入口的恢复屏障。普通查询、注册事实、状态读取、研究查询与清单登记均检查。读取期间若进入新的恢复代次，已经计算出的旧结果也不能返回。清单观察写入、版本登记和交付登记额外在各自原生写事务中复核。

同步写入及 typed admission 的幂等重试、审核、撤回，同样在实际写事务中核对捕获的恢复代次。抽取生成后进入恢复时不再派发审核；审核后进入恢复时不提交原子事实。后台 `MemoryHost`、`DurableAtomHandler`、`RefreshHost` 和 `DomainVerificationQueue` 在派发与发布处复用同一套检查，分批发布也逐批检查。已完成的旧 checkpoint 不能穿过新代次继续发布。Observation、Question、QuestionPage、Evolution 的内容、head 和 coverage 由既有工作单元共同回滚。

读取边界只做原生只读状态检查，不为普通读取额外申请写锁。真正的写入检查放在调用方已经持有的工作单元中，避免为门禁另开嵌套写事务。异步任务在开始时捕获恢复代次；运行中更换宿主 gate 不能使旧任务借新代次通过验证。

恢复后若绕过 kernel/host，直接调用 `QuestionService` 等底层派生服务，可信宿主必须显式包裹相同 gate 的访问上下文，并让服务使用同一个 repository 实例：

```python
async with gate.access(repository, scope):
    # 在此调用已经绑定 repository 的派生服务。
    ...
```

上述上下文同时验证当前外部 pin 并捕获代次。仅手工比较 `ready` 字段不满足此合同。原生底层工作单元与离线恢复管理接口仍供可信维护程序使用，不能将任意裸 SQL 操作当作已经接入的服务路径。

没有执行过恢复的新库保持原有行为。数据库一旦进入该恢复流程，后续重启须继续配置匹配的 gate。`ready` 只是本地恢复状态；每次使用仍须验证当前外部 pin，并按当前业务权限授权。恢复不会调用模型、发送消息或授权外部工具执行。

### 恢复后服务入口

MCP 的 stdio 与 HTTP 入口都接受 `--restore-checkpoints <外部清单> --restore-recovery-id <本次恢复标识>`，示例见 [MCP 部署说明](../../../packages/mcp-server/README.md#serving-a-restored-sqlite-database)。只提供清单沿用旧模式，已经使用恢复代次的库必须同时配置两项。CLI 只负责检查和服务，不能执行离线重放或代替授权。

如果备份早于某个后来被删除的修订，删除日志仅含目标 ID，不能恢复其来源键。首次验收及后续增量重放要求每个定向删除都能对应同一分区的删除凭据，归档也可由已归档记录证明。无法确认时返回 `purge_restore_identity_missing` 并拒绝服务。应换用包含相关修订或删除凭据的备份，再以新恢复 ID 执行离线恢复。历史上删除不存在的目标也可能触发此保护。整分区删除按原范围重放，无法由此重建备份后所有写入和幂等键。

清单授权、准备、登记和恢复完成操作在提交前再次确认外部清单。该检查能回滚已经观察到清单变动的事务。外部权威与 SQLite 仍需宿主协调，清单变化与数据库提交之间没有跨服务原子保证。

### 仍需单独验收

上述 CLI 接入针对 SQLite。PostgreSQL 宿主通过 [PostgresRestoreReadiness](../../../packages/postgres/README.md) 调用相同的 begin、replay 和 complete。新恢复代次在同一事务内轮换登记库标识、关闭授权并保留去重记录。宿主必须先保持备份离线并调用 begin，代码无法自动识别未经声明的文件替换、宿主复用过期恢复 ID，或外部 pin 服务回滚。不得把恢复 ID 保存在将被覆盖的同一内容备份里当作唯一权威。

历史交付登记中的摘要仍属于治理数据，本批保留去重历史，尚未定义其回收协议。外部权限同步、真实发送与接收端幂等、旧程序回退运行和大规模恢复成本分别验收。普通读取新增恢复状态检查，暂未测量 P50/P95 或锁竞争，不能据此声明更快或更省。

`complete` 的数据库事务与外部 pin 服务不是分布式事务。若 pin 在本地提交后前移，方法仍可能返回 pin 变化错误；服务随后会按新 pin 拒绝使用，必须重放新日志后重新验收。对 ready 状态重试 begin 也重新检查完整 manifest，不把本地状态当作外部删除权威。

## 8　V8-17、18 同库角色交接

最小场景是项目负责人可以核对明细，复核员仅获准接收某个统计范围的数量。可信宿主验证双方身份、角色及用途，保管查询和票据。只有 `CensusSummary` 可以传给接收角色。接收授权不会给该角色登记明细查询的权限。

```mermaid
flowchart TD
    A["宿主核实发送方和接收角色"] --> B{"原决定已登记且仍有效"}
    B -->|否| X["拒绝交接"]
    B -->|是| C["绑定唯一接收方及授权版本"]
    C --> D{"接收时双方授权与当前证据仍有效"}
    D -->|否| X
    D -->|是| E{"本次请求已接收"}
    E -->|否| F["写入一次接收时间"]
    E -->|是| G["返回已接收"]
    F --> H{"读取时再次复算"}
    G --> H
    H -->|有效| I["仅交付统计值、范围和证明摘要"]
    H -->|失效| X
```

沿用第 6 节的 `ledger`、`ticket` 与 `contract`。只有已获审批的宿主配置流程可以调用 `set_route`，不得在每次重试时自动授予权限。接收阶段须从已认证会话重建同一接收角色和用途。

```python
from agent_memory.retrieval.sqlite_census_handoff import CensusRoute, SQLiteCensusHandoff

link = SQLiteCensusHandoff(ledger)
route = CensusRoute("Lin", "Kai", "reviewer", "audit", "aug")
await link.set_route(route, allowed=True)  # 仅在审批生效时配置

await link.stage(ticket, contract, route)
receipt = await link.accept(ticket, contract, route)
summary = await link.read(ticket, contract, route)
```

| 边界 | 约束 |
| --- | --- |
| 交接准备 | 同一分区的同一请求仅绑定一个接收人、角色、用途、清单和授权版本。准备阶段不能隐式登记票据。 |
| 收件确认 | 复用当前后端的原生写事务。有效请求首次返回 `accepted`，重复返回 `already_accepted`。接收前、重试和读取均检查原票期限、策略、来源、范围和双方授权。 |
| 可见字段 | 只有 domain、kind、count、window 和 proof_sha256。摘要用于关联复核，不能取得原文、代表调用权限或替代当前授权。空清单结论只对登记范围成立。 |
| 落库 | SQLite 收件表只存请求摘要、绑定摘要和接收时间。PostgreSQL 在已锁定的登记行增加绑定摘要和接收时间两列。授权撤回重授、来源更正、擦除或恢复代次变化后，旧决定不能继续使用。 |
| 适用范围 | 同一个 SQLite 文件或同一 PostgreSQL 登记库，宿主可信，单来源清单，无自动发送。接收时间表示同库确认，无法保证跨服务或备份之外的业务动作只执行一次。 |

PostgreSQL 宿主用 [PostgresCensusHandoff](../../../packages/postgres/README.md#single-recipient-handoff) 包装同一登记对象，沿用上面的路由和三步调用。[两库共用的测试](../../../tests/test_v8_census_roles.py)覆盖接收人争用、重复确认、到期、双方撤权后重新授权与跨窗更正。恢复后必须分别重新授予登记和接收权限，并使用新请求。

## 9　V8-08 派生向量如何判断仍可用

受控来源嵌入与可选块索引有不同的权威来源。前者使用既有授权版本和派生记录。模型运行期间，另一实例撤回再恢复授权会使在途结果失效，旧缓存不能命中。后者由主存决定块的可见性和内容。写入向量前后核对同一个块，检索时先按模型和可见范围过滤，再回主存比对版本和摘要。主存已更新而向量仍旧时，跳过候选，等待重新索引。

升级时先停旧写入进程，以有权修改表结构的角色执行 `PgVectorIndex.initialize()`，再用当前可见的块执行 `reindex(blocks)`。旧行缺少版本和摘要，高层检索在回填前会跳过。低层省略模型的兼容查询仍可搜索全部模型，不能直接作为角色交付入口。单个 ID 只保存一个向量。主库删除与向量发布分开提交，可能留下无法交付的孤立行。版本回退、模型轮换与清理步骤见[部署说明](../../../packages/postgres/README.md#durable-semantic-memoryblock-search)。

## 10　下一批验收

按[实施计划](plan.md)先复测已有模块并用实际接入样例复核更正、引用与拒答。独立接收端、外部授权和撤回协议后续单独验收。跨库发送必须在发送前重新核权，由接收方持久保存业务幂等键，单独验证发送方回退及丢失确认。多来源场景补测权限交集、反证和分歧隔离。
