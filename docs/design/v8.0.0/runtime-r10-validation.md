# V8 修订 10 · 本批验证与实验判读

[架构](architecture-r10.md) · [代码清单](code-actions-r10.md) · [可运行示例](../../../examples/v8_runtime.py)

## 1　运行时改动

基线 [d07fa8e0](https://github.com/agent-memory-lab/agent-memory/commit/d07fa8e088e90493de1cac5b201bf8881b6c0d52)，实现 [828fa032](https://github.com/agent-memory-lab/agent-memory/commit/828fa0321d6a4f3c42b9a99fc939ce7823368db3)。2026-12-15，Python 3.13，SQLite，未配置 PostgreSQL 适配包与测试库。两次运行在开发过程中分别完成，按测试类和用例名去重，不是完整 CI。测试与示例均未调用付费 API。

| 范围 | 通过 | 跳过 | 失败 |
| --- | ---: | ---: | ---: |
| 新增 4 个测试文件，路由 35、入口 6、抽取 11、按需检索 3 项通过 | 55 | 6 | 0 |
| 已有 33 个相关回归文件 | 579 | 188 | 0 |
| 两组不重叠，共 828 个用例 | 634 | 194 | 0 |

跳过项均与 PostgreSQL 包、环境或专用并发测试有关。本批不据此声明两库通过。示例得到 Atlas 的 blue 和已接纳的 Shanghai，擦除第一条后保留上海，擦除第二条后现行事实为 0。向量检索使用确定性的两维测试数据。路由成功比例来自合成用例，不能作为任何模型的真实成绩。

**独立对照**　在原基线、仅移除两个私有包装、再修正双端点版本选择的三个独立副本上，16 个回归文件的 437 个用例状态一致，各 316 通过、121 跳过，未重复计入上表。相同查询探针在默认和显式 v2 下，普通单主题均为 v2。双端点齐全时由 v5 改为 v2，检索 1 次保留 2 个引用。缺一端时由 v5 改为 v2，检索 2 次保留 1 个引用。显式 v5 保持。次数仅描述这些探针。

在已安装 pytest、核心与 Python SDK 的环境中，从仓库根目录按下列文件范围复跑。配置隔离的 PostgreSQL 环境后应重新检查两库结果。

```bash
export PYTHONPATH="$PWD/src:$PWD/packages/python-sdk/src"
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
python3.13 examples/v8_runtime.py
python3.13 -m pytest -o addopts='' -p no:cacheprovider -q -ra \
  tests/test_v8_extraction_modes.py tests/test_v8_hybrid_routing.py \
  tests/test_v8_model_routing.py tests/test_v8_runtime_spine.py
python3.13 -m pytest -o addopts='' -p no:cacheprovider -q -ra \
  tests/test_adaptive_retrieval.py tests/test_architecture.py \
  tests/test_artifact_erasure.py tests/test_atom_extraction.py \
  tests/test_bitemporal_claims.py tests/test_bounded_state_reads.py \
  tests/test_consolidation_outbox.py tests/test_consolidation_reliability.py \
  tests/test_coverage_passages_v5.py tests/test_deletion_audit.py \
  tests/test_evidence_coverage_packing.py tests/test_evidence_units_v4.py \
  tests/test_governed_recall_integration.py tests/test_lazy_public_api.py \
  tests/test_lightweight_runtime.py tests/test_lossless_packing_regressions.py \
  tests/test_model_extraction.py tests/test_model_input_budget.py \
  tests/test_native_evidence_delivery.py tests/test_native_retrieval_ranking.py \
  tests/test_packing_budget_allocation.py tests/test_packing_versions.py \
  tests/test_provider_configuration_contract.py tests/test_question_packing.py \
  tests/test_retrieval_evidence_contract.py tests/test_retrieval_trace.py \
  tests/test_sqlite_async_isolation.py tests/test_unified_memory.py \
  tests/test_v8_delivery_inputs.py tests/test_v8_event_retry.py \
  tests/test_v8_history_routing.py tests/test_v8_mvp.py \
  tests/test_v8_restore_kernel_guard.py
```

## 2　独立开发实验

[原始四组实验](https://github.com/agent-memory-lab/agent-memory/actions/runs/49492640852)与[加入同选证方法的六组实验](https://github.com/agent-memory-lab/agent-memory/actions/runs/49498763909)独立于运行时实现。后者使用 [ddd57946](https://github.com/agent-memory-lab/agent-memory/commit/ddd579460c6c3ee9ef9575eaf06801edae6ce6a0)，制品 ID 16859674721。已核对归档 SHA-256 和 report.json 的逐题数据。没有合入该实验分支或用标签干预检索。

- 归档 SHA-256 为 `2cd841b99d4624169209629f72900cc42068b0aaa1438eea9fbff025ca2be071`。
- report.json SHA-256 为 `52e7bb5cadc17c627a168696fb9ae8d248c182d5876059ae194e89e772dcdfe8`。
- 数据投影 SHA-256 为 `9669532359d9aaa8e5544c1ad2ae9c38371e6c0ae8785486658f30eee3820e63`。
- 44 个有标注来源的题簇。制品内采用配对重采样 2,000 次，种子 17。原始来源轮次共 79 个，6 道拒答题单列。各组明细见[修订 10](architecture-r10.md)。

| 固定的环节 | 对比 | 整题交齐变化 | 整题交齐率差 95% 区间 | 每题完整轮次比例差 95% 区间 |
| --- | --- | --- | --- | --- |
| 固定融合池 | 按轮次与原选择 | 修复 4，退化 0 | +2.27 至 +18.18 个百分点 | −0.23 至 +15.45 个百分点 |
| 固定按轮次选择 | 融合与 BM25 | 修复 3，退化 1 | −4.55 至 +13.64 个百分点 | −2.42 至 +9.32 个百分点 |
| 两环节同时改变 | 融合按轮次与原 BM25 | 修复 5，退化 0 | +2.27 至 +20.45 个百分点 | +2.35 至 +11.89 个百分点 |

在固定融合池时，整题交齐没有退化，仍有 2 道题的交付完整轮次占比下降。固定按轮次选择时，候选来源变化的两个区间都跨零。多组开发对照属于探索性证据，未校正多重比较。评估上线收益要使用与调参隔离的数据。制品 answer_accuracy 为空，没有 Reader 成绩、正式问答时延或完整单位成本验收。

下载六组实验的 report.json 后，可用标准库复算以下计数。预算上界只允许在评分端读取。

```python
import json
from pathlib import Path

result = json.loads(Path("report.json").read_text())["result"]
cases = result["per_case"]
assert len(cases) == 44 and sum(c["turns"] for c in cases) == 79
for arm, metric in result["metrics"].items():
    scores = [c["scores"][arm] for c in cases]
    assert sum(s["candidate_full"] for s in scores) == metric["candidate_full_turns"]
    assert sum(s["budget_max"] for s in scores) == metric["budget_max_turns"]
    assert sum(s["full"] for s in scores) == metric["turns"]
    assert sum(s["full"] == c["turns"] for s, c in zip(scores, cases)) == metric["all_full_cases"]
    print(arm, metric["turns"], metric["all_full_cases"], metric["budget_max_turns"] - metric["turns"])
```
