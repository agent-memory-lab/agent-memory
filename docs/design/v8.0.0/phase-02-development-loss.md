# V8-02、26、28 开发集选证与损失归因

2026-12-15 · [开发分支基线 d07fa8e0](https://github.com/agent-memory-lab/agent-memory/commit/d07fa8e088e90493de1cac5b201bf8881b6c0d52) · [冻结协议](../../../experiments/public_longmemeval/protocol/manifest.json)

## 本次要验证的判断

[原开发集回放](phase-02-window-replay.md)中，13 道正文未交齐的问题有 12 道能在原预算下交齐。当前仅在研究分支组合 [#56](https://github.com/agent-memory-lab/agent-memory/pull/56) 的完整发言分组、[#57](https://github.com/agent-memory-lab/agent-memory/pull/57) 的评测隔离与 [#58](https://github.com/agent-memory-lab/agent-memory/pull/58) 的顺序与汉字选证。三个来源均保留独立草案。解决联合评分器的两处冲突，补充冻结阶段坐标 0 被换成 false 时必须在读取标签前失败的测试。原来的五种策略保留，另五种只在显式打开对应实验时运行。

复查[候选追踪](https://github.com/agent-memory-lab/agent-memory/actions/runs/48724591706)归档 16491939242 与[历史对照](https://github.com/agent-memory-lab/agent-memory/actions/runs/48740835862)归档 16500620406 中的 Native 和 BM25。50 组有序候选共 2,568 窗，100 组交付，规范摘要与冻结记录 `b3292fa469ec5ef632d577ad41d94a757ba7e2a424e2b8e9566b99dfef423441` 一致。两次运行的数据准备摘要相同，核心版本不同，仅用于核对历史输入。新结果必须绑定同一代码提交。

## 复验

1. [专用工作流](../../../.github/workflows/v8-development-loss-replay.yml)仅在研究分支运行，核对数据版本、SHA-256 和开发 ID。解析开发集 50 题。非开发记录仅识别外层 ID 来排除，留出集不计分、不调参。
2. 生成盲选输入并移除原始文件。实际检索和跟踪各使用独立 SQLite 临时库，核对候选顺序、双方交付、预算和冻结摘要，再运行十种策略。单窗 512、总预算 2,048 估算内容 token、至多 10 项。
3. 冻结后独立获取同一版本，评分器重验冻结产物和开发 ID 才能使用评分信息。[逐题归因](../../../experiments/public_longmemeval/V8_LOSS_REPORT.md)按首个可证失败和并发原因分别汇总。储存、真正的 Reader 交付、理解和回答等没有独立观察时保持未知。只输出匿名数值报告和损失记录，不上传原文、问题、答案或标签文件。任何不匹配均中止。
4. [向量对照](../../../experiments/public_longmemeval/V8_DENSE_REPLAY.md)单独使用宿主冻结的查询和文档向量。对照词法召回、词法池内重排、独立向量召回与 RRF 融合。固定同一个阅读预算，逐项列新增窗口与被挤出的窗口。本次工作流不开启真实向量或模型调用。

在仓库根目录安装 Python 3.13 及开发依赖后可运行离线回归。开发集真实重放须核对同一提交的新工作流结果。验收前不得将历史、合成、真实开发集与独立评测混记。

```bash
python -m pytest -q experiments/public_longmemeval/tests
python -m experiments.public_longmemeval.v8_dense_replay --output dense-synthetic.json
```

手工二维向量案例中，融合补回同义改写证据，同时挤出一个原窗口。这验证了独立召回能够改变候选，实际净收益待测。未改默认检索或发布路径。回退时停止专用工作流并撤回实验入口。
