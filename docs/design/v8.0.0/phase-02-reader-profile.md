# V8-27b · 普通召回的 Reader 整包计数

`AgentMemory.local`、`from_plugin` 和构造器接受可选 `reader_profile`。单次 `recall` 可指定另外的宿主配置。两处配置都只能来自可信宿主，不能直接采用工具输入。未配置时保留原先 1,200 的默认召回预算和返回格式。

## 接入示例

下例接收 [ModelProfile](phase-02-chat-claims.md) 和宿主提供的真实模板渲染器、计数器、绑定校验器。渲染器返回交给目标模型的完整字符串，覆盖系统指令、工具与 schema、问题、证据、引用、角色分隔符及生成前缀。计数器应与实际分词路径一致，不能重复添加特殊 token。示例只准备输入，不进行模型调用。

```python
from hashlib import sha256
from agent_memory import AgentMemory
from agent_memory.reader import ReaderProfile
from agent_memory.retrieval.packing import ordered_bundle_evidence

async def prepare(path, question, profile, template, count_payload, approve_counter):
    def render(query, bundle):
        return template(
            system="Use only cited evidence.", tools=[], question=query,
            state=() if bundle is None else bundle.current_state,
            items=() if bundle is None else ordered_bundle_evidence(bundle),
            citations=() if bundle is None else bundle.citations,
        )

    reader = ReaderProfile(profile, render, count_payload, approve_counter)
    async with AgentMemory.local(path, reader_profile=reader) as memory:
        result = await memory.recall(question)
        payload = render(question, result)
        receipt = result.retrieval_metadata["reader_budget"]
        if sha256(payload.encode()).hexdigest() != receipt["payload_sha256"]:
            raise ValueError("reader rendering changed")
        return payload, receipt
```

## 约束和验证

- 回调必须同步、纯函数、无 I/O，不留存原文。空证据先渲染，剩余窗口等于总窗口扣除空包和预留输出。显式 `MemoryLimits` 与请求 `token_budget` 进一步限制证据增量。可用预算低于 64 时在检索前拒绝。
- 每次只发起一次召回。原打包器继续按自己的单位选证。宿主渲染器只接收通过终验的证据快照，不应把检索诊断放入模型输入。最终超出整包字节、窗口或证据预算时拒绝交付，不裁切、不重试。已有 lossless 计数器若因回执改变计数，拒绝交付。
- `retrieval_metadata["token_count_mode"]` 取 `exact` 或 `estimated`。前者依赖宿主在每次计数前后批准模型、模板与分词器绑定。仅在显式 `allow_estimate=True` 并省略计数器和绑定校验器时估算，不能保证真实窗口。原 `bundle.token_estimate` 保持打包器的口径。
- `reader_budget` 记录空包、证据预算、整包计数、预留输出、最大窗口与摘要。摘要仅用于比对本次报文，不能替代新的授权、实际服务回执或费用结算。模板或证据变化须重新核算。未测试真实模型的回答质量、费用或延迟。

```bash
python examples/v8_mvp.py
python -m pytest -q tests/test_v8_reader_profile.py tests/test_v8_mvp.py tests/test_lightweight_runtime.py tests/test_architecture.py tests/test_pipeline_delivery_guard.py tests/test_final_delivery_guard.py tests/test_model_input_budget.py tests/test_contextual_memory.py tests/test_registered_fact_lookup.py
```
