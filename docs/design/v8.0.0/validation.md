# v8.0.0 第一阶段研究验证（2026-12-12）

本记录是先前独立临时工作区的实际证据，不是此分支新的 CI 结果。基线 `87154e98511c06a38b223b85f53365e6633f0983` 的 [CI #226](https://github.com/agent-memory-lab/agent-memory/actions/runs/48732560807) 成功，不覆盖 V8 改动。原始循环 Git blob 为 `5f4355d5cc330486067d6f01614b5c06b51a16f4`，修改后为 `cd8bf40535f0923a01250982866a17b1f7bb65b3`，contracts 原始为 `cac9c33cfb30bf003e903c773145e44c97477cf6`。

- 上轮原始与修改后的实际 Python 循环、实际 contracts 及 token_estimate 执行，13/13 隔离合同通过（含 250 个固定 seed=42 预算边界实例）；domain、backend、reader、guard、canonical JSON 是确定性替身。原始单文件 patch apply/check、compile 已通过。
- 构造场景 B=256 / K=4：原查询 partial/evidence_budget_exhausted（4 次运行时调用）；新查询 answered（7 次运行时调用，最终 192 估算内容 token / 3 个唯一项）。模型实际调用均 0，模型调用预留由 1 增为 2，transport 保守预留 3942→5512 单位。不是实际 QA、成本或延迟改善。
- 原生 SQLite 集成及 erase-during-reader 测试已准备，研究时未执行；不得把替身 guard 当实际授权验证。
- 真实 QA、recall、正文完整率、P50/P95 新值均 null；未使用用户设备；研究阶段 API 费用为 0；当前实时付费账本仍待核实。

## 原始证据与复现

原研究 ZIP SHA-256 `fc606c7ce37bd7e66fbffc41caf0d34a84d3603062da7ba1da937b352114d12d`。原始测试日志：[wave-budget-tests.txt](wave-budget-tests.txt)。冻结原研究 manifest：[wave-budget-research.json](wave-budget-research.json)；其 github_writes/actions_triggers 字段是研究时点的记录，不代表后续上传行为。

完整仓库从该研究分支检出后执行：

```bash
git rev-parse HEAD
git hash-object src/agent_memory/retrieval/evidence_research.py
PYTHONPATH=src python -m pytest -q tests/test_evidence_research.py tests/test_evidence_research_integration.py tests/test_v8_wave_budget_integration.py
```

需安装仓库标准 dev 依赖；真实 PG、撤权擦除和恢复用例也要独立验收。不得使用真实 holdout 调参。Anchored Portfolio 保持原独立三臂方案，不能叠加本次 wave budget 造成混杂；本次新代码默认禁用。后续验收状态以真实 CI/job logs 和实验原始记录为准。
