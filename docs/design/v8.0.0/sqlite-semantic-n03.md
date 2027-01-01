# N03 · SQLite 持久化语义召回

[实现](../../../src/agent_memory/retrieval/sqlite_semantic.py) · [测试](../../../tests/test_v8_sqlite_semantic.py) · [规模探针](../../../examples/v8_sqlite_semantic.py)

## 适用范围

默认实现精确余弦对照。普通安装无需新扩展，不下载权重，不改变默认召回策略。仅处理宿主明确授权送入编码器的普通 `agent.memory` 完整事件，使用一个原始区间，当前上限 1,024 字符。过长的原文、受管票据、受保护准入来源以及不匹配的原文均不能写入此索引。未提供自动全库扫描或自动外发。需要跨窗口原文时可启用下述完整事件模式，专用授权来源仍独立处理。

语义通道按作用域和向量代际搜索全部已索引事件。它只复用原文区间和修订定位，不查看 BM25 排名或词项命中。向量按事件的情节通道返回，与词法的同一事件合并。索引不是完整性证明。最终交付保留原有解析器、来源核验和权限检查。历史查询沿用双时态路径。

## 接入

以下片段放在宿主的异步函数内。宿主提供初始化后的 SQLite 仓库、作用域、真实模型执行器、已授权的 embedding 请求、部署规格、插件加载器和候选权限解析器。编码器应使用普通文本 embed 接口，避免重复添加前缀。向量模型权重及分词器修订应写入 spec.embedding_version。

```python
from agent_memory import AgentMemory, PluginKind
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.retrieval.semantic import SemanticRetrieverPlugin
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex

encoder = runtime.bind_semantic(
    request, spec, document_prefix="passage: ", query_prefix="query: ",
)
index = SQLiteSemanticIndex(repository, scope, encoder.vector_spec(), "g1")
await index.initialize()
register_sqlite_lexical_retriever(loader, repository)
loader.register(
    name="semantic-vector", kind=PluginKind.RETRIEVER,
    factory=lambda: SemanticRetrieverPlugin(encoder, index),
)
try:
    for name in ("scoped-lexical", "semantic-vector"):
        await loader.load(name, PluginKind.RETRIEVER, context)
    pipeline = AdaptiveRetriever(loader.loaded, resolver).as_recall_pipeline(
        needs=RetrievalNeeds(primary="hybrid")
    )
    async with AgentMemory.local(path, scope=scope, recall_pipeline=pipeline) as memory:
        receipt = await memory.observe(text)
        await index.index_events({receipt.event_id: text}, encoder)
        result = await memory.recall(query)
finally:
    await loader.close()
```

`path` 与 repository 必须指向同一个库，context.scope 必须等于 scope。已恢复的库须传入外部固定并经验证的 restore_generation。恢复未完成时拒绝读写。模型调用仍须通过部署权限与计量，索引写入不能代替原文处理授权。

## 跨窗口召回与完整事件交付

当更正、否定或例外在原文另一端时，仅取命中窗口会丢失限定语。新模式为同一普通事件保留多个向量，融合前交付同一份完整原文。宿主须事先授权处理完整事件。使用[固定 E5 CPU 部署](../../../packages/local-models/README.md)或相同接口的编码器，在上方示例中替换索引构造和两个插件的注册步骤。

```python
index = SQLiteSemanticIndex(repository, scope, encoder.vector_spec(), "g1", whole_events=True)
await index.initialize()
index.register_retrievers(loader, encoder)
```

- 每条原文 1 至 4,096 个字符，按 1,024 字、重叠 128 字切成最多 5 窗。设检索名额为 K，先取最多 5K 个窗口，再按事件去重并取前 K。每个事件的最高余弦分决定顺序，同分按事件 ID。标量与分块扫描规则相同。重复提及不能挤占其他事件的名额。长事件有更多匹配机会，质量影响待实测。
- 一批最多 128 个窗口，且受部署上限约束。E5 每次最多 8 窗，每窗含前缀与特殊符号最多 512 token。字符上限不保证能编码，超过限制整批拒绝。示例逐事件写入。采用固定权重、分词器和前缀，部署不自动联网。索引代际包含窗口策略，旧代数据不会自动出现，切换前须用已获授权的原文另行回填。
- 词法按现有片段排名，命中后复查同分区、活动状态、事件类型、票据、保护范围、修订和原文片段，合格后取整。该模式两路仅接受范围内的普通事件，超过上限时不把片段当成完整事件。词法后过滤可能减少候选数。两路配置混用出现同 ID 不同文本时仍拒绝冲突，报告 `fusion_conflicts` 和 `degraded`。预算不足会丢弃整个事件，最终交付仍核对原文与权限。
- 已有 [JointFocus](../../../src/agent_memory/retrieval/joint_packing.py) 可以对完整事件上的多个约束一起选证，仍需宿主显式提供关注项。该路径不推断更正的真假。

