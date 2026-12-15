# V8-23、24 写入值与查询输入复核

2026-12-15 · [基线 cfcfed6a](https://github.com/agent-memory-lab/agent-memory/commit/cfcfed6a514de1a15181daf9ca15c631b58bf9c4) · [计划](plan.md) · [任务](task.md)

## 写入

同一条来源说 “I still prefer tea.”，生成器却提交了 coffee。此前引文确实存在且模型置信度达标，coffee 仍能覆盖 tea。测试使用实际写入、重试、历史读取和下一次更正核对结果。SQLite 另检查关闭重开后仍能找到原始事件。

开启 `require_source_quote=True` 后，普通生成声明需要在同一引文中找到原值，检查词和简单数字边界。完整 JSON 对象需按规范字段名匹配值与类型，重复键、非有限数和顶层数组不可作为字段证明。一个事件内通过前置校验的同范围同字段候选值冲突时整组拒绝，保留原始行号。值缺少支持时报告 `source_value_unverified`。仅因值未获支持而拒绝时，原始事件保留，旧声明和版本不变，后续合法更正仍能生效。

宿主可以在已知字段上选择更严格的整句模板。构造时复制模板映射。按别名归一后的字段取模板，必须有且只有一个 `{value}`，按字符串替换后与完整引文和整条消息逐字相同。没登记的字段不回退到普通匹配。

```python
memory = UnifiedMemory.local(
    path, scope, generator=generator,
    require_source_quote=True,
    claim_value_templates={"drink": "I prefer {value}."},
)
```

**适用范围**　字面匹配不能判定主体、否定、时态或条件。“I prefer tea, not coffee.” 同时出现两个词，若只提议 coffee，普通匹配仍可能放过。整句模板只适用于格式可控的输入。中文局部字符串可能被接受，译名、单位换算或重复引文首次落在单词内部可能被拒。需要语义核验时走受审查的准入路径。现有历史声明不会被自动重写。未启用引文要求的普通抽取和受信 metadata 的默认配置保持不变。

[HTTPS 单题诊断](../../../experiments/public_longmemeval/README.md)的引文协议改为 `quoted-claim-literal/3`。结果分列提议数、达到置信度的数量、接纳数、拒绝原因和落库数。模拟样本两条提议都达到置信度门槛，只有一条通过值核验并落库。总调用数仍为五次，均为模拟。旧版有引文的实验须固定旧提交复现。

## 查询

非空白输入经 `ascii-han/1` 得不到任何词项时，SQLite 词法查询原本会走浏览分支，开放式时态检索也可能返回不相关的声明。现在这两处返回空候选。显式空白浏览、最近事件、可识别的混合文本、注册问题和主动请求的状态分别保留。注册读取和最终授权按身份核实，不受此过滤影响。

此处没有改变索引版本，没有增加假名、谚文或西里尔分词，也没有禁用独立语义通道。对有词项但零重叠的时态候选，仍需另行测量和校准。新行为会影响此前意外依赖无词项查询来枚举记录的调用方。

## 云端回归

Linux，Python 3.13.5，pytest 8.4.2，SQLite 3.46.1，隔离 PostgreSQL 16.2、pgvector 0.6.2、psycopg 3.3.10。使用临时测试库、真实 pg_dump。合并前需另查同一提交的完整 CI。

| 对照 | 通过 | 失败 | 跳过 |
| --- | ---: | ---: | ---: |
| 基线原有核心回归 | 822 | 0 | 0 |
| 基线仅加两份新核心测试 | 7 | 33 | 0 |
| 本批新增核心用例，已含在下一行 | 40 | 0 | 0 |
| 本批核心、V8、架构与双库相关回归 | 862 | 0 | 0 |
| 扩展选证、检索、时态、块与准入回归 | 507 | 0 | 0 |
| LongMemEval 离线测试，含新增模拟用例 | 218 | 0 | 2 |

旧版的 33 项失败含 31 项行为断言和 2 项新增模板接口缺失。最后三组按测试标识去重后共通过 1,587 项。两个可选样本检查因无公开样本而跳过。MVP 示例的更正、引用、重复写入、擦除后未知和撤权后拒绝符合预期。未调用付费模型，未对 450 题留出集调参或计分。尚无真实误拒率、端到端准确率、费用与延迟结论。

复现时使用仓库根目录，安装开发依赖和 PostgreSQL 适配器，将 `AGENT_MEMORY_TEST_POSTGRES_DSN` 指向已启用 vector 的隔离测试库，并提供匹配的 pg_dump 和 psql。原提交复现仅复制下列两份测试，保留原运行时代码。以下核心命令已包含第一条 pytest 的 40 项。

```bash
python examples/v8_mvp.py
python -m pytest -q tests/test_v8_claim_source_value.py tests/test_v8_empty_lexical_query.py
python -m pytest -q tests/test_v8_*.py tests/test_architecture.py tests/test_registered_fact_lookup.py tests/test_bitemporal_claims.py tests/test_evidence_research*.py tests/test_source_bound_trajectory.py tests/test_trajectory_extraction.py tests/test_extraction_diagnostics.py tests/test_unified_memory.py tests/test_model_extraction.py tests/test_atom_extraction.py tests/test_lexical_analyzer.py tests/test_sqlite_lexical_index.py tests/test_lexical_retrieval.py tests/test_governed_recall_integration.py tests/test_semantic_reranker.py
python -m pytest -q tests/test_native_*.py tests/test_memory_block*.py tests/test_atom_admission.py tests/test_atom_edges.py tests/test_atom_temporal.py tests/test_temporal_precision.py tests/test_typed_retrieval_embeddings.py tests/test_scoped_lexical_plugin.py tests/test_unified_memory_benchmark_lifecycle.py tests/test_longmemeval_retrieval_diagnostics.py tests/test_retrieval_*.py tests/test_memory_retrieval_regression.py tests/test_adaptive_retrieval.py tests/test_packing_*.py tests/test_question_packing.py tests/test_evidence_coverage_packing.py tests/test_indexed_event_packing.py tests/test_lossless_packing_*.py
python -X warn_default_encoding -W error::EncodingWarning -W error::ResourceWarning -m pytest -q -rs experiments/public_longmemeval/tests
```

**回退与后续**　没有表结构或索引迁移。若发生退化，暂停受影响的自动写入、保留原文并回退本批代码，按来源版本核对受影响时段。不得将旧声明自动重新发布。下一批先核对范围、删除回执、幂等和重放，再用获授权的脱敏样本统计误接纳与误拒。

## 12 月 15 日追加复核 · 数值精度

[审查反例](https://github.com/agent-memory-lab/agent-memory/pull/59#issuecomment-7727839693)在提交 77678d11 的真实写入路径复现。下表中的原文十进制数与提议值不同。先转成二进制浮点数再序列化会把两者判成相等。

| 原始 JSON 数字 | 错误提议 |
| --- | --- |
| 9007199254740993.0 | 9007199254740992.0 |
| 1e-400 | 0.0 |
| 0.10000000000000001 | 0.1 |

引文 JSON、普通聊天模型返回及开启引文约束的离线抽取共用严格解码。在十进制域内比较原数字与写入浮点值的最短往返十进制表示。数值改变即拒绝该 JSON 对象。整数保持原类型，布尔值与数值不可互换。0.1、1e-1 和带冗余零的 2.50 仍可使用。这个约束能保护传入的 JSON 数字，不能恢复上游已经舍入的宿主原生浮点数。一个字段的有损数值会使本次对象无法作为有效绑定来源，可能增加误拒，需要另行统计。

两种聊天协议的 value 都要求字符串。JSON 数值不能冒充字段文本。数值置信度另行验证，避免 0.79999999999999999 在阈值判断前就变成 0.8。缺少精度的输出不会作为合规提议继续写入。实验协议由 quoted-claim-literal/2 变更为 /3，历史结果分列。

隔离 SQLite 和 PostgreSQL 回归中，补丁前以下 18 项为 11 失败、7 通过，修复后 18 项全部通过。三组错误提议均保留原始事件，旧状态和版本未变，重复请求幂等，下一次有效更正只增加一个版本。

```bash
python -m pytest -q tests/test_v8_claim_source_value.py tests/test_v8_chat_claims.py experiments/public_longmemeval/tests/test_runner.py -k "numeric_source or json_numeric or round_confidence or confidence_rounded"
```

## 12 月 15 日追加复核 · 直接历史查询

在提交 `71ef5f8b` 上，查询 `ねこ` 时，内核和 SQLite 仓储均返回空候选，但直接调用 PostgreSQL 仓储的 `search` 查询历史快照会返回无关的 Alice，得分 0.325。历史查询漏用了内核已有的无词项过滤。补上过滤后，显式空白浏览和查询 Alice 仍能返回 Alice。PostgreSQL 当前快照继续使用原生全文检索，注册事实读取、显式状态和交付复核的身份校验保持不变。

在 SQLite 和隔离 PostgreSQL 上，扩展直接读取断言后的 5 项用例从 4 过、1 失败恢复为全部通过。加上 PostgreSQL 原生词法检索的 6 项检查，以下命令共通过 11 项。

```bash
python -m pytest -q tests/test_v8_empty_lexical_query.py packages/postgres/tests/test_native_lexical_analyzer.py
```
