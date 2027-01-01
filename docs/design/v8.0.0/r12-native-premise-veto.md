# R12 原生前提复核最小接入（待验收）

2026-12-30，基于 dev/v8 R11 `4d2903f4` 的独立小批次，避免把 #82 实验分支的大量诊断改动一次性合入生产。历史 [R10k 真实配对QA](https://github.com/agent-memory-lab/agent-memory/actions/runs/52684246479) 标注齐全 28→31/44，但 strict 18→16/50、有据 11→11/44；14 道两臂标注齐全仍答错。原始回答无法从历史 artifact 恢复，不能断言具体跨主体/时间根因。

## 接入

`EvidenceResearchLoop(..., premise_verifier=adapter)` 与 `sqlite_research(..., premise_verifier=adapter)` 显式选择，默认关闭。不更换检索、存储、来源授权、Reader、输出格式或生产默认。复用现有 CallAllowance、ReaderAssessment、EvidenceUse、EvidenceGap 和最终全读集校验。独立可信宿主适配器获得当前 contract、原 ReaderAssessment、同一有序完整 records 和 allowance，返回 PremiseReview。每个宿主前提恰好一条 supported/missing/conflict/refuted/unknown，supported/conflict/refuted 必须带当前读集见证。摘要绑定合同、Reader 原始提议与完整有序记录；拒绝未见来源或不完整审查。它不是语义正确性或独立模型身份的证明。

模型独立复核只能否决：复核标为 supported 且引用集合与 Reader 完全相同时才保留该前提。不得新增支持、替换引用、修改答案或将错误拒答提升为答案。缺失/冲突/未知和不一致支持交回原有缺口检索；原始读集终验仍必须通过。即使复核认为已有证据，Reader 未提议时只记录 unconfirmed，不在本批自动复答。额外输入守卫及模型调用计入同一预算；超限不降级成未经复核的交付。当前只支持原生受保护的开放事实/时间查询，不启用图证明、身份审查、封闭枚举、注册视图或波次预留组合。不能将 `entailment_verified` 置真。

## 验收和回退

新增 SQLite 实际存取合同回归覆盖四状态、错误/陈旧摘要、未见来源、预算、禁止提升及复核期间删除。待执行完整 CI、PostgreSQL 独立真库、模型适配器校准及同预算强原文RAG/等调用复答/固定补查/缺口补查的真实50题对照；450留出不预测、不评分，不新增付费调用。不用合成回归证明QA收益。下一批验证跨主体、时态、版本、反证及原 Reader 无效/拒答的诊断；必须保留 finish_reason 及受控可人工复核的证据，独立裁判校准。阶段01/03/04原验收不变，学习保持关闭。回退只移除显式参数或还原本小批次。


### 独立模型传输入口（本轮新增，待新 SHA CI）

