# 阶段 01 · 可信状态验证记录

2026-12-13　|　[架构第 12 章及完整方案](../AGENT_MEMORY_DESIGN_V8.0.0.md) · [计划](plan.md) · [任务](task.md) · [文件校验清单](manifest.json) · [PR 检查](https://github.com/agent-memory-lab/agent-memory/pull/49/checks)

## 01A　Reader 输入终验与冲突判定

基线为 [0fb07806](https://github.com/agent-memory-lab/agent-memory/commit/0fb07806a00b2fa7ea122eff6e95d4dea24715c0)。将[新增的普通事实测试](../../../tests/test_v8_delivery_inputs.py)置于该基线运行，六例中三例失败。用相同数据与断言运行修改后的检索循环，六例全部通过。

| 测试条件 | 原行为 | 修复后 |
| --- | --- | --- |
| 单轮读取后删除未引用的标签，回答仍含标签文本 | answered | partial，processing_evidence_changed_before_delivery |
| 首轮读到标签，第二轮补足办公地点后删除标签 | answered | partial，processing_evidence_changed_before_delivery |
| 同一需求同时有支持和缺口 | answered | partial，contradictory_reader_assessment |
| 直接引用的负责人记录被删除 | partial | 保留 evidence_changed_before_delivery |
| 来源未变，或不同需求分别有支持与缺口 | 两个正例均能交付 | 仍能交付，后者允许补查 |

[检索循环](../../../src/agent_memory/retrieval/evidence_research.py)的实际输入按来源、正文、修订和时间绑定。每一轮核对上一轮依赖，终验先保留既有引用和覆盖错误，再核对全部输入。失效时返回空证据和空正文，不产生交付事件。此项对进入该循环的普通 Reader 和图模式都生效，无需额外模型调用。注册问题走单独的视图路径。

### 可选能力与约束

- `reader_model_calls=0` 由可信宿主显式声明，后端必须提供读取前检查。仍保留调用、输入、超时、检索和终验预算。默认 Reader 预留一次模型调用。见[预算测试](../../../tests/test_v8_deterministic_reader.py)。
- [EvidenceRequirementGraph](../../../src/agent_memory/retrieval/requirement_graph.py)绑定问题合同，只处理有界时态依赖。禁止环、未知依赖和同时配置外部 planner。缺少叶子证据时不能通过搜索派生节点凑齐前提。
- [EvidenceProofGraph](../../../src/agent_memory/retrieval/evidence_proof.py)需要零模型 Reader、显式需求图和宿主上下文摘要。保留支持证据、实际输入、输入顺序和本次终验关联。只检查结构。不得将其当作跨请求可复用的授权、新鲜度证书或语义证明。
- 仍需封闭审核身份在计算后撤回、互换父节点引用、错误算子输出、跨库一致性与范围新增等场景。在这些约束完成前，禁止用本次证明直接授权外部动作。

### 已运行的检查

在 Python 3.13 的源码工作区执行 87 个 unittest 测试，全部通过。另在临时 SQLite 库上按参数直接调用现有测试函数，保留原始断言。13 个实例全部通过，分别为预算 2、日期 2、身份 6、证明 3。本地调用没有经过 pytest 收集。完整仓库测试以本次提交的 GitHub Actions 为准。

独立 [SQLite 实验](Memory_Delivery_Lab.py)通过 16 项检查与 100 轮双连接竞争，每轮只登记一次。该实验未接入原生交付事务。没有执行收费模型、留出集调参、真实 QA 或成本评测。

### 复现命令

在仓库根目录使用 Python 3.13 并安装项目的 dev 依赖后运行。第一组复现单元测试，第二组通过标准 pytest 运行四个集成文件，第三组单独运行架构实验。

```bash
git rev-parse HEAD
PYTHONPATH=src:tests python3.13 -W error::ResourceWarning -m unittest -q \
  test_v8_delivery_inputs test_v8_temporal_join test_v8_identity_join \
  test_v8_deterministic_reader test_v8_evidence_proof test_v8_requirement_graph
python3.13 -m pytest -q tests/test_v8_*_integration.py
python3.13 docs/design/v8.0.0/Memory_Delivery_Lab.py --race
```
