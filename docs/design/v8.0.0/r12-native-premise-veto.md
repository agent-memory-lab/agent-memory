# R12 原生前提复核最小接入（待验收）

2026-12-30，基于 dev/v8 R11 `4d2903f4` 的独立小批次，避免把 #82 实验分支的大量诊断改动一次性合入生产。历史 [R10k 真实配对QA](https://github.com/agent-memory-lab/agent-memory/actions/runs/52684246479) 标注齐全 28→31/44，但 strict 18→16/50、有据 11→11/44；14 道两臂标注齐全仍答错。原始回答无法从历史 artifact 恢复，不能断言具体跨主体/时间根因。

## 接入

`EvidenceResearchLoop(..., premise_verifier=adapter)` 与 `sqlite_research(..., premise_verifier=adapter)` 显式选择，默认关闭。不更换检索、存储、来源授权、Reader、输出格式或生产默认。复用现有 CallAllowance、ReaderAssessment、EvidenceUse、EvidenceGap 和最终全读集校验。独立可信宿主适配器获得当前 contract、原 ReaderAssessment、同一有序完整 records 和 allowance，返回 PremiseReview。每个宿主前提恰好一条 supported/missing/conflict/unknown，supported/conflict 必须带当前读集见证。摘要绑定合同、Reader 原始提议与完整有序记录；拒绝未见来源或不完整审查。它不是语义正确性或独立模型身份的证明。

模型独立复核只能否决：保留原 Reader 的全部引用且复核确认才保留该前提。不得新增支持、替换引用、修改答案或将错误拒答提升为答案。缺失/冲突/未知和不一致支持交回原有缺口检索；原始读集终验仍必须通过。即使复核认为已有证据，Reader 未提议时只记录 unconfirmed，不在本批自动复答。额外输入守卫及模型调用计入同一预算；超限不降级成未经复核的交付。当前只支持原生受保护的开放事实/时间查询，不启用图证明、身份审查、封闭枚举、注册视图或波次预留组合。不能将 `entailment_verified` 置真。

## 验收和回退

新增 SQLite 实际存取合同回归覆盖四状态、错误/陈旧摘要、未见来源、预算、禁止提升及复核期间删除。待执行完整 CI、PostgreSQL 独立真库、模型适配器校准及同预算强原文RAG/等调用复答/固定补查/缺口补查的真实50题对照；450留出不预测、不评分，不新增付费调用。不用合成回归证明QA收益。下一批验证跨主体、时态、版本、反证及原 Reader 无效/拒答的诊断；必须保留 finish_reason 及受控可人工复核的证据，独立裁判校准。阶段01/03/04原验收不变，学习保持关闭。回退只移除显式参数或还原本小批次。


### 独立模型传输入口（本轮新增，待新 SHA CI）

上一头 dd9b9881 的 [CI 52735284715](https://github.com/agent-memory-lab/agent-memory/actions/runs/52735284715) 两个未启动 macOS 作业分别有限重试后 24/24，容器 2/2。该结果不继承给后续提交。新增 `BoundedJsonPremiseVerifier` 复用既有 `ResearchModelReply`，真实模型由宿主授权 transport 注入；必须提供完整原生模板的分词计数器、真实输入输出回执以及 stop 完成原因。对完整原提议、宿主前提与全读集单次独立审查，拒绝无效结构、重复/遗漏前提、未见来源、截断、回执不一致或输入预算超限，不自动重试。旧 Reader 的可选 finish_reason 默认兼容。失败回执由宿主独立账本保留，现有运行时对异常调用仍报告未知用量；不把此计数器合同等同真实模型计量或语义校准。新增9个受控传输/原生 SQLite 测试实例，待云端CI，不新增付费调用或留出集评测。

源树核对发现 PostgreSQL 有原生 repeatable-read delivery guard，但尚无与 SQLiteResearchBackend 对等的原生 EvidenceResearchLoop 宿主；不能通过循环调用多个独立事务的 guard 假装一次完整读集终验。PG 专项需共享同一快照并绑定发生时刻、范围及来源版本，先验再接入。当前 `no_new_evidence` 仍会在不同路线前提前停止；复核否决不等同复答恢复。优先真实模型前提判断校准及同预算 QA 后再决定引入新的恢复路径。


### Reader 严格回执契约（2026-12-30 22:56 CST，待新 SHA CI）

上一头 be31c6bf 的 [CI 52754637791](https://github.com/agent-memory-lab/agent-memory/actions/runs/52754637791) 已恢复 SQLite macOS 初始化，21/24 成功、其余3项 macOS 未启动即取消且日志404；容器2/2。旧结果不继承。R10k 历史100逻辑输出中9无效、6个不同 prompt 的无效输出同摘要且达到64输出上限，原文及 finish_reason 不可用，不能判定截断根因。本批 `BoundedJsonResearchReader(strict_receipts=True, count_prompt_tokens=..., receipt_observer=...)` 显式选择完整模板计数、实际输入一致、正输出计量、stop 完成状态。可信同步 observer 仅接收 call_id、输入输出数、finish_reason，收到 typed reply 后先登记再验格式；不记录文本、不重试、不把回执不一致算作成功。异常调用仍保留原 reservation 和 unknown usage；真实货币账本由宿主核对。默认兼容。新增10项受控 transport/SQLite 回归，待云端CI，不证明真实模型能力或QA收益。下一批优先完整同预算模型校准及真实QA，保持450留出和学习关闭。
