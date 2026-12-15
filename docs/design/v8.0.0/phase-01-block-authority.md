# V8-25b2 块授权、精确删除和审计回执

2026-12-15 · [基线 d07fa8e0](https://github.com/agent-memory-lab/agent-memory/commit/d07fa8e088e90493de1cac5b201bf8881b6c0d52) · [双库测试](../../../tests/test_v8_exact_block_store.py) · [MCP 测试](../../../tests/test_v8_block_authority.py)

## 现象和验收

旧版从会话请求擦除可见的租户块，两库均报告影响 0 项，租户复读依然可见。开启审计时零影响也记为成功。另一个反例把事件 ID 传给块删除工具，底层通用删除会影响同分区事件。

- 写入共享块需要宿主在可信上下文显式授权目标层级。读到父级的块不扩大删除权限。写入授权与擦除授权独立，不接受工具自行指定的权限。
- 删除只能作用于请求上下文的精确分区。宿主必须独立核定目标分区和权限后才可在该分区发起请求。不要从用户传入的块 ID 推导授权。跨分区、已移除、类型错误、身份歧义、重复归档统一返回 `outcome=not_applied` 和零影响，避免泄露其他分区的记录。成功为 `applied`。不能把未执行视为已完成擦除。
- SQLite 和 PostgreSQL 在同一受保护写事务中先核对目标。未命中时不执行通用级联或写入清理日志。命中仍走原依赖与恢复日志路径，归档后的目标可以继续擦除。审计指纹区分块选择器和通用请求，签名状态新增 `not_applied`。既有普通删除的审计状态不变。
- 整分区归档需要 `can_archive_all=True` 或既有的 `can_erase=True`。擦除始终要求 `can_erase=True`。新授权仅由可信宿主设置，没有新增可由 HTTP 调用方自行声明的请求头。
- MCP 写入正文与检索文字最多 32,000 字符，写入元数据最多 64,000 个 UTF-8 序列化字节。通用删除 ID 和块事件 ID 每次最多 256 个，单项最多 256 字符。检索 token_budget 上限 65,536。调用者原有默认预算不变。

```python
from agent_memory.domain import ScopeLevel
from agent_memory.mcp import MCPRequestContext

# 仅在宿主确认此会话有权写入用户级块时设置。
writer = MCPRequestContext(scope, shared_block_levels=frozenset({ScopeLevel.USER}))
# 由宿主单独验证过的用户级身份。该授权不从 writer 继承。
eraser = MCPRequestContext(verified_user_scope, can_erase=True)
```

## 复现及范围

在 Python 3.13.5、SQLite、隔离 PostgreSQL 16.2 与 pgvector 环境，配置测试专用 AGENT_MEMORY_TEST_POSTGRES_DSN，安装项目、MCP Server、Python SDK 和 PostgreSQL 适配器。新增的 13 个接口反例在原提交全部失败。变更后同 13 个用例全部通过。连同 8 项存储契约和已有回归，共 290 项通过，0 项跳过，含并发重试、失败回滚、级联、HTTP 与审计验签。下列命令中包含新增用例。

```bash
python examples/v8_mvp.py
python -m pytest -q tests/test_v8_block_authority.py tests/test_v8_exact_block_store.py tests/test_block_dependency_contract.py tests/test_memory_blocks.py tests/test_memory_block_evidence.py tests/test_deletion_audit.py tests/test_v8_event_retry.py tests/test_architecture.py packages/python-sdk/tests/test_embedded_contract.py packages/python-sdk/tests/test_forget_argument_validation.py packages/mcp-server/tests/test_tool_contract.py packages/mcp-server/tests/test_contract.py packages/mcp-server/tests/test_block_dependency_http.py
```

本批覆盖块写入和删除、整域归档权限及上述 MCP 边界。现有 metadata 声明、提案的范围约定未改。未承诺介质物理清除、外部副本删除或覆盖所有历史备份的跨类型 ID 复用。自定义仓储如需通过 MemoryKernel 删除块，应实现 `guarded_forget_block` 并保持同一事务内的精确判定。未实现时停止执行，不退回通用删除。审计读端先支持新枚举，回退前保留验签能力，暂停共享写入和块删除，不能重试成更宽范围的通用删除。

## 追加复核

可变列表在等待审计回执写入时可能改变。签名前校验并复制目标 ID，确保执行与签名绑定同一批记录。显式的空白块 ID 在写入时拒绝，省略 ID 仍可自动分配。跨类型 ID 碰撞仍按不执行处理，不将其表述为擦除成功。本次追加的 7 项双库回归包括定向审计、修改调用方输入和空白 ID。以下 188 项全部通过，含与首轮重叠的用例，不与 290 项相加。

```bash
python -m pytest -q tests/test_v8_block_authority.py tests/test_v8_exact_block_store.py tests/test_deletion_audit.py tests/test_memory_blocks.py tests/test_proposal_payload_erasure.py packages/python-sdk/tests/test_embedded_contract.py packages/python-sdk/tests/test_forget_argument_validation.py packages/mcp-server/tests/test_tool_contract.py
```

## 嵌入式写入兼容性

已有调用方会在 `memory_ingest` 传入旧字段 `tenant_id`。嵌入式 `call_tool` 在参数校验前丢弃该字段，仍只使用认证上下文确定租户和操作者。传输层和公开参数校验继续拒绝未知字段。其他越权参数、超长内容保留拒绝行为。

在云端 SQLite 和 PostgreSQL 上，原有兼容用例与新增双库用例在修复前均失败，修复后 3 项通过。复核实际数据归属、不同提示值的幂等重试和擦除行为。MVP 示例通过。以下扩大回归 193 项通过，包含前述用例。

```bash
python -m pytest -q tests/test_plugin_integrations.py tests/test_v8_block_authority.py tests/test_v8_exact_block_store.py tests/test_deletion_audit.py tests/test_memory_blocks.py tests/test_proposal_payload_erasure.py packages/python-sdk/tests/test_embedded_contract.py packages/python-sdk/tests/test_forget_argument_validation.py packages/mcp-server/tests/test_tool_contract.py
```
