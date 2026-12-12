# Agent Memory｜2026-12-07 至 2026-12-11 周报与原始 CI 证据审计

## 证据来源及复现

- Main: `87154e98511c06a38b223b85f53365e6633f0983`
- CI #226: https://github.com/agent-memory-lab/agent-memory/actions/runs/48732560807
- Backend evidence: https://github.com/agent-memory-lab/agent-memory/actions/runs/48732560807/artifacts/16497724951
- 原始 ZIP SHA256：`107d9cb75c38b80f3da643432944e3759c964760a09078167c6151fb18f93cb1`（本轮计算值与 GitHub artifact digest 一致）。
- CI 配置 blob: `f67fb4a85ea388791cd815cc62c75659aab2e915`。

解压本包，执行（独立云临时工作区，标准库即可，不需要任何模型或 GitHub 写权限）：

```sh
python audit_live_backend.py main-87154e9-live-backend-evidence.zip reproduced.json
```

脚本校验原始 ZIP、内部 XML、JUnit 汇总和逐条状态的一致性。`live_backend_audit.json` 包含实际分类计数和各组测试 ID。这个动作审计已有真实 CI，不是新执行仓库测试或 benchmark。

## 功能闭环

本周查询 merged:2026-12-07..2026-12-11，确认 #39、#40、#41、#42、#43、#46、#47 合并，#44、#45、#48 关闭未合并。当前开放 PR/issue 均为 0；main CI 24/24 jobs 成功。

本轮新读出真实历史 CI 原始证据：full-dual 8262 个测试实例，8261 通过、1 预期跳过、0 失败/错误；实际 pre-V7 source upgrade/quiescent rollback drill 两个实例（SQLite/PostgreSQL）通过。注意不是每个测试都在两个数据库各跑一次，也不是安全/质量全面认证。

选定测试类分组（非全部覆盖，且按参数化实例计数）：时态 85/85；实体与别名 19/19；长期问题模型 188/188；proof reuse 14/14；qualified pages 162/162；final delivery 80/80；擦除 150/151（1 预期跳过）；恢复选定测试 146/146；pgvector 10/10。

## 效果闭环

冻结 LongMemEval-S cleaned 50 dev/450 holdout；revision `98d7416c24c778c2fee6e6f3006e7a073259d48f`，raw SHA256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`。44 非 abstention 评分题、79 标注 Turn；512/2048 估算内容 token 与 10 items 上限。以下为既有已验证实验记录，不是本轮新测：

| 方法 | Session Recall@10 | Full-turn macro | All-full | Query P95 | 状态 |
|---|---:|---:|---:|---:|---|
| 原始 Native V2 | 89.0909% | 69.3939% | 61.3636% | 1255.395 ms | 初始实验 |
| aligned BM25 | 94.9242% | 81.0606% | 70.4545% | 33.641 ms | #46 同机基线 |
| aligned Native V2 | 92.6515% | 79.9242% | 70.4545% | 645.945 ms | #46 同机 |
| E5 rank-only | 94.9242% | 77.6515% | 70.4545% | 11238.266 ms | #48 拒绝；该 run 的 RRF 对照 P95=793.359ms |
| rank-utility 历史回放 | 94.9242% | 83.3333% | 75.0000% | 未测 | 非新检索、非部署成绩 |
| Anchored Portfolio + acceptance | 未测 | 未测 | 未测 | 未测 | 待真实集成 |

#47 真实 candidate 78/79 标注 Turn 完整存在，最终 58/79 完整、2 部分、19 未命中。21 个未完整中 20 个已完整存在于候选中；尚未证明全部都能在预算内恢复。历史回放只有两题改善且样本统计不确定，排名效用也存在拒绝真实补充证据的反例，不继续调参。

实际实验入口：
- https://github.com/agent-memory-lab/agent-memory/actions/runs/48676691161
- https://github.com/agent-memory-lab/agent-memory/actions/runs/48685630741
- https://github.com/agent-memory-lab/agent-memory/actions/runs/48694533302
- https://github.com/agent-memory-lab/agent-memory/actions/runs/48702369968
- https://github.com/agent-memory-lab/agent-memory/actions/runs/48724591706
- https://github.com/agent-memory-lab/agent-memory/actions/runs/48740835862

## 新一轮发现与阻塞

只读检查全部 659 个 GitHub Actions artifact 元数据（7 页），未发现命名与 raw/dataset/prepared/corpus/checkpoint/budget/ledger/LongMemEval/LoCoMo/BEAM 匹配或大于 1MB 的 artifact；不能据此证明小文件不含任何相关信息。当前沙箱 GitHub/HF/Drive DNS 未解析，Drive 读取需交互认证；独立联网 executor、原始数据、实时预算账本仍缺。已验证上一轮 acceptance bundle SHA `9878b16056e29587d2d35903444fac3356fecb972ada1d1980dd862c3de21d15`，复用它，不重复开发求解器。

pgvector 已知隔离缺陷复核仍存在：vector.py blob `893624e33b8e9bbc916b2c83f1f8c466afe81326`，upsert 记录 model，search 无 model filter；semantic.py blob `dfca40af8bd849adde18fb5de8283f78a4239234`，sidecar search 未传 model，现有 vector/semantic_blocks 10 个测试实例均通过但无模型混用专项测试。此前补丁不在 main；不重复开发或擅自上传。生产真实 Dense 接入前优先验收模型隔离，进一步区分 model revision 和 HNSW underfill。

## 竞争对照（2026-12-11 查阅）

- Hindsight 官方页面 94.6 LongMemEval-S、92.0 LoCoMo、64.1 BEAM10M；页面称 retrieval accuracy。https://hindsight.ai/benchmarks
- Mem0 managed v3：Top50 LongMemEval 94.8；Top200 LoCoMo 92.5、BEAM1M pass 70.1、10M pass 50.5。https://github.com/mem0ai/memory-benchmarks
- Holt 0.19：BEAM1M pass 79.6，使用不同 reader/judge/预算。https://github.com/holt-os/holt-benchmarks
- OmniMemEval 同 harness：Hindsight LME 72.20 / LoCoMo 81.99 / BEAM10M nugget 59.75；Mem0 56.00/77.68/43.33；Zep/Graphiti 79.80/63.83/56.11；新纳入参考 Maasv 91.20/87.73/65.09（贡献者运行、闭源），LCM-X 87.00/78.83/63.32（endpoint/revision 有限制）。https://github.com/MemTensor/OmniMemEval/blob/main/docs/user_memory/results.md

不得混用 BEAM pass rate 与 nugget score、100K 与 1M，或把本项目 full-turn 与对手 QA 直接比较。60% 是最低工作门槛，不是 SOTA 证明。当前四项真实 QA / 同协议 Pareto 仍待验证。

## 下一动作与预算

不重复求解器/区间分析。保持 GitHub 只读及冻结 holdout。优先恢复固定原始数据与授权独立联网环境，按最新版 acceptance bundle（anchored patch + overlay）复现历史基线，先 evaluator-only oracle，再真实 BM25/RRF/portfolio 三臂、最终 guard/撤权擦除恢复、按类质量与延迟；full ≥82.9242%，recall ≥92.6515%，all-full ≥70.4545%，超过同条件 BM25。新机制需全部验收才考虑发布（当前无 GitHub 写入授权）。本轮新增模型调用/token/API USD 全为 0；真实新 QA/P50/P95 未测。全周历史费用无法由当前账本验证。
