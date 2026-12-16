# Local model adapters

Optional E5 embedding, tokenizer and Qwen3 final-logit adapters. Import performs no
model download, execution or network request. Model artifacts must be installed
explicitly and verified before loading from local files.
No provider processing permission or production promotion is granted by installation.

## E5 CPU embeddings

Install `python -m pip install -e 'packages/local-models[e5]'`. Provision
`model.onnx` and `tokenizer.json` together from the [pinned E5-small-v2 revision](https://huggingface.co/intfloat/e5-small-v2/tree/dca8b1a9dae0d4575df2bf423a5edb485a431236).
The adapter verifies both SHA-256 digests and runs on CPU only. It computes
attention-masked mean pooling and returns 384-dimensional L2-normalized vectors.

The host supplies the approved directory and an async `authorize` callback
that checks the exact deployment, route and prefixed text at dispatch.

```python
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory_local_models.e5 import E5SmallV2, SPEC

binding = ModelBinding(
    task="embedding", endpoint="local", adapter_id="e5", adapter=E5SmallV2(model_dir),
    max_batch=8, context_tokens=4096, max_output_tokens=0, count_mode="exact",
)
runtime = ModelRuntime(
    ModelRouter([binding]), authorize=authorize,
    count_input=lambda selected, args: selected.adapter.count_tokens(args[0]),
)
route = RouteRequest(
    task="embedding", endpoint="local", authorized_ids={"e5"}, batch_size=8,
    input_tokens=4096, output_tokens=0, min_count_mode="exact",
)
encoder = runtime.bind_semantic(route, SPEC, document_prefix="passage: ", query_prefix="query: ")
```

Use `encoder.vector_spec()` for the index so the deployment and prefixes
participate in its identity. Pass unprefixed text to the bound encoder.
Each text is capped at 65,536 characters and 512 tokens including the prefix
and special tokens. The 4,096-token reservation covers a batch of up to eight
inputs. Oversized input rejects the batch before inference, without truncation.
Only one inference may be active per adapter, including after caller timeout.

## Transformers inference

The base package supports offline contracts without heavy inference dependencies.
Install the inference extra only in a host that explicitly uses its adapters:

```sh
python -m pip install -e 'packages/local-models[inference]'
```

Runtime integration, pinned model records and validation are recorded in the
v7.1 implementation ledger. The core package retains zero third-party runtime dependencies.

`LocalQwenReranker` loads a hash-approved local Qwen3 snapshot and returns actual
final yes/no logits for `FinalTokenPairScorer`. It rejects token overflow and
limits batch work; cancelled callers cannot queue more work behind an unfinished
inference. `LocalTransformerChat` owns rendering and actual local generation;
wrap it in `TokenBudgetPort` with its counter and binding verifier for exact
input/output reservation. These local APIs currently use the approved Qwen3
path, not arbitrary remote runtimes. Importing this package remains inert.

Run the authored inference probe only after provisioning and approving artifacts:

```sh
python -m agent_memory_local_models.smoke \
  --directory /absolute/path/to/approved/snapshot \
  --manifest-sha256 APPROVED_SHA256 \
  --output /tmp/reranker-smoke.json
```

The [publisher's fixed template](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B)
is applied as separately tokenized prefix/body/suffix. Scores are logit margins;
probabilities are telemetry, not calibrated confidence or proof of memory truth.
Installation/probing does not enable the core feature gate or grant source rights.
Real gold, calibration and whole-cost observations are still needed for promotion.

Offline adapter contracts run without model dependencies or weights. Actual
inference tests additionally require an approved `AGENT_MEMORY_LOCAL_RERANKER_DIR`:

```sh
python -m pytest packages/local-models/tests
AGENT_MEMORY_LOCAL_RERANKER_DIR=/absolute/path/to/approved/snapshot \
  python -m pytest packages/local-models/tests
```
