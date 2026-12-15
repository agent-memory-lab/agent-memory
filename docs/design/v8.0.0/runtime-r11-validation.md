# 修订 11 · 运行时验证记录

2026-12-15　|　[基线 cf8059a1](https://github.com/agent-memory-lab/agent-memory/commit/cf8059a19c3b14173ae9b3af15eed6faccb0d230) · [实现 a3b4dbfe](https://github.com/agent-memory-lab/agent-memory/commit/a3b4dbfeedea9dbab4427376021c0c2b67a3576a) · [PR #64](https://github.com/agent-memory-lab/agent-memory/pull/64)

## 长期页面兼容修正

早期扩展回归没有包含完整的页面补丁套件。全仓 CI 发现 7 项 SQLite 失败。原因是对空结果和时间变化强制分配新内容 ID，连带使不相关的旧页面区块失效。

a3b4dbfe 拆开授权连续性、重算和内容去重。过期或负面结论不能直接沿用，重新核算后，若相关分组签名、来源、结构与值一致，可保持相同内容 ID，签发新证书并记录完整重算。授权出现间隙时，在加载旧内容前阻断复用。原有页面测试均保留。

在禁用 PostgreSQL 测试连接时，下列第一组 38 项通过、38 项跳过，包含原 7 项失败。第二组 113 项通过，61 项按后端过滤。修正后的双库和全仓结果按提交记录在 [PR #64](https://github.com/agent-memory-lab/agent-memory/pull/64)。

```bash
python3.13 -m pytest -q tests/test_question_page_patches_v7.py tests/test_v8_question_refresh.py
python3.13 -m pytest -q tests/test_question_delta_v7.py tests/test_question_proof_reuse_v7.py \
  tests/test_question_page_validation_v7.py tests/test_question_snapshot_security_v7.py \
  tests/test_question_runtime_v7.py tests/test_question_shared_inputs_v7.py \
  tests/test_question_dependencies_v7.py -k 'not postgres'
```

## 修正前的双库开发回归

Python 3.13，SQLite 和隔离的 PostgreSQL 16.2，安装 Python SDK、MCP、PostgreSQL 适配器及 pgvector，提供 pg_dump。下表为同一条命令的不同提交，不累加。PG 夹具只使用可销毁的测试库。

| 实现 | 通过 | 跳过 | 失败或错误 | 范围 |
| --- | ---: | ---: | ---: | --- |
| 4fe19183 | 1,476 | 2 | 0 | 扩展回归，294.02 秒 |
| a83bdc0b | 1,478 | 2 | 0 | 追加旧 SDK 入口与固定词表保护，295.61 秒 |

两项跳过来自 LongMemEval 可选完整数据缺失，分别为数据完整性和模拟模型全历史测试。这里记录的是选定套件的执行结果。全仓 CI、真实供应商、端到端 QA 以及性能验收分别统计。

```bash
python3.13 -m pytest -q tests/test_v8*.py tests/test_architecture.py \
  tests/test_evidence_research*.py tests/test_bitemporal_claims.py \
  tests/test_registered_fact_lookup.py tests/test_adaptive_retrieval.py \
  tests/test_governed*.py tests/test_question_delta_v7.py \
  tests/test_question_proof_reuse_v7.py tests/test_question_dependencies_v7.py \
  tests/test_question_erasure_v7.py tests/test_model_extraction.py \
  tests/test_atom_admission.py tests/test_atom_extraction.py \
  tests/test_admission_sqlite_storage.py tests/test_refresh_scheduler_process.py \
  packages/python-sdk/tests experiments/public_longmemeval/tests --junitxml=r11.xml -ra
PYTHONPATH=src python3.13 examples/v8_runtime.py
PYTHONPATH=src python3.13 examples/v8_joint_recall.py
```

## 关键反例与验证范围

| 项目 | 验证内容 |
| --- | --- |
| [SDK](../../../packages/python-sdk/tests/test_v8_sdk_runtime.py) | 绑定后检查旧名摄取、检索和状态上限。保留历史坐标，拒绝无法传递的通道限制。擦除仍经过权限校验 |
| [模型执行](../../../tests/test_v8_model_execution.py) | 五个角色、真实调用前重验、输入超额、并发、超时、取消、计量回执。使用本地确定性端口 |
| [开放提议](../../../tests/test_v8_open_vocabulary.py) | 真实持久来源与合成模型响应。三模式直接和路由调用、重复引文、越权、撤权、额外下标、非法 JSON、固定词表误入开放模式 |
| [算法](../../../tests/test_v8_joint_selection.py) | 100 组固定种子小规模问题对照穷举。覆盖成本、容量、互斥、顺序和裁剪标记 |
| [在线选证](../../../tests/test_v8_joint_packing.py) | 限制两条事件的 SQLite 示例中，未命中组从 1 变为 0，交付校验通过，完整性仍为 partial。擦除后原文与引用均移除。历史读取不套用普通检索 |
| [长期问题](../../../tests/test_v8_question_refresh.py) | 无关更新不重写内容。授权间隙、到期、空范围、日志破损均不得直接复用 |
| [问答归因](../../../experiments/public_longmemeval/tests/test_v8_qa_attribution.py) 与[策略回放](../../../experiments/public_longmemeval/tests/test_v8_policy_replay.py) | 冻结身份与分母，缺失保留，答案正确与引用支持独立记账。合成轨迹不能证明真实策略提升 |

## SQLite 准入历史查询对照

使用[同一个探针](r11_sqlite_history_probe.py)在新旧源码上创建单租户临时库，单写事务，每条两版，末条的历史来源被擦除。每条现行记录均含转换信息。独立组只有末条失效，共享组所有记录引用同一现行事实并连带失效。只统计读取 admission_versions 的 SELECT 语句。对照剔除 recorded_at 后的准入记录、历史、墓碑三表有序摘要，同时核对失效事实 ID 和剩余版本数量。

| 记录数 | 基线每组查询 | 本次每组查询 | 两组结果 |
| ---: | ---: | ---: | --- |
| 1,000 | 2,000 | 8 | 均一致 |
| 10,000 | 20,000 | 79 | 均一致 |
| 100,000 | 200,000 | 782 | 均一致 |

```bash
base_dir=$(mktemp -d)
git archive cf8059a19c3b14173ae9b3af15eed6faccb0d230 src | tar -xf - -C "$base_dir"
PYTHONPATH="$base_dir/src" python3.13 docs/design/v8.0.0/r11_sqlite_history_probe.py
PYTHONPATH=src python3.13 docs/design/v8.0.0/r11_sqlite_history_probe.py
```

每批最多 128 个键，每页最多 256 行版本。高版本数、跨租户与兄弟记录见[额外回归](../../../tests/test_v8_sqlite_dependency_queries.py)。此处没有测量完整 forget 的 P95、锁争用与峰值内存。当前准入记录仍按范围读取，不能将本表外推为整个存储引擎的加速比。
