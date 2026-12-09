# Agent Memory 与其他记忆框架的对比

[English](FRAMEWORK_COMPARISON.md) · [README](../README.zh-CN.md)

**Agent Memory 最适合需要在证据变化时，明确控制“哪些事实仍可使用”的应用。** 它将来源接纳、条件和时间、更正、交付检查与删除恢复连接起来，并提供 Python + SQLite 的基础运行方式，方便在接入模型和服务前验证这些行为。

本页比较官方文档中的架构和已支持行为，资料核对日期为 **2026-11-04**。本项目审查版本为 `0867f5d`，包含远端 `5ce6734`。其他项目依据下方官方资料描述；持续更新的文档不等于已固定版本、实际执行的 SDK 对比。Mem0 指 **OSS**，Graphiti 指**开源引擎**，分别不代表 Mem0 Platform、Zep Cloud；Letta 的当前 Agent 文档与旧版 v1 SDK 也分别说明。

## 各框架的适用场景

下表的选型建议是根据已公开设计作出的判断，不是实测排名。

| 框架 | 已公开的优势 | 特定需求下 Agent Memory 的优势 | 何时适合选择对方 |
| --- | --- | --- | --- |
| **Mem0 OSS** | 可嵌入的记忆 API、自托管服务、可配置的模型/嵌入/存储，以及历史存储。[官方概览](https://docs.mem0.ai/open-source/overview) | 需要解释事实为何可用时，提供显式的结构化接纳决策和按来源更正、撤回的规则。 | 主要需求是通过 Mem0 生态配置记忆写入和检索。 |
| **Graphiti** | 实体关系图、Episode 来源追踪、双时态、事实失效，以及语义/关键词/图检索。[官方仓库](https://github.com/getzep/graphiti) | Python + SQLite 基础路径无需图后端，并提供对离线旧备份重放来源删除的流程。 | 业务重点是实体关系、图遍历与时序图构建。 |
| **Hindsight** | Retain 提取带上下文的事实、记录发生与获知时间，自动整理带支撑证据的 Observation；Recall 组合多种检索策略。[Retain](https://hindsight.vectorize.io/developer/retain)、[Recall](https://hindsight.vectorize.io/developer/retrieval) | 需要由宿主明确指定受支持的条件、来源权限和发布规则，并以代码检查待决、争议和未知状态。 | 希望采用 retain/recall/reflect 流程与自动 Observation 整理。 |
| **Letta** | 持久化 Agent 管理记忆、工具与会话；当前文档使用 MemFS，旧版 v1 SDK 另有可由 Agent 编辑或设为只读的记忆块。[持久化 Agent](https://docs.letta.com/concepts/stateful-agents)、[v1 记忆块](https://docs.letta.com/v1-sdk/memory/memory-blocks) | 已有宿主管理执行与授权时，可通过独立记忆库取得受预算约束的证据包。 | 希望统一管理持久化 Agent 身份、执行和记忆。 |
| **LangMem** | 不绑定存储的抽取基础组件、记忆工具、后台整理和提示优化；高层集成使用 LangGraph Store 与命名空间。[概览](https://langchain-ai.github.io/langmem/)、[概念](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/) | 需要现成的 SQLite/PostgreSQL 记忆实现，以及明确的更正、最终交付和恢复规则。 | 已有 LangGraph 应用，希望围绕所选存储组合记忆处理和提示适配。 |

来源追踪、时间、结构化记忆和删除 API 是多个框架共同关注的问题。某项能力未出现在引用页面中，并不等于该框架不支持；是否具有同等的完整流程，需要按各自支持的接口和配置实际测试。

## 可以直接检查的优势

| 优势 | 给应用带来的价值 | 验证依据与适用边界 |
| --- | --- | --- |
| **基础部署负担小** | 基础持久化与检索无需模型密钥、向量数据库或后台服务。 | [核心依赖](../pyproject.toml)、[快速示例](../examples/quickstart.py)。零第三方运行时依赖仅指核心；自动抽取和可选集成有各自要求。 |
| **事实使用前有明确决策** | 区分已接纳、待核验、有争议的 Atom 候选，并检查原因与来源。 | [接纳规则](ATOM_ADMISSION.md)、[接纳测试](../tests/test_atom_admission.py)。宿主提供属性定义、策略和可信来源权限；置信分数本身不证明事实成立。 |
| **更正保留独立依据** | 撤回一个贡献时保留其他独立支撑；新值的证据消失，不必让已有独立终止证据的旧值重新生效。 | [更正示例](../examples/contribution_memory.py)、[生命周期测试](../tests/test_contribution_lifecycle.py)。使用受治理的贡献接口和显式状态终止证据。 |
| **条件不足时可以返回未知** | 带项目限制和例外的偏好，只有在可信上下文足够时才可采用；缺失条件对调用方可见。 | [条件示例](../examples/derived_contextual_observation.py)、[条件测试](../tests/test_contextual_memory.py)。适用于受支持的条件算子与已注册策略，不是任意自然语言规则引擎。 |
| **历史仍受当前证据约束** | 分别查询事实何时适用、系统当时知道什么；擦除不会因历史查询而被绕过。 | [双时态规则](BITEMPORAL_MEMORY.md)、[时间测试](../tests/test_bitemporal_claims.py)。不同对象和入口的历史能力有明确范围。 |
| **返回前重新检查可用性** | 异步检索期间删除或失去访问权限的证据，在受支持的最终交付处被拒绝。 | [交付检查测试](../tests/test_final_delivery_guard.py)。检查只保证该时点，不能撤销已经交付的副本或管理未接入的外部缓存。 |
| **恢复备份时延续删除决定** | 旧备份恢复后先离线重放完整删除日志，保留其他来源，再由宿主决定是否开放服务。 | [恢复示例](../examples/purge_restore.py)、[流式恢复规则](PURGE_RESTORE_STREAMS.md)、[故障及进程强杀测试](../tests/test_purge_restore_stream.py)。宿主必须在备份外保存最新可信检查点；不等同于物理磁盘擦除或自动删除外部副本。 |

这些规则组合起来的价值是：返回事实有可用证据，更正的影响可检查，恢复内容时不会默默丢失另行保管的删除决定。

## 用行为展示差异

安装核心后运行：

```sh
python examples/contribution_memory.py
python examples/purge_restore.py
```

更正示例输出 `October 2: ['Hangzhou']` 和 `October 6: unknown`：删除“住在上海”的证据后，独立的“已离开杭州”依据仍然有效。恢复示例检查删除日志重放后，被擦除来源仍不可用，另一条来源仍保留。

安装 Python SDK 后还可运行：

```sh
python -m pip install -e packages/python-sdk
python examples/derived_contextual_observation.py
```

它展示宿主指定的项目条件和节假日例外。这些示例采用合成输入和确定性适配器，用来验证行为；自动抽取效果需要另行评测。

真正比较其他框架时，应先固定预期行为，再向各方输入相同材料：

| 场景 | 每个框架都应记录的结果 |
| --- | --- |
| 新地址的证据被删除，但有独立证据表明旧地址已经失效 | 当前答案、保留的历史、支撑来源 ID，以及是否返回了没有依据的地址 |
| 项目偏好带例外，查询上下文缺失 | 结果是否保留限定或返回未知，是否被误当成无条件偏好 |
| 检索期间删除来源或变更权限 | 最终输出是否仍带旧文本或引用 |
| 删除后恢复旧内容备份 | 需要额外保存哪些控制数据、执行哪些操作，被删除来源是否重新出现 |
| 后台写入被取消或进程停止 | 原子性、重试行为、重复发布、恢复耗时与资源消耗 |

使用各框架推荐配置，公开适配器，并区分框架原生行为和额外宿主逻辑。缺少适配器时标为未测试；不适用的场景应在执行前声明。这些用例的存在本身不能证明其他框架失败。

## 还需要实测证明的优势

对 `0867f5d` 的本地审查记录了 **5,735 项通过、2,156 项跳过，以及 3 项显式排除的模型测试**。远端 `5ce6734` 的[CI 包括真实 PostgreSQL 与安装包检查](https://github.com/agent-memory-lab/agent-memory/actions/runs/41797282621)，均已通过。这是本项目的工程验证，不是跨框架准确率或成本优势。

仓库已有 [Agent Memory/Mem0 OSS/Graphiti 对比工具](UNIFIED_LOCAL_BENCHMARK.md)和[完整 LongMemEval-S 协议](FULL_LONGMEMEVAL_LOCAL_RUN.md)。过去的短测使用不同提交和配置，不能直接代表当前版本领先；本页没有新增跨框架质量、延迟或成本成绩。

发布量化优势前，应记录：

- 相同的留出输入、问题和答案评估器；标准答案不进入写入和检索路径。
- 固定的框架版本、模型 digest、硬件、存储、提示和预算；公开各框架原生流程中无法统一的差异。检索对比采用共享回答器，额外 Reflect 或推理调用单独计量。
- 全部计划样本，包括失败与超时；质量分数同时展示完成率。预先声明的不适用场景仍需保留记录，见[分母规则](EVALUATION_DENOMINATORS.md)。
- 写入、检索、回答、重试、后台任务、初始化和清理的开销；展示 p50/p95 延迟、实际模型用量和资源峰值。基础路径不调用模型，不代表模型辅助流程没有成本。
- 多次重复与轮换执行顺序；必要时按来源或会话分组，保留原答案、证据、运行清单和不确定性估计。

Agent Memory 仍处于 **Alpha**。显式规则需要宿主配置，派生视图和历史查询存在覆盖范围；通用关系图探索、完整 Agent 执行平台则是另外的产品需求。可以根据可检查的记忆生命周期选择本项目，再用受控评测确认它是否改善目标业务。
