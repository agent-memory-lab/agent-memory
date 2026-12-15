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
