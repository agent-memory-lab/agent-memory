# v8.0.0 任务台账 — revision 1

| ID | 能力或验收 | 状态 | 证据与剩余工作 |
| --- | --- | --- | --- |
| V8-01 | 冻结数据/基线恢复 | BLOCKED | 固定 SHA 已记录，真实 raw/独立联网云及实时账本未确认 |
| V8-02 | Anchored Portfolio / 精确预算 oracle | RESEARCH_PENDING_REAL_RUN | 前序研究补丁及验收 overlay；不是本分支代码，不宣称新分数 |
| V8-03 | 预算感知多轮检索 | ISOLATED_CONTRACT_PASS | 真实循环源码的 13/13 替身合同测试；250 个分配随机实例 |
| V8-04 | 真实 SQLite 集成和擦除守卫 | TEST_PREPARED | tests/test_v8_wave_budget_integration.py；研究时尚未运行 |
| V8-05 | 四时态、实体关系与 Query Compiler | TODO | 继承 V7，不重新实现既有权限/历史机制 |
| V8-06 | Evidence Sufficiency / 补查策略 | TODO | 开放需求、冲突、精度、closed-world 与 QA 配对 |
| V8-07 | 长期问题/证书/Delta/proof-only | TODO | 真实业务效果与成本、依赖失效和恢复 |
| V8-08 | PG 派生索引模型与内容隔离/发布 fence | RESEARCH_PENDING_REAL_PG | 独立修复，禁止混入 P1 消融 |
| V8-09 | 公共 QA 与竞品同协议比较 | BLOCKED | 四个最终目标、成本/P95、鲁棒性均未验收 |
| V8-10 | Learned Memory Policy | TODO | 真实质量闭环后验证 SFT/GRPO |

历史版本和任务状态保留。ISOLATED_CONTRACT_PASS 不等于 ENGINEERING_VALIDATED；没有真实端到端分数则保持 null，不将该表标为正式发布。
