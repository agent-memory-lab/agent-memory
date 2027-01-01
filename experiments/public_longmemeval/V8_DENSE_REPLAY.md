# V8-28 独立向量召回对照

本实验回答两个问题。向量是否能发现 BM25 候选池之外的窗口？在相同交付预算内，融合增加和挤出了哪些窗口？工具只读宿主提供的单题盲投影和冻结向量，默认检索路径保持不变。

## 运行合成反例

仓库根目录，Python 3.13，安装开发依赖后运行。输出文件必须为新路径。

```bash
python -m experiments.public_longmemeval.v8_dense_replay --output dense-example.json
python -m pytest -q experiments/public_longmemeval/tests/test_v8_dense_replay.py
```

示例的 10 条手册记录含有 car，另 1 条用 automobile 描述颜色。二维手工向量将查询与后一条对齐。BM25 和池内重排都无法拿到颜色记录。独立向量通道取回该窗口，等权融合把它加入 10 条交付并挤掉 1 条手册记录。这只验证算法行为，不能推断真实语义质量。

## 接入离线开发回放

每次只传一条完成盲投影核验的开发题。宿主负责上游样本、访问范围、时间、来源修订及模型版本的核验。只有 `synthetic` 或冻结开发集中的中性 ID 可用。开发集成员检查无法证明语料和题面未变，必须另行绑定盲投影摘要。不要向运行环境挂载评测标签或留出题。

```python
from experiments.public_longmemeval.v8_dense_replay import compare

# records 和 queries 由宿主从已核验的开发投影读取，cid 为其共同键。
trace, contexts = compare(
    records[cid], queries[cid], spec=spec,
    query_lookup=lambda req: query_cache[req.key],
    document_lookup=lambda req: document_cache[req.key],
    dense_weight=0.5,
)
```

- `spec` 使用现有 `SemanticVectorSpec`。将模型修订、查询与文档的编码规则、前缀和分词版本共同绑定至 `embedding_version`。更换规则须重新生成整个空间。空间标识为 `digest(asdict(spec))`。
- 两个查表函数接收不可变的 `VectorInput`。用相同类型创建冻结输入时，查询的角色为 `query`，来源 ID 为空，原文为问题。文档的角色为 `document`，来源 ID 与正文均取自 `development_retrieval.make_windows(record, window_mode="turn-aligned")`，完整保留日期前缀。缓存构建时保存 `EmbeddingResponse(req.space_id, req.key, values)`。查表时直接返回已有回执，不得用新请求的身份重签旧向量。
- 输入摘要绑定空间、题号、角色、窗口 ID 和文本。错误身份、无效维度、非有限分量、零向量、缺失回执均终止该题，不能将词法回退记为成功。每题最多 4,096 窗，窗口数乘维度不得超过 1,048,576。
- `contexts` 中四路均使用现有 `equal_evidence_context`。后续固定同一 Reader、模板与输出预留，仅使用其已交付的 `context` 或 `delivered`。不得将 `candidates` 整体送入 Reader。运行期间保留的上下文含原文，归档只写 `trace`。

## 统一口径

四路均按发言对齐切窗，每窗上限 512 个估算内容 token。候选上限 60，按序跳过放不下的整窗，最多交付 10 项、2,048 个估算内容 token。模板和回答预留另计。BM25 使用仓库原有的 ASCII 词项基线。与早期未限制候选深度的 BM25 对照需重新核对。

| 通道 | 入池与排序 |
| --- | --- |
| bm25 | 原有 BM25 正分窗口 |
| rerank | 只对上述窗口按余弦相似度重排，同分保留原顺序 |
| dense | 对整个单题文档池计算余弦相似度，过滤非正分，同分按中性窗口 ID 排序 |
| fusion | 合并双路前 60，按窗口 ID 去重。每路贡献为 `weight / (60 + rank)`，排名从 1 开始，双路贡献相加。向量权重默认 0.5，词法权重取其补值 |

`candidate_ids` 保存入池顺序，`window_spans` 保存最终交付的原文坐标。`added_windows` 与 `displaced_windows` 以 BM25 的交付为基准，仅描述集合变化。有效证据增减需交给独立评测器判定。回放共享精确扫描结果，不代表单路部署的延迟或成本。未实现向量库迁移、实时授权或删除传播。

## E5 开发集对照

[独立工作流](../../.github/workflows/v8-e5-development.yml)固定历史 [E5 适配器](https://github.com/agent-memory-lab/agent-memory/blob/99d769eb417fead5adcad46f2af296ff901c733e/experiments/public_longmemeval/e5_cpu.py)中的公开权重和分词方案。分词器摘要来自[原始运行](https://github.com/agent-memory-lab/agent-memory/actions/runs/48740835862)中记录的模型清单。两项均在加载前核对。查询用 query 前缀，文档用 passage 前缀，超过 512 的文档按词元连续分段，加权合并。查询超限或分段总数超限即拒绝。批内按输入长度排序以减少填充，按原输入位置回填。该模型验证一种英语嵌入路径，不能外推到中文、其他语种或所有模型。

用一次本地 CPU 推理得到同一题的全部候选窗口向量，按输入键和配置摘要绑定。预先固定四路对照与 RRF 参数。词法路保留最多 60 窗，池内重排不增删候选。独立向量路对该题全部窗口做余弦排序，取正分前 60 窗。两路按 0.5 等权 RRF 融合，常数 60。四路复用 equal_evidence_context，每路最多 10 项，正文上限 2,048 估算 token。此前可跳过放不下的窗口并向第 60 名之后继续取窗的 BM25 与本次协议可能不同，列出交付差异数。本次效果只比较四路内部的配对差值。

选择进程只得到 50 题盲投影和冻结模型，不接入问答和裁判。每题完整消耗一组有身份绑定的向量。冻结文件摘要跨步骤传递，评分进程重新校验来源、配置、BM25 顺序、候选成员、融合和交付切片，再计 44 道可答题的 79 个标注轮次。6 道拒答题单列，不将未调用 Reader 视为拒答正确。度量候选齐全和交付齐全，分别统计补回与挤出，按来源簇配对重采样。摘要不能单独证明每个向量的数值，重现实验需按原权重重新编码。

工作流只保留去标识化报告，包含模型与运行时版本、分段、调用、token、每题新增与挤出计数，以及从文档编码到四路排序合计的 P50 和 P95。后者包含冷建库工作量，不作为线上检索延迟。模型 API 费用为零，云端 CPU 运行时间另计。实验不能验证持久索引、跨范围授权、向量迁移或最终回答，不能触发默认策略切换。

```bash
python -m pytest -q experiments/public_longmemeval/tests/test_v8_e5*.py experiments/public_longmemeval/tests/test_v8_dense_replay.py
```

Python 3.13 环境中上述专项 18 项通过，1 项缺少可选 NumPy。独立 NumPy 环境另跑 CPU 适配器 4 项均通过。50 题合成端到端用例包含盲投影、冻结摘要篡改拒绝、匿名输出检查。真实结果须另行核对工作流归档。
