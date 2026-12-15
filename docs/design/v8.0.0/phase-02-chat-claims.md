# V8-27 普通声明的模型适配

2026-12-15 · [模型接口](../../../src/agent_memory/chat.py) · [抽取入口](../../../src/agent_memory/chat_claims.py) · [双库用例](../../../tests/test_v8_chat_claims.py)

这里说明普通用户消息的声明抽取。普通召回见 [Reader 整包计数](phase-02-reader-profile.md)。默认无模型模式保持原样。申请受控读取、预算预留、审批或本地权重校验的任务，继续使用原有密封输入和治理路径。下述入口不授予外发权限，宿主须预先批准收件端和数据范围，并在传输端执行实际费用限制。

## 宿主接入

示例接收宿主提供的异步传输、目标模板计数器、绑定校验器和同步回执处理函数。示例域名不可路由。没有默认网络调用、凭据发现或自动重试。

```python
from agent_memory import build_local_kernel
from agent_memory.chat import BufferedChatModel, ModelCapabilities, ModelProfile
from agent_memory.chat_claims import ChatClaimGenerator

def make_kernel(path, send, observe, count_payload, approve_counter):
    profile = ModelProfile(
        provider="openai-compatible", base_url="https://host.invalid/v1",
        model="approved-alias", capabilities=ModelCapabilities(native_schema=True),
        context_tokens=8192, output_tokens=512,
        tokenizer_revision="host-vocab-1", template_revision="host-template-1",
    )
    chat = BufferedChatModel(profile, send, observe, count_payload, approve_counter)
    generator = ChatClaimGenerator(chat, keys=("drink", "home_city"))
    return build_local_kernel(path, extractor=generator.extractor())
```

- `send(url, body, *, timeout_seconds, max_response_bytes)` 接收最终不可变字节，返回完整响应字节。宿主在传输端添加鉴权，拒绝重定向和非成功状态，限制读取长度并响应取消。不在模型配置里传密钥。普通模型仅收到系统任务、字段约束和用户消息正文。
- `openai-compatible` 使用 `/v1/chat/completions`、`max_completion_tokens` 和单条完整回答。改用本地服务时将 provider、base_url、模型名和真实模板配置共同切换。比如 `ollama` 与 `http://127.0.0.1:11434` 组合走 `/api/chat`，设置上下文与输出预算，关闭流式、截断和滑窗。
- 默认要求宿主提供 `count_payload(packet_json)`，按实际服务模板对整包输入计数，含系统消息、JSON Schema 和生成前缀。`approve_counter(profile, count_payload)` 在计数前后都要返回 True。输入与预留输出合计超窗则不发送。服务报告的输入 token 与精确计数不符时拒绝结果。计数器不可用时须显式配置 `allow_estimate=True` 并省略两项回调，回执标为 `estimated`，不能据此宣称精确控窗。
- 仅当宿主配置 `ModelCapabilities(native_schema=False, allow_validated_text=True)` 时才将 schema 放进提示词。两种模式都执行本地 JSON、字段白名单、来源、语气和原有准入检查。模型不能更改范围或指定来源身份。字面出现无法证明事实语义。
- 每次尝试由 `observe(receipt)` 接收一次不含原文的回执，记录请求配置、服务返回的模型标识、观测时间、调用耗时、结构化模式、计数口径、实际用量、是否已发出和错误原因。模型标签不保证权重不可变。费用未知为 None。实际声明接纳结果另查入库回执的 extraction 字段。超时后不假设远端已停止或免于计费。

## 复核

Python 3.13，使用隔离测试库，配置 PostgreSQL 适配器和 `AGENT_MEMORY_TEST_POSTGRES_DSN`。用模拟传输测试两种报文。单独运行既有 Ollama 回环测试不涉及真实推理。

```bash
python -m pytest -q tests/test_v8_chat_claims.py tests/test_architecture.py tests/test_source_bound_trajectory.py tests/test_trajectory_extraction.py tests/test_extraction_diagnostics.py tests/test_unified_memory.py tests/test_model_extraction.py tests/test_ollama_port_v7.py tests/test_model_input_budget.py
```

真实模型跨版本成功率、服务实际用量与 Reader 整包计数的一致性、调用费用和 P95 仍待验收。没有更改默认配置或数据库结构，移除宿主注入即可停用。

结构不合法或键超出宿主允许的集合时拒绝整个响应。结构合法时，单条值缺乏引文支持或同槽出现歧义由准入层逐条拒绝，保留无关的有效声明和原始事件。超时或取消后即使传输层返回迟到的合法响应，也不能写入。超时后远端仍可能继续执行。

## 本批联合验证

在 d07fa8e0 上组合 V8-23、24、27，Python 3.13.5 和 SQLite、临时 PostgreSQL 16.2 的以下命令通过 326 项，包括 43 项模型适配测试。离线实验另计 218 项通过，2 项缺少可选样本跳过。重复执行的测试不叠加。

```bash
python examples/v8_mvp.py
python -m pytest -q tests/test_v8_claim_source_value.py tests/test_v8_empty_lexical_query.py tests/test_v8_chat_claims.py tests/test_v8_event_retry.py tests/test_registered_fact_lookup.py tests/test_extraction_diagnostics.py tests/test_source_bound_trajectory.py tests/test_trajectory_extraction.py tests/test_unified_memory.py tests/test_architecture.py tests/test_lexical_analyzer.py tests/test_sqlite_lexical_index.py tests/test_lexical_retrieval.py
python -X warn_default_encoding -W error::EncodingWarning -W error::ResourceWarning -m pytest -q -rs experiments/public_longmemeval/tests
```


## 修订 10 统一入口集成（待本提交 CI）

旧路径的 `observe()` 委托 `remember()`，默认事件类型是 `agent.memory`；普通聊天抽取器只接收 `user.message`。显式 `await memory.observe(message, event_type="user.message", actor="user", idempotency_key=key)` 复用普通事件入口；不指定时保留原默认。类型化抽取禁止同时指定 event_type。新测试覆盖默认无调用、显式抽取、旧新入口重试、同键异类型拒绝、擦除后重放及类型化路径参数冲突，待当前 SHA 的 SQLite/真实 PostgreSQL CI。无真实服务调用、无付费实验。

```bash
python examples/v8_mvp.py
python examples/v8_runtime.py
python -m pytest -q tests/test_v8_chat_claims.py tests/test_v8_reader_profile.py tests/test_v8_runtime_spine.py tests/test_v8_hybrid_routing.py tests/test_v8_model_routing.py tests/test_v8_extraction_modes.py tests/test_v8_claim_source_value.py tests/test_v8_empty_lexical_query.py tests/test_v8_event_retry.py tests/test_architecture.py
```

保留 R10 原有显式混合召回与终验要求、固定 packing 策略、三种抽取模式及 Reader 预算校验。回退时先停止显式用户消息调用并停用 ReaderProfile；旧 remember 和无模型默认路径不变。这里不声称真实模型成绩或统一所有模型配置结构。
