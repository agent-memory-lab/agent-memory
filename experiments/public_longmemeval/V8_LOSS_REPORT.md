# V8-26　开发集逐题损失归因

本命令只在离线评测端运行。输入为已冻结的 `v8_window_oracle` 逐题报告，也可读取 `v8-projected-development-oracle/1`。评测端应单独保存可信摘要，禁止挂载原始材料、留出集或答案。请勿把报告或诊断字段返回选择器。

```bash
python -m experiments.public_longmemeval.v8_loss_report \
  --oracle "$REPORT" --oracle-sha256 "$REPORT_SHA256" \
  --output "$NEW_REPORT"
```

命令核对报告摘要、数据版本、冻结的 Native 与 BM25 对照摘要和 50 个中立开发编号。旧报告只给出被排除题的分类数量，因此只有全部排除项都明确标为拒答题时，才可把剩余编号归为拒答题。存在缺失、不可用等混合排除项时拒绝归因。报告摘要应来自已验证的上游运行记录，命令本身不重跑检索或验证数据来源。

每题保留最早可证实的失败层、全部失败层、原因、完整轮次数差异和拒答类别。层结果为 `true`、`false` 或 `null`。汇总分列 `passed`、`observed` 和 `unknown`。L0 覆盖全部开发题，L1 至 L5 只统计有标注正文的题。未见失败不代表回答正确。

| 层 | 可判定的范围 |
| --- | --- |
| L0 | 需独立核验存储正文、版本、来源和可见性 |
| L1 | Native 候选池是否覆盖全部标注轮次 |
| L2 | 有可用证据却未交齐时区分整窗预算约束与可行组合遗漏。缺失的候选不重复归咎于选证。摘录有可能超过整窗上界 |
| L3 | 需核对序列化后的实际 Reader 输入。检索交付片段无法证明发生了二次裁剪 |
| L4 | 需独立核对模型读出的主体、时间、限定词和值 |
| L5 | 仅在读数正确且判分无争议时归因。端到端答题结果按已观察的独立判分另计 |

## 额外观测

可同时提供 `--checks "$CHECKS" --checks-sha256 "$CHECKS_SHA256"`。文件采用 `v8-native-case-checks/1`，顶层字段固定为 `schema`、`split`（development）、`arm`（native）、`oracle_sha256`、`rows`。rows 用中立开发编号作键。每题包含独立复核记录的 `receipt_sha256` 及至少一项布尔观察值。缺失项省略，不能用 false 代替未知。

- `storage_matches`、`delivery_matches`、`reading_correct` 分别对应 L0、L3、L4。
- `answer_correct`、`refused`、`judge_disputed` 分别表示判对、实际拒答和存在裁判争议。争议题不参与正确率分母。
- `unauthorized_delivery` 单列越权交付。上述字段需由独立复核提供，本命令仅记录其摘要和标记。

输出不含问答原文。Native 与 BM25、全部轮次选证与 Native 的改善和退化按完整轮次数逐题比较。它们不代表回答准确率或统计显著性。命令不调用模型，也不签发质量验收结果。

## 版本 2：可行性与选择损失分离

原 /1 输出保留用于历史复算；`--report-version 2` 仅接收不含额外观测的已校验 oracle。开发回放同时导出 loss.json 和 loss-v2.json，选证策略、候选和冻结协议不变。L2 仅在整窗能交齐或实际已选齐时记 true；整窗装不下不证明片段不可行，故为 null。其证明范围是估算正文 token，不是最终 Reader 模板 token。L3 在可行整窗上界严格大于实际完整交付轮次时记 false，即使同时缺少候选；选齐也不能证明实际 Reader 收到，故 L3 不自动记 true。selection_complete、whole_window_feasible、feasible_selection_gap 与 reader_delivery_verified 独立登记。/2 不接受仅含摘要的 /1 额外观测；真实回执与判分绑定另行验收。无正式 QA、留出集或付费调用。
