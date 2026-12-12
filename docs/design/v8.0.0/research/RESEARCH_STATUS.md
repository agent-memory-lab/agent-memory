# V8 SOTA 研究总账 / 2026-12-12

## 0. 研究规则与真实状态

- 生产基线 main `87154e98511c06a38b223b85f53365e6633f0983`；[CI #226](https://github.com/agent-memory-lab/agent-memory/actions/runs/48732560807) 历史 24/24 成功。
- V8 [Draft PR #49](https://github.com/agent-memory-lab/agent-memory/pull/49)，head `db7ea6f5eeb4329ae65333cc1474fc37f0abdc10`，未合并。本归档开始读取时 [CI](https://github.com/agent-memory-lab/agent-memory/actions/runs/48959337407) 22/24 success、core/postgres-live in progress；[Container](https://github.com/agent-memory-lab/agent-memory/actions/runs/48959337408) 两架构 success、发布项跳过。状态为时间点快照，并非对本研究后像的 CI。
- 原始数据 LongMemEval-S cleaned revision `98d7416c24c778c2fee6e6f3006e7a073259d48f`，277383467 bytes，SHA-256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`；50 dev / 450 holdout，44 scored、6 abstention、79 labelled turns。冻结 512 窗口 / 2048 估算内容 tokens / 10 items。
- 真实原始数据和授权联网执行环境未恢复，实时付费账本未核实。新真实 QA / recall / full-turn / P50 / P95 均 null。仅研究归档发布得到用户授权；非持续自动写入、PR 合并或付费授权。
- 最终门槛 LongMemEval、LoCoMo QA 各 >=97%，BEAM 1M、10M 各 >=60%；同协议超过 BM25，对 Hindsight、Mem0、Graphiti、最新最强可比系统达到 SOTA 或可信 Pareto，真实治理回归和成本/P95/鲁棒性缺一不可。历史检索覆盖不是 QA。

## 1. 已执行真实开发集检索与拒绝方案

| 机制 | Session macro recall@10 | Full-turn macro | All-full | Query P95 ms | 结论 |
| --- | ---: | ---: | ---: | ---: | --- |
| Raw BM25 (#43) | 88.1061% | 75.0000% | 63.6364% | 49.214 | 初始基线 |
| Raw RRF (#43) | 89.0909% | 69.3939% | 61.3636% | 1255.395 | 关键正文损失 |
| Raw v5 packing (#44) | 91.7424% | 63.0303% | 50.0000% | 458.124 | 拒绝 |
| Raw v2 atomic (#45) | 86.8182% | 65.2273% | 56.8182% | 59.898 | 拒绝 |
| Aligned BM25 (#46) | 94.9242% | 81.0606% | 70.4545% | 33.641 | 同条件领先 |
| Aligned RRF (#46) | 92.6515% | 79.9242% | 70.4545% | 645.945 | 相对 raw +10.5303pp |
| Aligned BM25 (#48 同机) | 94.9242% | 81.0606% | 70.4545% | 40.910 | 复现 |
| Aligned RRF (#48 同机) | 92.6515% | 79.9242% | 70.4545% | 793.359 | 复现 |
| Aligned E5 rank-only (#48) | 94.9242% | 77.6515% | 70.4545% | 11238.266 | 拒绝 |

各 run 的 P95 不能跨机器直接做速度归因。E5 P50 9834.552ms、371 CPU forwards、906944 nonpad / 1391506 padded tokens、426.32 encoder seconds；本地模型调用非零，付费 API 为零。Raw v5、atomic、E5 均未合并。Turn-aligned 是评测表示 opt-in，不是生产默认更改。真实 artifact：

- [Raw #43](https://github.com/agent-memory-lab/agent-memory/actions/runs/48676691161/artifacts/16470047994) SHA a0c1297d2af8c5465490b930f870644cd270cdc7a5c478c9c7cc905f59caee54
- [Packing #44](https://github.com/agent-memory-lab/agent-memory/actions/runs/48685630741/artifacts/16473529712) SHA 6f0831d650b3369f425177f62f5728de2a9c9815a19c2b5195bfbe292b7c3027
- [Atomic #45](https://github.com/agent-memory-lab/agent-memory/actions/runs/48694533302/artifacts/16478881508) SHA ed1c1314462a8d23db6c05f568ae6a7a5142a234bf5810fc4791ef2598e52eb1
- [Aligned #46](https://github.com/agent-memory-lab/agent-memory/actions/runs/48702369968/artifacts/16480484546) SHA 12fd510abf86380e097dbdb9bb5d3c1048961596f3a3696dd2feb7a64a4651a1
- [Candidate #47](https://github.com/agent-memory-lab/agent-memory/actions/runs/48724591706/artifacts/16491939242) SHA c30fd64b2d47c1935e1581883f3f4855d84e59e6b2b84d9bcf36bd8c9281411f；rankings bca4f2e0d3750a521bfe1fd5a8b47ebc5c3182c800ad5868868a6f87179d684e
- [E5 #48](https://github.com/agent-memory-lab/agent-memory/actions/runs/48740835862/artifacts/16500620406) SHA 1681b23f16a35ff22f8d22311847e0ee6f2f836c05c03621c98608f2dadb829a；rankings ae5b15f51125477c5d23b06abab84d1b8b8e5270eafcf17cbf5f6094778cd7a1
- [Real dual-backend CI](https://github.com/agent-memory-lab/agent-memory/actions/runs/48732560807/artifacts/16497724951) SHA 107d9cb75c38b80f3da643432944e3759c964760a09078167c6151fb18f93cb1；8262 instances, 8261 pass / 1 expected skip，真实升级/回退 2/2。不是 V8 后像测试。

## 2. 真实失败归因与 Portfolio

候选与 RRF 后 exact full 78/79（99.5455% case macro）；最终 58 full / 2 partial / 19 zero。21 未完整证据中 20 已在候选完整存在，multi-session 10、temporal 7、preference 2、update 1 为候选后损失。13/44 未完整题均消耗 >=99% 的 2048 估算内容 token，仅 2 题触及 item cap；至少 5/13 已有相同预算、候选范围内全部标签交付见证，2 题为完整窗口见证，不证明余下 8 题不可行或可行。

历史回放与数学诊断：
- Jaccard 小于 0.5 才切 E5 的门控 full 75.7576%，拒绝；不要扫阈值。
- 固定 rank-discounted utility 历史 bundle 选择 83.3333% full、94.9242% session recall、75% all-full，2 胜 / 0 负 / 42 平，探索性 bootstrap [0,+9.09]pp，sign p=.5；历史 BM25 全池产生的方案不保证候选内重新生成，非部署分数。
- 历史可行见证按 RRF rank 前缀 top10/20/40/60 的 full 下界 53.4091/82.9545/88.6364/89.7727%；不是系统运行或 QA。保留 top60，不能为提速盲截 top10。
- Whole-window utility 的保守/乐观成本几何分析无法判断真实质量；无 anchor 的严格 U gate 逻辑 full 区间 [65.9091%,90.0758%]，10 个可能退化。U 不是可靠 QA 代理，禁止继续代理调参。
- 最新 Anchored Portfolio 以必选 leading evidence 为 DP 初始条件，18 项隔离回归（5 optimizer / 6 adapter / 7 old solver）通过；真实 Kernel/guard/开发集尚未运行。原 unanchored patch 已被取代。固定 solver SHA-256 `9c2c0f9cef57c15aa65f072c1b9b7842405b41658802f3336c8a112560db09f2`，patch SHA `6df72d786ca4066527c2debae59cf12d6475139817930ee02e110928a78663a8`。
- Acceptance gate 10/10 mock contract；先复现 100 个历史控制结果、100 个 native ordered-pool hashes；校验 data/manifest/source/solver、guard checked/removed/status、拒绝 prune 与 fallback drift。真实三臂未跑。
- 最优先原始包 `agent_memory_portfolio_acceptance_gate_20261211.zip`（见目录）；嵌入 anchored + checkpoint，checkpoint SHA `0bae17466d7ffbe5837b8d9f35aa644cdeb7022c2ffce6a6b87e53c989edf6e7`。原始 ZIP 已逐字节归档在 [archives](archives/)。先真实 evaluator-only whole-window oracle（需要 pinned raw/prepare），再 apply anchored patch + overlay 单次，在独立临时 checkout 运行真实三臂，先 gate 再 score；full ≥82.9242%、recall ≥92.6515%、all-full ≥70.4545%、超过同机 BM25，且治理/P95/成本合格。不得将波次修复混入此因果消融。

## 3. V8 最新 Wave 研究（源码与原始结果在本分支）

A. 原始 wave budget：仅 current/open/native 多需求，预算分半、后续 residual、默认 false。13/13 isolated + 250 随机分配合同；构造 B=256/K=4 从 partial→answered，运行时 calls 4→7、预留模型 1→2，非真实模型成本。真实 SQLite fixture 在 #49，CI 尚未完成。

B. Admission：初始固定拆分在仅 4 calls / 1 reader reservation 时使 V7 原可回答问题失败。最低 7 calls/2 reader reservations 加 planner/temporal 成本门槛，不保证 deadline、transport 或任意多个 gap；5 组 paired/96 gate 条件；修复两个资源退化，重复目标仍失败。见 [patch](wave-admission/wave_admission.patch)、[原始报告](wave-admission/result.json)。

C. No-progress recovery：原始查询的一次 full-cap 恢复，保留既有证据与血缘，限制 open native fact-only、不增最大轮数；资源与授权 guard 继续有效。11 组 paired/120 gate conditions，duplicate/empty target 恢复，union overflow、reader 前/最终交付前撤权拒绝，call cap 7 或仅两轮仍失败，重复无进展止损。重复目标 legacy 4 calls，admission 4 calls partial，recovery 8 calls answered；transport reserved units 3129 / 2726 / 5855，非真实 model tokens。见 [patch](wave-recovery/wave_recovery.patch)、[原始报告](wave-recovery/result.json)。

D. 本归档复现实际执行了三组源码/替身测试，结果一致；没有新真实 QA、真实数据库或 Pareto 证据。B/C 仅研究后像，未应用到 production 或正在测试的 #49。最终治理不可由模型自行授予。下一步独立的真实 SQLite/PG 集成和同模型同预算 QA 比较；优先真实 Portfolio，不继续堆叠合成规则。

## 4. PgVector 独立正确性研究

原 main vector.py blob `893624e33b8e9bbc916b2c83f1f8c466afe81326`，semantic.py blob `dfca40af8bd849adde18fb5de8283f78a4239234`。模型标签混用：旧同维模型可占满 3×limit，24 构造场景 recall 43.2292→100%，不是 pgvector/HNSW 真实召回。旧 model filter patch SHA `017cb94e5e65cf1408ba79e742b5e379f9762d5315b02e27a036240b3ac481d2`，原文件当前未确认可用。

Content binding（opt-in）验证当前正文与 index embedding input 绑定，3/3 stale hits 拒绝、重建 3/3 恢复、10/10 deterministic tests。Patch SHA `813c1759d45409b7a1ca9e13f54a4ee1408660b1cf97c1ef278f6548c0753cf4`。schema migration、旧 writer 混用、hash 治理、真实 PG/underfill 未验收。

Publication admission（overlay）embedding 前后 read source/version/scope/input，6/6 independent tests；最后一次 read 与 upsert 间的竞态仍可复现孤立向量复活。Authoritative provider 拒绝正文，不是已证实泄露。Overlay SHA `9b10b5f57f995333a6ca5f90d23fc539b93b368845f1d378a0db0fed1b0d9bf6`；仅叠在内容绑定之后。真正修复需 transaction generation fence 或 durable outbox + index-side fence + cleanup ack，混合 writer、恢复、擦除、重放验收。未真实 PG 或完整 CI，不能合并或承诺原子擦除。

## 5. 竞争研究（历史核查、非同协议）

- [Hindsight](https://hindsight.ai/benchmarks)：历史报告 LongMemEval-S 94.6%、LoCoMo 92%、BEAM 10M 64.1%。
- [Mem0 benchmarks](https://github.com/mem0ai/memory-benchmarks)：LongMemEval Top50 94.8%、LoCoMo Top200 92.5%、BEAM1M/10M 70.1/50.5% pass；avg score 与 pass rate 不等。
- [Graphiti](https://github.com/getzep/graphiti)：时态图谱、实体关系、来源及 hybrid retrieval。
- [OmniMemEval results](https://github.com/MemTensor/OmniMemEval/blob/main/docs/user_memory/results.md)：曾记录 Hindsight 72.20/81.99/59.75、Mem0 56/77.68/43.33、Zep/Graphiti 79.80/63.83/56.11、Maasv 91.20/87.73/65.09、LCM-X 87/78.83/63.32（LongMemEval/LoCoMo/BEAM10M，BEAM nugget score，不是 pass）。
- [LongMemEval](https://arxiv.org/abs/2410.10813)：session/fact decomposition 与 time-aware expansion。后续重点评估问题级证据充分性、JIT 原文取证、预算组合、四时态、本体消歧、可刷新视图、proof-only 与离线 policy learning。先完成真实 QA，再做 SFT/GRPO，不以 proxy 优化替代真实评测。

所有竞争数字均为历史公开记录，未本轮重新查证且协议不等价，不能宣称 SOTA。

## 6. 下一轮操作与边界

先只读核实 #49 exact-head CI 和已准备真实 native fixture 的日志。保持 main、PR 原 head 与已冻结实验互不干扰。恢复授权联网独立云、原始数据、预算账本；执行 evaluator-only oracle → 独立 anchored portfolio gate → 真实三臂 → 配对 QA + Gold Evidence reader oracle → 四时态及多会话需求编译 → 真实 Wave 验证 → PG 发布 fence → 持续知识成本和治理 → 独立 holdout。不得在生产系统启用未验收开关。归档中 13 个研究包和 3 个补充 ZIP 的原始字节、路径及 SHA 可见 [ARCHIVE_CATALOG.json](ARCHIVE_CATALOG.json)，可通过 [ARCHIVE_SHA256SUMS](ARCHIVE_SHA256SUMS) 校验。

## 7. 研究归档交付

本次完整原始归档包括 13 个研究包和 3 个补充 ZIP（共 16 个不同的原始 ZIP），另有直接浏览的源码、测试程序、逐场景结果、patch、校验清单及历史证据。原始 ZIP 内完整源码与依赖保持不变；所有上传的原始 ZIP Git blob SHA 与本地原件一致。原 PR #49 head 和 main 保持不变，不触发其新检查。此归档不等于生产发布或真实 QA 验收。
