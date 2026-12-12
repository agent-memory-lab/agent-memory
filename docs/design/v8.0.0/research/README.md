# V8 Research Archive / 最新研究索引（2026-12-12）

**状态：RESEARCH_ONLY。** 本分支以 V8 Draft PR #49 的确切提交 `db7ea6f5eeb4329ae65333cc1474fc37f0abdc10` 为父提交；生产 main 基线 `87154e98511c06a38b223b85f53365e6633f0983`。本归档不修改生产源码、默认开关、工作流或正式版本；不会把研究后像自动应用到运行时。

## 阅读入口

- [V8.0.0 架构设计](../../AGENT_MEMORY_DESIGN_V8.0.0.md)、[实施计划](../plan.md)、[任务与验收](../task.md)
- [研究总账：真实结果、负结果、待验证假设和下一动作](RESEARCH_STATUS.md)
- [完整研究归档目录与原始 SHA-256](ARCHIVE_CATALOG.json)
- [首轮预算研究原始 manifest](../wave-budget-research.json)、[原始 13 项测试日志](../wave-budget-tests.txt)
- [准入修复 patch](wave-admission/wave_admission.patch)、[完整逐场景结果](wave-admission/result.json)、[实际研究脚本](wave-admission/probe.py)、[日志](wave-admission/tests.txt)
- [无进展恢复 patch](wave-recovery/wave_recovery.patch)、[完整逐场景结果](wave-recovery/result.json)、[实际研究脚本](wave-recovery/build_and_test.py)、[日志](wave-recovery/tests.txt)
- [归档复现入口](reproduce_wave.py)、[本轮真实复现日志](reproduction_verification.txt)

## 最新架构

```mermaid
flowchart TD
    Q[QueryContract / 四时态及实体约束] --> A[Wave Admission Controller]
    A -->|资源不足| L[Legacy full first retrieval]
    A -->|可满足最低预算| W[Budgeted waves]
    W --> E[Accumulate unique evidence]
    E --> N{New evidence?}
    N -->|yes| S[Assess coverage and sufficiency]
    N -->|no| R{One-shot fact recovery allowed?}
    R -->|yes| F[Original query with original cap]
    F --> E
    R -->|no| P[Partial / stop]
    S -->|legal gaps and remaining budget| W
    S -->|supported answer| G[Final Delivery Guard]
    L --> G
    G --> O[Answer / evidence references]
```

以上是已研究的有界波次机制；Evidence Portfolio、Query Compiler、长期知识维护和 Learned Policy 的目标架构见正式设计。波次修复未成为默认策略，尚未完成真实数据库集成及真实 QA 验收。Portfolio 固定候选池试验必须独立于波次试验。

## 复现

在已授权的独立临时云工作区、完整检出本研究分支后执行：

```bash
cd docs/design/v8.0.0/research
python reproduce_wave.py
```

入口先校验 12 份固定源码/补丁/结果文件的 SHA-256；再运行真实 Python 源码的确定性替身测试。所有输入与输出在临时目录，归档原始记录不被覆盖。该入口实际已运行并复现：13/13 原始合同测试、5 组配对 + 96 条准入条件、11 组配对 + 120 条恢复条件。原始脚本保留；恢复脚本仅在临时副本中适配输入文件布局，重建输入 ZIP 的 SHA 与历史 ZIP 不同，此一字段不参与结果比较。所有逐场景指标一致，两个 overlay 和后像字节一致。没有模型 API、真实数据库或公共 QA 调用。

## 完整原始归档（16 个 ZIP）

**13 个研究包原始二进制全部保留**，另附 3 个原始 checkpoint / 历史评测归档。每个 ZIP 的 Git blob SHA 与原始文件一致，原始 ZIP 校验通过。可直接下载，不需要从聊天历史恢复。详见 [完整归档](ARCHIVE_CATALOG.json)、[SHA-256 校验清单](ARCHIVE_SHA256SUMS) 和 [研究包目录](archives/)。

| 研究阶段 | 原始包（包含源码、测试、结果与复现说明） |
| --- | --- |
| V8 初始波次 | [budgeted research](archives/agent_memory_v8_budgeted_research_20261212.zip) |
| V8 最低预算准入 | [wave admission](archives/agent_memory_v8_wave_admission_20261212.zip) |
| V8 无进展恢复 | [wave recovery](archives/agent_memory_v8_wave_recovery_20261212.zip) |
| 预算可行性及候选诊断 | [budget bounds](archives/agent_memory_budget_bounds_20261211.zip)、[rank frontier](archives/agent_memory_rank_frontier_20261211.zip) |
| 历史组合回放 | [rank utility](archives/agent_memory_rank_utility_20261211.zip)、[quality bounds](archives/agent_memory_portfolio_quality_bounds_20261211.zip) |
| Evidence Portfolio | [旧无 anchor 研究](archives/agent_memory_rank_portfolio_20261211.zip)、[最新 anchored](archives/agent_memory_rank_portfolio_anchored_20261211.zip)、[验收门控完整包（优先复用）](archives/agent_memory_portfolio_acceptance_gate_20261211.zip) |
| PgVector 内容绑定/发布准入 | [content binding](archives/agent_memory_pgvector_content_binding_20261212.zip)、[publication gate](archives/agent_memory_pgvector_publication_gate_20261212.zip) |
| 双后端真实 CI 审计 | [weekly evidence](archives/agent_memory_weekly_evidence_20261211.zip) |
| 历史证据原件 | [resume checkpoint](archives/agent_memory_resume_checkpoint_20261211.zip)、[atomic #45](archives/github-actions-artifact-16478881508.zip)、[aligned #46](archives/github-actions-artifact-16480484546.zip) |

## 关键源码在线浏览

- [V8 初始 wave-budget](wave-budget/)、[admission](wave-admission/)、[recovery](wave-recovery/)；原始测试入口、结果和研究 patch 保留。
- [Anchored Portfolio](portfolio-anchored/)、[Acceptance Gate](portfolio-gate/)、[质量边界](portfolio-quality-bounds/)。
- [PG 内容绑定](pgvector-content-binding/)、[PG 发布准入](pgvector-publication/)。
- [周报与真实 CI 审计](weekly-evidence/)、[历史归因和统计脚本](archives/)。

完整源码与嵌套输入以对应的原始 ZIP 为准；某些浏览目录只提取了重要文件，完整独立测试应解压 ZIP 后按原 README 操作。研究代码不被自动加载或部署。原始研究文件中记录的“未上传 GitHub”等陈述是该次历史实验当时的状态，不能解读为本次归档没有上传。

校验原始归档（在此目录）：

```bash
sha256sum -c ARCHIVE_SHA256SUMS
python reproduce_wave.py
```

数据、治理、成本和质量边界保持不变：不上传固定原始语料、holdout 内容、凭据或私有实时账本；无新增真实 QA 或 SOTA 结论。今后更新此研究档案仍须遵守用户授权范围。