### 真实模型验证口径

[验证程序](../../../examples/v8_e5_recall.py)在单个临时 SQLite 库中写入 28 条英文合成事件，用 16 道冻结开发题比较词法、独立语义与混合。每路最多 8 个候选，另报融合前 8，固定 1,024 估算内容 token，分 3 条和 2 条两档独立召回。以每道问题必需的完整原文和事件引用是否交齐计分，报告 20 个必需事件的命中、成对得失、降级、编码调用、输入 token 和召回延迟。延迟包括查询编码与终验，未计模型加载与索引构建。16 题的 P95 是单次样本最大值，不能推断生产尾延迟。

```sh
python -m pip install -e . -e 'packages/local-models[e5]'
PYTHONHASHSEED=0 python examples/v8_e5_recall.py /path/to/verified-e5
```

[只读验证任务](../../../.github/workflows/v8-e5-runtime.yml)仅在同仓相关改动发往 dev/v8 的 PR 中运行，下载固定公开权重，校验摘要，只上传汇总。模型失败和降级不剔除题目。没有使用 Reader、独立留出集或付费 API，`answer_accuracy` 保持为空。

### 三路交付对照 · synthetic-e5-recall/2

每档分别运行三次完整的 16 题召回，复用同一索引。独立语义仅向现有 available 路由提供 semantic-vector 插件。三路都经过组包、终验、整条原文与引用核对。逐题核对单路候选 ID 和名次与混合池的分路记录一致，同时核对两档候选排名。任一处漂移均中止比较。两档均能容纳每题最多两条必需事件。混合池并集可能超过单路深度，交付上限相同。

报告中题号从 1 开始。每档分开统计各路交齐的题数、必需事件数、未列为必需的事件数、候选齐全但交付不齐的题号和两两比较的得失。未标注为必需的事件也可能有用。对候选齐全但交付不齐的题目，另存候选顺序、合成事件编号、分路名次、必需和交付标志，不写入正文。构建耗时只计逐事件索引，构建与查询分开计量。每档独立语义和混合各编码 16 次，词法 0 次。固定顺序与小样本限制了延迟比较。

`rendered_json_e5_tokens` 使用校验过的 E5 分词器，累计问题、按交付顺序排列的事件 ID、正文和来源所组成的紧凑 JSON 的未截断长度，含特殊 token。该值仅用于比较本地组包大小，未计聊天模板和生成模型分词差异。未发送给 Reader，`reader_input_tokens` 与 `answer_accuracy` 为空。重放旧协议请用下方对应版本。回退本次探针及其工作流即可恢复两路对照，无存储迁移。

#### 三路实测 · 2026-12-16

