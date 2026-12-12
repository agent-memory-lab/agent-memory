# v8.0.0 实施计划

基线：`87154e98511c06a38b223b85f53365e6633f0983`。设计：[V8.0.0](../AGENT_MEMORY_DESIGN_V8.0.0.md)。阶段顺序以效果瓶颈为先，不以提交数量衡量。

| 阶段 | 最小交付 | 入口及退出条件 |
| --- | --- | --- |
| P0 | 恢复冻结公开 dev、现有 checkpoint、精确源码与独立云；核实预算账本 | 先验证数据、源码、候选/控制身份；不读取 holdout 进行优化 |
| P1 | 已准备的 anchored portfolio + acceptance overlay，evaluator-only oracle | 保持 Top60 / 2048 / 10；先 gate 后 score；full ≥82.9242%、recall ≥92.6515%、all-full ≥70.4545%、超同机 BM25；成本与退化核查 |
| P2 | Budget-aware EvidenceResearchLoop | 本次研究代码已提供；真实 SQLite/guard、默认兼容、超限/撤权/擦除/恢复；与 P1 分开做同机配对 |
| P3 | Query Compiler、四时态、本体消歧和需求间关系 | 先验证真实 multi-session / temporal 失败归因，再最小新增 typed contract；不得模型自签 |
| P4 | 证据充分性和可控补查/停止 | 测支持与冲突、证据遗漏、拒答、真实 QA、调用、实际 token、成本和 P95 |
| P5 | 长期问题与 V7 Continuous Knowledge | 原文/事实/证书/依赖闭合，验证 delta、proof-only、撤权擦除、恢复及并发迟到发布 |
| P6 | 端到端质量、成本 Pareto 与独立留出 | LongMemEval/LoCoMo ≥97%，BEAM 1M/10M ≥60%；同协议 BM25/Hindsight/Mem0/Graphiti/最强可比系统，真实资源计量 |
| P7 | 可选离线 SFT / GRPO 与策略回放 | 独立训练集；冻结策略后留出验收；不可替代宿主预算与治理 |

每阶段需要记录代码 SHA、数据 revision、原始指标、seed、模型/分词器、复现命令和实际证据。拒绝质量回退；没有数据或执行授权时记录阻塞，不重复代理调参。若 P1 未通过，依据真实预算可行性及失败证据再选择合法片段或多需求组合，不盲目叠加 P2。PG 模型/内容隔离与事务发布 fence 单独验收，不能污染固定池实验。
