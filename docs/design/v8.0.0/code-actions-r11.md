# 修订 11 · 代码变更与保留边界

[架构](architecture-r11.md) · [原 46 项清单](code-actions-r10.md) · [回归](runtime-r11-validation.md)

下表只更新本轮涉及的项。未列项沿用修订 10。没有整体删除旧 API、存量表、专用证明路径或历史索引。

| 原编号 | 本次实施 | 保留与下一步 |
| --- | --- | --- |
| O01、O03 | [SDK](../../../packages/python-sdk/src/agent_memory_sdk/client.py) 增加进程内绑定，原生召回和可信归并复用已配置运行时 | 远端 MCP 保留授权边界，不接受任意宿主对象。继续核对跨进程重试和恢复 |
| O10、O11 | [执行器](../../../src/agent_memory/model_execution.py) 接入五角色端口，逐次检查权限、限额、超时和版本 | 仅核对端口能报告的用量。真实云端计费、不同模板和推理消耗待校准 |
| N01、O04、O05 | [联合搜索](../../../src/agent_memory/retrieval/joint_selection.py) 与[完整事件优先](../../../src/agent_memory/retrieval/joint_packing.py) 接入受管打包 | 保留原排序、配额及终验。跨窗口对齐、语义条件和补查仍待验收 |
| O12、M07 | [开放生成器](../../../src/agent_memory/consolidation/model_extraction.py) 与三种模式共用原文和审查机制 | 只接受单个 JSON 对象或完整 JSON 围栏，拒绝重复键和含混包装。修复重试和实体合并后续独立验证 |
| D10 | [SQLite](../../../src/agent_memory/sqlite.py) 按键和版本分页，替换逐记录读取版本历史的查询 | 保持租户边界和原事务。尚未消除全范围依赖扫描，PostgreSQL 优化单独复核 |
| O17 | [长期问题服务](../../../src/agent_memory/derived/question_service.py) 收紧旧证明复用条件 | 保留全量清点，先测复用正确性，再比较摊销成本 |
| O18、K06 | [QA 归因](../../../experiments/public_longmemeval/v8_qa_attribution.py) 和[成对回放](../../../experiments/public_longmemeval/v8_policy_replay.py) 核对冻结记录 | 保留固定分母与独立评委。不能把执行成功率用作模型正确率，未启用线上学习 |

## 回滚原则

普通请求不传 `joint_focus` 即保留原有排序。显式模型执行器可从宿主配置中移除，原生确定性路径仍可运行。不能因停用新端口而放宽来源处理权限。旧证明遇到授权间隙须重新验证，不能回退到直接复用。
