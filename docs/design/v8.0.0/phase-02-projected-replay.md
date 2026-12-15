# V8-02 独立开发与评分投影回放（候选批次）

本记录仅描述待验收的开发集工具，不改变修订 9 的历史结果、默认策略或阶段验收。已合入基线 `cfcfed6a514de1a15181daf9ca15c631b58bf9c4`；评分实现候选 `15765aa5ad8256d3b70d82f25ab35fb33595507f`。

## 边界与数据交接

授权保管者按冻结协议核验原始数据版本、摘要及 50/450 划分。在独立环境生成两个物理隔离的开发集投影；不得将全量原始文件、留出集或真实标签提交仓库。开发执行器只挂载四文件盲包（manifest.json、development.case-ids.json、corpus.jsonl、queries.jsonl）和两份历史检索控制，不挂载评分投影。保管者独立提供可信盲包 manifest SHA-256 与评分文件 SHA-256；自报摘要不能证明数据来源或标签正确性。

评分投影为单一 JSON 对象，字段严格为 schema（v8-development-scoring/1）、dataset_sha256、development_ids_sha256、blind_manifest_sha256、prepared_manifest_sha256、rows。rows 恰有 50 个开发 case，每个包含：

- case_id：中立开发题标识，与盲包一致。
- question_type、abstention（布尔）、unusable（非负整数）。
- turns：中立 session ID 到标注发言正文半开字符区间的映射；按角色、冒号空格及换行拼接后的正文计算，不包含日期前缀。每个坐标必须对应完整非空原始发言，不允许部分、重复或外国 case。
- answer_source_ids：中立 session ID 去重列表。
- source_clusters：对应原始答案来源的稳定不透明标识列表，格式为 cluster- 加 64 位小写十六进制。保管者应使用独立密钥对原始来源 ID 做 HMAC-SHA256，跨 case 保持同源同标识；不得用 case 局部 session 编号替代全局来源身份。此字段保留共享来源的传递聚类关系，不提供原始来源 ID 或答案文字。实际标注忠实性与聚类关系由保管者核验。

## 复现命令

在独立开发环境中执行：

```bash
python -m experiments.public_longmemeval.v8_projected_selection \
  --projection BLIND_DIR --candidates CANDIDATES_JSON --matched MATCHED_JSON \
  --manifest-sha256 TRUSTED_BLIND_SHA256 --output FROZEN_JSON
```

独立评分环境在取得冻结输出后执行：

```bash
python -m experiments.public_longmemeval.v8_projected_oracle \
  --projection BLIND_DIR --candidates CANDIDATES_JSON --matched MATCHED_JSON \
  --manifest-sha256 TRUSTED_BLIND_SHA256 --selections FROZEN_JSON \
  --scoring SCORING_JSON --scoring-sha256 TRUSTED_SCORING_SHA256 \
  --output REPORT_JSON
```

评分入口先独立重放并验证冻结结果，再读取评分文件。旧入口与新入口共享 feasibility、delivery、逐题指标、配对区间计算，不改变五组历史选证策略。报告保留来源与代码摘要、排除原因、逐题修复和退化，以及模型调用为零、最终答案准确率为空、质量验收为 false 的显式状态。代码校验不代替 OS 进程隔离。

## 当前验证与待办

- 云端 Python 3.13.5：评分模块实际源码 Git blob 5430a0a7a7be9fbc52581e46cbd97a49fa13ad73，编译通过；使用合成 50-case 数据与最小 loader/replay fixtures 的隔离探针 19/19 通过，覆盖 Unicode 字符区间、非法投影、可信摘要、冻结篡改先于评分访问。不是整仓或实际共享指标核心测试。
- 新增仓库测试 `experiments/public_longmemeval/tests/test_v8_projected_oracle.py`，覆盖实际合成盲选到评分、三个排除类别、共享来源聚类、错误标签与冻结门禁。尚待执行。
- 待在同一 SHA 执行新增测试及原有 public-longmemeval-offline、core、postgres-live 等必要检查；保留原历史协议和全部 manifest pin。与 #56 的 oracle 可选 freeze 回调、两新增选证臂及 manifest 需同步复核。
- 真实开发投影与可信摘要尚不可访问；未执行真实开发/留出数据回放，不报新质量或延迟指标。未调用收费模型，CI 费用待核。

## 完整发言组选证的集成预检（未验收）

独立候选同步 #56 的两个完整发言组实验臂与 #57 的独立投影入口。仅在盲选和评分命令均显式传入 `--complete-turn-groups` 时启用两个实验臂；默认仍保持历史五臂、原冻结 schema 与指标。新模式冻结组选择器摘要和独立 schema，使用同一候选、预算、开发集与共享评分核心。评分前按同一显式模式重放；模式不匹配或组选择器摘要变化必须在访问评分投影前拒绝。保留旧 oracle 的 freeze callback 接口。本候选不得替代 #56/#57 的各自 CI 或实际授权数据验收；未运行真实评测、不启用生产策略。