上一头 dd9b9881 的 [CI 52735284715](https://github.com/agent-memory-lab/agent-memory/actions/runs/52735284715) 两个未启动 macOS 作业分别有限重试后 24/24，容器 2/2。该结果不继承给后续提交。新增 `BoundedJsonPremiseVerifier` 复用既有 `ResearchModelReply`，真实模型由宿主授权 transport 注入；必须提供完整原生模板的分词计数器、真实输入输出回执以及 stop 完成原因。对完整原提议、宿主前提与全读集单次独立审查，拒绝无效结构、重复/遗漏前提、未见来源、截断、回执不一致或输入预算超限，不自动重试。旧 Reader 的可选 finish_reason 默认兼容。失败回执由宿主独立账本保留，现有运行时对异常调用仍报告未知用量；不把此计数器合同等同真实模型计量或语义校准。新增9个受控传输/原生 SQLite 测试实例，待云端CI，不新增付费调用或留出集评测。

源树核对发现 PostgreSQL 有原生 repeatable-read delivery guard，但尚无与 SQLiteResearchBackend 对等的原生 EvidenceResearchLoop 宿主；不能通过循环调用多个独立事务的 guard 假装一次完整读集终验。PG 专项需共享同一快照并绑定发生时刻、范围及来源版本，先验再接入。当前 `no_new_evidence` 仍会在不同路线前提前停止；复核否决不等同复答恢复。优先真实模型前提判断校准及同预算 QA 后再决定引入新的恢复路径。


### Reader 严格回执契约（2026-12-30 22:56 CST，待新 SHA CI）

上一头 be31c6bf 的 [CI 52754637791](https://github.com/agent-memory-lab/agent-memory/actions/runs/52754637791) 已恢复 SQLite macOS 初始化，21/24 成功、其余3项 macOS 未启动即取消且日志404；容器2/2。旧结果不继承。R10k 历史100逻辑输出中9无效、6个不同 prompt 的无效输出同摘要且达到64输出上限，原文及 finish_reason 不可用，不能判定截断根因。本批 `BoundedJsonResearchReader(strict_receipts=True, count_prompt_tokens=..., receipt_observer=...)` 显式选择完整模板计数、实际输入一致、正输出计量、stop 完成状态。可信同步 observer 仅接收 call_id、输入输出数、finish_reason，收到 typed reply 后先登记再验格式；不记录文本、不重试、不把回执不一致算作成功。异常调用仍保留原 reservation 和 unknown usage；真实货币账本由宿主核对。默认兼容。新增10项受控 transport/SQLite 回归，待云端CI，不证明真实模型能力或QA收益。下一批优先完整同预算模型校准及真实QA，保持450留出和学习关闭。

### 2027-01-01 原生多前提问答与配对验收

在已初始化的 SQLite AgentMemory 上显式调用 `agent_memory.retrieval.reviewed_qa.answer_reviewed_question`。传入原作用域的 MemoryQuery、两条单调用 transport、完整模型模板分词函数、同步回执观察器及 ResearchLimits。两次派发可复用相同权重，宿主负责授权、超时和实际账本。已注册问题和自定义流水线继续走配置入口。未改变默认 recall。移除显式调用即可回退。

1. 分解器读取原问题。中英文显式并列问句拆成独立检索项，保护引号和括号，完整保留问题及限定条件。隐含指代、多跳依赖和事实真伪仍需检验。超限不截断前提。
2. 每轮全读集复核区分明确反驳、冲突、缺失、未知和一致支持。额外未引用材料不能补足错误引文。按反驳和冲突优先补查，包括 Reader 未列出的缺口。若剩余调用不足以再读、复核和终验，提前停止。输入长度、超时与最终交付另有运行时约束。解析错误也保留已收到的用量。
3. 精确天数请求由宿主传入与问题及限额一致的 DayJoinResolver。DateWitness.bind_relative 使用原文位置和经确认的 ReviewedLocalDay，可与原有 ISO 见证混用。支持今天、昨天及正整数天前的受限中英文写法。来源、时区、本地日、实际事件与计划的区别须独立核对。未绑定的已识别天数请求拒绝进入自由回答。禁止对日期词命中率作语义推断。
4. 两个 SQLite 连接模拟阅读和复核中的更正及擦除。旧内容不能进入下一模型或最终交付。对应测试和受控回调覆盖漏拆、首轮缺证、二轮补查、错误引用、错误日期、预算停止和异常回执。宿主见证支持的闰日跨度由日期算子重算。

Python 3.13 本地回归 281 通过，1 个依赖真实 PostgreSQL DSN 的测试跳过。复现命令如下。

```bash
PYTHONPATH=src:tests:packages/postgres/src python -m pytest -q -rs tests/test_architecture.py tests/test_v8_reviewed_qa.py tests/test_evidence_research*.py tests/test_v8_review_freshness.py tests/test_v8_temporal_join*.py tests/test_v8_verified_days.py tests/test_v8_identity_join*.py tests/test_v8_reviewed_relative_day.py experiments/public_longmemeval/tests/test_v8_paired_acceptance.py
```

一次性标准公开 Linux 检查仅使用固定 Qwen3.5-9B Q4、三道自造题和临时 SQLite。直答和复核共享逐 token 核对过的 Reader 输出，分别记录实际派发与复用。复核最多多一次派发。仅汇总链路及格式表现。结果待 Actions，不能比较强 RAG 或宣称效果领先。

配对工具 `python -m experiments.public_longmemeval.v8_paired_acceptance contract.json rag.json candidate.json --contract-sha256 DIGEST` 读取受信环境导出的脱敏回执。参见同名单测的协议样例。封存数据、模型、模板、裁判、环境、候选策略、对话分组和预算。规划、检索模型、Reader、后置核验均计费。拒绝同输入漂移、漏题、超支和未决裁判。严格正确率含拒答，有据正确率限可答题且同时满足正确、整包及引文支持。按对话配对重采样一万次。工具只给诊断，不能证明裁判校准或调用无遗漏。待私有盲预测留存、独立复核及真实成本核对后，按 50 题开发集同条件比较强原文混合检索重排、固定补查、复答和主动补查，450 题继续隔离。

### 2027-01-01 补齐问题边界和开发集盲诊断

前置代码 ecf72050 在真实 SQLite 上的受控回归复现了两类错误。中文多问加上礼貌前缀、改用顿号或句号时可能退化成单一事实。部分中英文时长问法绕过宿主复算，混合问题也可能仅返回天数。本次保留前缀，补充显式并列和共享问词，拒绝将识别到的时长请求交给自由文本回答。遇到同时要求人物等其他答案的日期问题，要求更完整的显式合同。运行时仍需独立判断每项答案。两个模型同时误信同一引文时，结构检查无法取代语义校准。

同步 903f3a8a 后，本地执行上列完整命令并加入 tests/test_v8_{independent_census_receipt,census_handoff,census_roles,mvp}.py，363 项通过，20 项需配置 PostgreSQL DSN，另有开发集问题投影与路由三项通过。前置[真实模型链路](https://github.com/agent-memory-lab/agent-memory/actions/runs/53106606713)单列，不沿用为新版本 CI。

开发集一次性预检使用现有官方单文件 SHA、字节数和固定划分。通过 ID 白名单仅解码 50 个开发问题，跳过答案和历史字段。按 1024 和 2048 分组统计前后路由、需求数与空证据输入 UTF-8 字节。结果仅说明规则触发情况，不计作语义分解正确率、实际 Token 数或 QA。默认检索及正式验收保持不变。

### 单一事实问题的可选规划

[开发题路由预检](https://github.com/agent-memory-lab/agent-memory/actions/runs/53107494515/job/164453818325) 于 cbded3c3 完成。50 题原合同为单项 47、显式两端 3。新路径单项 43、两端 1、要求宿主日期合同 6。两个预算下均无题触发显式并列拆分，未做生成或正确性判分。这一结果不能说明 43 题确实只需一个事实。

[前置 Qwen3.5-9B 真实链路](https://github.com/agent-memory-lab/agent-memory/actions/runs/53106606713/job/164451099362) 在 ecf72050 用三个合成场景测试直接回答和增加一次复核。两路均答对两道城市题，证据不足的一题均未交付，6 次物理调用、3 次复用、合计 4459 输入和 544 输出 Token，生成耗时合计 255501 ms。只验证线路，未显示正确率收益。

因此给 answer_reviewed_question 增加显式 planner_transport。只对单一开放事实合同调用一次，仅接收原问题。可提出最多四个限定角色和问题原文子串，包括原值、现值、生效条件、操作数与例外等。原问题仍是必须获支持的独立需求。模型不能更改检索路径、身份、时间坐标或授权。格式、回执、重复值、非原文与注册路由不符均停止，终验和计量沿用同一个会话。未启用时保持兼容。回退可移除该参数。

新增真实 SQLite 受控测试覆盖首轮仅有一项、按缺口取回第二条、三次初始模型调用加两次复核轮调用、非法提议与零派发预算。下一次固定模型检查改用两道全量原文数值题，分别涉及更正与计划/实际。每臂每题最多三次派发、每次完整输入 2048 和输出 384，禁止重复生成相同输入。必须核对两路同序、完整原文。输出仅汇总，另列正确且引用两源。该计数不能替代独立语义评分。无公开基准分数、无付费 API，不动留出集。正式效果要求不变。

### 同池原文 RAG 实验入口

在没有生产访问权限的公开基准投影上，两路共享冻结的原文及排序。入口是 `experiments/public_longmemeval/v8_ranked_pair.py`。只处理固定开发 ID 或合成回归，先验证无标签字段和会话截止时间，保留说话人和来源轮次。宿主提供 #82 的 E5Ranker 和 CrossEncoderRanker 或兼容回调。BM25、E5 各最多 64 个候选，按 1/(60+名次) 融合后取前 64，BGE 必须返回同一集合的完整排列。禁止用旧 Reader 的序号或旧包替代新模板的输入。公开投影不能替代生产存储和授权。

1. 同步调用 `freeze(query, record, dense=e5, rerank=bge, count=counter, limits=limits, budget=2048, first_cap=2048)`。在事件循环外执行排序。采用完整原生 Reader 输入计数试装原文。冻结原文、时刻、顺序、合同和首包摘要，同时保存外部排序器累计用量的前后差。共享的召回和重排开销须向两路分别计入。
2. 调用 `await run_pair(frozen, read=reader, plan=planner, review=verifier, count=counter, observe=meter)`。默认同包对比，使用相同原生 Reader 和限额。若开启 active，补查只在同一候选池内追加未读原文，单列首包较小的消融，并始终提供完整预算强基线。双臂独立计逻辑用量。空包和不能绑定的日期交还显式未交付，保留在分母。模型回执、费用和全程时延由宿主另存。
3. Arm.citations 仅含最后一轮实际引用的需求、原文 ID 和版本绑定键。候选还要与最后一轮独立复核同意的键完全匹配。整包、引文和答案送不同的独立判定视图。判分前只能在受控环境保留私有结果。工具不签发语义结论，非正式验收。

本地 24 项通过，含 4 项排序实验控制、7 项配对计量、3 项路由及 10 项原生 QA。另用 #82 dbb55c86 两个真实排序器类接入受控编码器完成组合测试，编码器和交叉打分器分开计量。未运行真实 E5/BGE 权重的新 50 题问答。复现时执行下列命令。

```bash
PYTHONPATH=src python -m pytest -q experiments/public_longmemeval/tests/test_v8_{ranked_pair,paired_acceptance,decomposition_probe}.py tests/test_v8_reviewed_qa.py
```

### 2027-01-01 两源控制的真实退化和紧凑引用实验

[489f0793 实测](https://github.com/agent-memory-lab/agent-memory/actions/runs/53107994880/job/164455383173) 使用固定 Qwen3.5-9B Q4。两题均确认两路收到相同完整原文。直答正确且引用两源 2/2，规划复核 1/2，净退化一题。规划两次，其中一次有额外前提。仅一次到达复核，另一次回调失败、有一次未知计量。6 次物理生成、1 次共享，输入 4553、输出 971，生成合计 318085 ms。旧检查允许一次复核成功即通过，绿色状态不能证明逐题流程完整。旧日志没有分阶段完成原因，无法将失败确定归因为长度或键抄写。

新控制保持相同输入、权重与两路上限，显式启用 compact_references。每次模型请求仅使用 e1、e2 等局部引用，模型返回后立即按相同请求的有序记录解析回完整键。审查、版本绑定、终验仍使用完整键，拒绝未见或非规范别名。未改默认。增加按阶段的失败、上限命中、非完整输出、原始回执和逻辑计量，要求两题均完成复核且两路均无回调失败。实际结果待新运行，保留两题分母和错误，不自动重试。两题的引用检查无法替代独立语义裁判或 50 题对照。受控回归 54 项通过。

### 2027-01-01 · 紧凑引用对照与失败分型

[36783f40 两源对照](https://github.com/agent-memory-lab/agent-memory/actions/runs/53109205768/job/164459127904) 真实运行结束。结果仍为直答准确且引用两源 2/2、规划复核 1/2。两次规划没有生成额外需求，两次 Reader 均复用同包回复，两次复核均有物理回执，只有一次通过复核接口。另一次在 premise_review 回调失败，新工作流依约报错。各阶段未触及输出上限，完整性标志均正常。日志不足以区分格式、字段、状态和见证错误，不能假定已定位具体原因，更不能把拒绝当成正确拒答。

6 次物理派发、8 条逻辑回执。输入和输出共 3967 + 254，前置实验 4553 + 971。规划结果和物理复用次数也不同，禁止归因于短键或声称成本稳定降低。本次直答逻辑计量 1698 + 133，规划复核按包括失败在内的原始回执计 3967 + 254。前者每题一次、后者每题三次，同为上限三次。这里没有真实开发集的强 RAG 优劣结论。

工作头 36783f40 扩展回归 803 项通过，115 项需要实际 PostgreSQL 环境。独立接续 0b66fb34 修复 freeze、主动补查、repack、Reader 及复核之间的短引用输入计量差异，含原生入口的 27 项受控回归通过。未把接续提交计入前置 CI。

本批为后续诊断增加封闭枚举 review_rejection，按调用 ID 对齐失败与回执。区分 JSON、字段、前提、引文、状态/见证、输入限额、回执/输出和其他适配器异常。不得记录模型文本、异常内容、未审查引文或私有数据。不增加重试，不改变失败交付、已知计量或未知用量标志。前置运行没有这些字段。下一轮先校验独立复核的结构化输出、空规划与错误拒答，保留同一道原题及反证负对照，不通过单纯重跑旧模型修复失败。

接续验证使用 Python 3.13，运行下列用例共 191 通过、1 项需 PostgreSQL DSN。

```bash
PYTHONPATH=src:tests:packages/postgres/src python -m pytest -q tests/test_v8_reviewed_qa.py tests/test_v8_review_freshness.py tests/test_evidence_research*.py tests/test_architecture.py experiments/public_longmemeval/tests/test_v8_{ranked_pair,paired_acceptance,decomposition_probe}.py
```