[运行 49781729069](https://github.com/agent-memory-lab/agent-memory/actions/runs/49781729069) 使用 [ed868233](https://github.com/agent-memory-lab/agent-memory/commit/ed8682335373df0345658e4f3cbf315c43c78904)。[归档](https://github.com/agent-memory-lab/agent-memory/actions/runs/49781729069/artifacts/16991021766) ZIP SHA-256 为 `99ca3d170fc990f34fa70f6cf6a61d842c4c33550efcf6cd3d9bf372e743a091`，已比对日志与归档。建索引 887.73 ms，编码 28 次共 1,450 输入 token。查询共 64 次编码、704 输入 token，零失败、零降级。

| 条数上限 | 路径 | 整题交齐 /16 | 必需事件 /20 | 额外事件 | 估算内容 token | 本地 JSON 的 E5 token | 召回 P95 毫秒 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 3 | 词法 | 12 | 16 | 22 | 3,902 | 4,743 | 24.27 |
| 3 | 语义 | 16 | 20 | 28 | 7,514 | 8,072 | 28.84 |
| 3 | 混合 | 16 | 20 | 28 | 6,641 | 7,336 | 34.56 |
| 2 | 词法 | 12 | 16 | 12 | 1,754 | 2,652 | 18.31 |
| 2 | 语义 | 16 | 20 | 12 | 2,963 | 3,785 | 25.72 |
| 2 | 混合 | 15 | 19 | 13 | 2,669 | 3,536 | 31.18 |

两档词法在无共同词项组均为 0/4。语义和混合的候选前 8 都交齐 16 题所需事件。仅两条上限的混合路径丢失第 2 题的预约日期。复查词法单路只命中保险记录，此语料最长三条合计 907 估算 token。独立用仓库融合与打包函数枚举可复现保险记录挤出语义第二名的现象。原始汇总没有保存该题逐项名次。跨题结论需更大样本和真实 Reader；不因该反例调整默认权重。

### 2026-12-16 CPU 验证 · 历史 /1

[云端记录](https://github.com/agent-memory-lab/agent-memory/actions/runs/49700276947)使用实现版本 [2291dd41](https://github.com/agent-memory-lab/agent-memory/commit/2291dd41b586e972f43aae8eefaf1ee3dbf703b5) 的相同运行时代码和开发集，单独的执行配置见该次运行。报告 SHA-256 为 `27f56ccf0b8764ff428913e0e61e5aa841c56e0d5fde8a2a3528fe0dee95ce33`。语料与题目标签合并摘要为 `79a35d775e13e02f35bbab9edbf37ac7b866ac703dcf6f3122da1db8955e3bbc`。

| 策略 | 候选前 8 齐全 | 最终证据交齐 | 必需事件交付 | 内容 token 合计（估算） | 召回 P50 / P95（ms） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 词法整条 | 12/16 | 12/16 | 16/20 | 3,902 | 12.17 / 16.43 |
| 词法与 E5 融合整条 | 16/16 | 16/16 | 20/20 | 6,641 | 21.64 / 23.35 |

两组均启用相同完整事件模式。无共同词项组从 0/4 到 4/4，强干扰、跨窗口和多事件三组均为 4/4。独立语义候选已覆盖 16/16，因此此次不能证明融合超过单路语义，也未单独估计完整事件相对摘录的收益。索引编码 28 次共 1,450 输入 token，查询编码 16 次共 176 输入 token，无调用失败或检索降级。混合策略多交付约 70% 内容，补回必需证据与带入更多干扰均可能增加成本。后续须测交付精度、额外 token 与真实问答，保留显式启用。

## 更新、失效和回滚

- 每批 1 至 128 条，另受部署批量上限约束。先验证原文和登记批次，释放数据库写锁后再编码。发布前重验分区、原文修订和每条登记令牌。一条失效将回滚整批新向量。模型失败不会回滚已提交的观察，宿主可以从授权原文重试。
- 归档、修改和删除事件时，同库触发器在原事务内清除所有代际的关联向量。撤销单个索引任务可调用 `await index.invalidate([event_id])`。此调用只作用于当前代际，彻底擦除原文仍走 `forget`。取消模型请求和迟到写入分别测试。
- 部署、模型、维度、归一化、版本、前缀和索引代际共同隔离数据。切换时在另一代重新索引已授权事件，验证后由宿主切换插件。回滚可切回旧代或只用词法。旧代退役时调用 `await index.clear()`。本批不自动双写或切换。
- 混合检索中语义插件不可用时，既有管线报告 degraded 且保持 partial。不能用检索空结果确认事实不存在。表和触发器可用仅说明可以查询，不能推断回填完成。

## 机械验证

[实现提交 a543d100](https://github.com/agent-memory-lab/agent-memory/commit/a543d100a47d5cead545516788a68141cdc8beda)。Python 3.13、SQLite 与隔离 PostgreSQL 16.2 执行以下相关回归，668 项通过，0 失败、0 跳过，耗时 73.01 秒。SQLite 索引专项 12 项包含在内。PostgreSQL 仅用于确认相关既有契约未退化。

```bash
python3.13 -m pytest -o addopts='' -q tests/test_v8_sqlite_semantic.py tests/test_v8_hybrid_routing.py tests/test_v8_model_*.py tests/test_v8_joint*.py tests/test_adaptive_retrieval.py tests/test_governed*.py tests/test_pipeline_delivery_guard.py tests/test_final_delivery_guard.py tests/test_vector_numerical_stability.py tests/test_semantic_reranker.py tests/test_hybrid_candidate*.py tests/test_architecture.py tests/test_sqlite_initialization.py tests/test_restore_readiness.py tests/test_v8_open_vocabulary.py packages/python-sdk/tests --junitxml=n03dual.xml --tb=short -ra
```


```bash
PYTHONPATH=src python3.13 examples/v8_sqlite_semantic.py
python3.13 -m pytest -q tests/test_v8_sqlite_semantic.py
```

使用临时文件库、单并发、384 维确定性合成向量。重新打开后执行一次预热和 32 次相同查询，返回前 8 项。每次与独立的原始内积穷举排序比较，包含同分时按 ID 排序。计时覆盖索引查询、连接、范围检查与原文读取，不含文档嵌入、查询编码、模型推理或端到端交付。

| 记录数 | 初测 P50 / P95（毫秒） | 增加索引可用性复查后 P50 / P95（毫秒） |
| ---: | ---: | ---: |
| 1,000 | 20.92 / 24.01 | 22.30 / 30.70 |
| 10,000 | 194.65 / 209.95 | 194.03 / 268.87 |

两次运行均通过排序核对。样本量有限，不能把两次差异归因于某项检查。精确扫描成本随向量数量增长。后续以相同候选权限、同一向量空间和预算比较加速索引，测量近似召回损失、并发下的内存与端到端 P95。单元测试的同义改写来自确定性编码器，不能外推真实模型准确率或 SOTA 成绩。

## 旧版标量队列的并发复查

```bash
PYTHONPATH=src python3.13 examples/v8_sqlite_semantic.py --concurrent
```

每组热身后执行 64 次相同查询，按并发数成批提交，每批等最慢请求返回后再开始下一批。单个索引实例绑定同一事件循环，不共享查询结果。初测使用独立线程并发扫描，复测在申请线程前排队，进入扫描时再开读快照。计时包含等待。复测的每个结果都比对独立排序，64 次请求全部完成后统计超过 2 秒的数量，未启用插件超时取消。

| 事件数 | 并发 | 并行扫描 P95（毫秒） | 排队扫描 P95（毫秒） | 超过 2 秒的次数，前 → 后 |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 1 | 26.41 | 27.67 | 0 → 0 |
| 1,000 | 8 | 915.07 | 178.24 | 0 → 0 |
| 1,000 | 32 | 3,367.36 | 617.25 | 38 → 0 |
| 10,000 | 1 | 213.35 | 216.67 | 0 → 0 |
| 10,000 | 8 | 8,567.74 | 1,628.06 | 64 → 1 |
| 10,000 | 32 | 32,768.09 | 6,052.98 | 64 → 46 |

排队改善了这组并发负载的尾延迟。1 万条、32 并发仍有 46/64 超过两秒，实际插件可能在召回前超时并进入降级。多进程或多个独立索引实例不共享队列。当前保留显式启用，评测加速后端时须同时报告降级率、召回和最终问答。这里的时间没有覆盖模型调用，不能等同于用户请求延迟。

## 可选批量精确扫描 · 2026-12-16

安装 `pip install -e '.[dense]'`，开发依赖也包含 NumPy。按接入示例复用同一个索引实例，构造时开启批量扫描。

```python
index = SQLiteSemanticIndex(repository, scope, encoder.vector_spec(), "g1", vector_batch_size=32)
```

上限可取 1 到 32。设回默认值 `None` 即使用标量队列，索引格式相同，无需重建。批次只合并同一实例、同一事件循环中已就绪的请求，不额外等待凑满。读取前冻结批次，后来的请求另取快照。单个请求取消不影响其他请求，整批取消时请求中止扫描。没有跨请求答案缓存。交付仍须复核来源与擦除状态。

[扫描实现](../../../src/agent_memory/retrieval/semantic_scan.py)分块计算双精度点积，对块内前 K 及误差范围内的并列项用标量重新计算，按分数和事件 ID 确定顺序。向量矩阵块目标上限 1 MiB，另需 SQLite 行、分数和各请求的前 K 内存。重复向量可能让整块都进入复算。仍为精确线性扫描。

### 同机对照

运行 `PYTHONPATH=src python3.13 examples/v8_sqlite_semantic.py --compare`。Python 3.13、NumPy 2.2.4，384 维等幅随机正负向量，每组 64 个不同查询，预热后先标量后批量。每次前 8 个 ID 的顺序均与独立汉明距离穷举相符。时间为毫秒。

| 事件 | 并发 | 标量 P50 | 批量 P50 | 标量 P95 | 批量 P95 | 超过 2 秒的请求数（标量 → 批量） |
|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 1 | 15.02 | 7.26 | 16.95 | 9.06 | 0 → 0 |
| 1,000 | 8 | 72.21 | 11.50 | 123.80 | 15.72 | 0 → 0 |
| 1,000 | 32 | 249.68 | 26.04 | 468.20 | 30.17 | 0 → 0 |
| 10,000 | 1 | 136.94 | 44.53 | 158.09 | 50.78 | 0 → 0 |
| 10,000 | 8 | 649.81 | 70.50 | 1,090.76 | 73.67 | 0 → 0 |
| 10,000 | 32 | 2,227.64 | 164.30 | 4,158.75 | 168.01 | 36 → 0 |

仅计索引查询。两秒为事后统计阈值，未触发真实插件超时。上一节使用不同负载，不能作本表基线。突发并发有利于合批，分散到达、多实例、真实编码与问答耗时仍需独立测量。此实验不衡量语义召回质量或多模型问答准确率。
