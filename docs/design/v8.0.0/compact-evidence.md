# V8 · 预算选证与 Reader 诊断

2026-12-16。默认召回不变。用 [E5 示例](../../../examples/v8_e5_recall.py) 注册同一 SQLite 完整事件索引后，可用 `RetrievalNeeds(primary="dense")` 单独运行语义召回。自动选证按问题构造，不向候选检索器提供评分标签。

```python
from agent_memory.retrieval.adaptive import RetrievalNeeds
from agent_memory.retrieval.joint_packing import JointFocus

pipeline = adaptive.as_recall_pipeline(
    select_needs=lambda q: RetrievalNeeds(primary="hybrid", joint_focus=JointFocus.from_query(q.text))
)
```

### 选择边界

- 显式 `JointFocus(groups, compact=True)` 复用现有约束搜索，按覆盖、保守成本、条数和排名选出完整事件。覆盖不全或搜索发生剪枝时回到原排序。成本合并字符和估算 token，最优性仅适用于给定候选与成本。停止发生于打包阶段，未减少候选召回调用。
- 自动模式只在普通完整事件前缀超过剩余估算预算一半且能放下时尝试精简。保留头部、各路首位、低成本事件以及与关注点相交且含限定提示的事件。只对可观察的词面覆盖求解。按时间恢复交付顺序，保留引用和最终权限复查。提示词可能漏掉隐含更正或跨事件指代，不能证明事实完整、有效或缺失。joint_pruned 统计候选列表缩减，含原本排在名额之外的候选。
- 可用 [decompose_query](../../../src/agent_memory/retrieval/requirements_focus.py) 调用一次宿主授权的 Reader。适配器只收问题和空证据，输出 JSON 数组，每项提供问题原文 quote 和同义词列表 aliases。格式或原文核对失败时退回词面提示，授权与调用异常上抛。候选别名不能作为事实。该接口已做契约测试，四组实测使用词面提示。
- [LiveAliasResolver](../../../src/agent_memory/consolidation/entity_aliases.py) 接入 EntityRetrieverPlugin，每次读取宿主最新授权别名，不缓存。歧义不自动合并。宿主仍须提供完整增量数据、撤回记录与实体索引。未建立通用自动实体图谱。
- [index.observe](../../../src/agent_memory/retrieval/sqlite_semantic.py) 显式接收同库同域 memory、原文、编码器及幂等键。原文提交后编码。失败通过 IndexingFailed.receipt 暴露已提交记录，可按相同幂等键重试。无后台全库回填或自动外发。

### 固定开发集与反例

[首轮实验](https://github.com/agent-memory-lab/agent-memory/actions/runs/49782232160)在 16 道英文合成题中将内容估算降至 1680 token，却仅交齐 10 题。按此失败改动了停止条件，故下表属于同集开发回归。每路最多 8 条，最终最多 3 条、1024 估算内容 token。混合与联合按题核对候选 ID 集。共 28 条事件，20 个必需事件，未使用独立留出集。

[修订后实测及运行配置](https://github.com/agent-memory-lab/agent-memory/actions/runs/49782616005)使用真实 E5 和 google/flan-t5-small（0fc9ddf78a1e988dac52e2dac162b0ede4fd74ab）。Reader 上限 512 输入、48 输出，超限不截断，按固定分母记录。输入总量仅累计实际运行的题。答案词项齐全且必需原文交齐才计命中，不能识别语义矛盾。正式 QA 准确率未测。

| 策略 | 交齐 /16 | 内容估算 | 超限 | 实际 Reader 输入合计 | 有证据且答案词项齐全 /16 |
|---|---:|---:|---:|---:|---:|
| 词法 | 12 | 3902 | 3 | 1862 | 4 |
| Dense | 16 | 7514 | 6 | 2951 | 6 |
| Hybrid | 16 | 6641 | 4 | 3318 | 6 |
| Hybrid + 联合选证 | 16 | 4522 | 0 | 4534 | 8 |

同一开发集的内容估算减少 31.9%，实际生成请求从 12 增至 16，无法据此宣称总推理费用下降。联合组 8 题未命中全部答案词项。对照同时改变了选证与时间排序，尚未隔离两者贡献。

复现使用 Python 3.13、NumPy 2.2.6、ONNX Runtime 1.22.1、tokenizers 0.21.4、CPU torch 2.7.1、transformers 4.53.2、sentencepiece 0.2.1。按 local-models 文档部署 E5，Reader 目录提供标准 safetensors、配置、分词器与记录版本的 revision 文件。模型由宿主离线提供。常规 CI 验证四路检索，Reader 单独运行。

```sh
export PYTHONPATH=src:packages/local-models/src PYTHONHASHSEED=0
python examples/v8_e5_recall.py "$E5_DIR" --reader-dir "$FLAN_DIR"
python examples/v8_multilingual.py "$MULTILINGUAL_DIR"
```

[跨语言验证](https://github.com/agent-memory-lab/agent-memory/actions/runs/49783293698)使用 intfloat/multilingual-e5-small 修订 614241f622f53c4eeff9890bdc4f31cfecc418b3。把 onnx/model.onnx 与 tokenizer.json 放到同一目录，使用 MultilingualE5Small 和 MULTILINGUAL_SPEC。三条中英法合成事件跨语言 Top-1 为 2/3。未查明未命中的原因，勿按英文模型的代际复用向量。

## 终验后的最小原文集合

[示例](../../../examples/v8_minimum_evidence.py) · [选择器](../../../src/agent_memory/retrieval/minimum_evidence.py) · [回归](../../../tests/test_v8_minimum_evidence.py)

运行 `PYTHONPATH=src python examples/v8_minimum_evidence.py`。合成营业时间案例中，原始登记、更正日期和节假日例外共同构成一组证据。整条事件输入估算 308 token，预算 200 时交付 159；擦除更正并重新召回后不交付。使用仓库估算器，未运行生成模型。

在一次新的、经过终验的普通事件召回后同步调用 `minimum_evidence`。宿主把每个必需前提写成一组可替代方案，每个方案内的多个 SourceEvidence 必须同时出现。使用字符半开区间、完整来源长度和原文 SHA-256 绑定坐标。需一并保留的更正、时间条件、否定、例外由可信宿主放在同一个方案内。已有依赖组、状态、未经索引绑定的片段和混合类型不接受二次裁剪。不得从不可信调用方接收声称已终验的 bundle。

每个前提取一个方案。同源重叠或相邻片段取并集，按事件发生时间、ID 和原文位置交付。对最终 JSON 整包计数，包括问题和逐段引用。先最小化计数，再最小化片段数和坐标顺序。输入预算须提前扣除输出预留，宿主的同步计数器须纳入实际模板并与发送方式一致。若只用估算器，最小性仅针对估算值。

`covered` 只表示给定快照和已声明方案的结构覆盖。宿主遗漏前提、切错范围或提出互相矛盾的方案仍可能导致错误。最多 16 个前提、每项 16 个方案、每方案 16 个片段。默认累计展开 1024 次，超限返回 `search_limit`，来源不足返回 `missing_premise`，所有完整方案均不满足片段或输入预算返回 `over_budget`，三者均无 prompt。数据变化后必须重新召回和选证。未接管默认组包和外发，停用此函数即可回退。

### 待验收边界：候选预算与 Reader 预算

本入口在普通事件组包之后选择。若整条事件在首次组包因预算被丢弃，即使原文中存在可装入 Reader 的短证据，当前入口也不能恢复该事件。新增回归对同一候选比较窄组包与宽组包（不涉及真实 Reader 或数据集标签）。`missing_premise` 仅表示输入 bundle 中没有声明方案，不能证明数据库缺证或 Reader 预算不可行。后续必须对同一授权候选快照实施独立的候选读取上限与 Reader 整包预算，并在模型发送前重新核对来源修订、授权与时间状态。当前 prompt 未显式携带事件发生时间，不能以原文片段或排序替代历史语义；历史/并发终验及真实问答仍待验。此入口保持显式试用。

### 长事件窗口与交付前复核

同一事件的多个索引窗口须各有引用，且修订、原文长度、发生时间一致。仅合并相邻或重叠内容一致的窗口。窗口之间缺失一个字符也不能支持跨缺口的连续引文。若宿主分别声明缺口两端的证据，则按两段计费并保留绝对坐标。窗口来自本次已授权召回，不能据此补读其余原文。

对当前查询，在交付前调用 `await guarded_minimum_evidence(repository, query, bundle, premises, count_input=counter, input_budget=budget, item_limit=limit)`。计数器必须在可信域内同步执行。选优后用原生仓库重新核验整个候选包，任何候选或引用变化均返回 `delivery_changed`，无 prompt，需重新召回。未获终验或历史查询抛错。此检查覆盖计数期间的擦除，不保证返回后的外发原子性，也不检查新写入但未召回的更正。勿缓存后延迟发送。

### 一次调用完成当前事件问答

使用 [CPU 示例](../../../examples/v8_evidence_answer.py) 中绑定的 Reader。宿主在写入时记录完整、唯一的引文，以下引用保留了节假日例外。歧义、空串和缺失引文会抛错。也可显式构造绝对区间，原始文本与记录 ID 必须来自同一次写入。

```python
from agent_memory.retrieval.evidence import SourceEvidence

text = "Atlas opens Friday, except holidays. Filing history follows."
receipt = await memory.observe(text)
whole = SourceEvidence.from_quote(receipt.event_id, text)
hours = SourceEvidence.from_quote(receipt.event_id, text, "Atlas opens Friday, except holidays.")
result = await memory.answer_from_evidence(
    "When is Atlas open?", (((whole,), (hours,)),), reader=reader,
)
```

- 候选召回使用会话 MemoryLimits，已配置的检索管道仍然生效。原生单问题首次无候选时最多用问题中的四个内容词各补查四条，受原召回上限约束，经原生授权和排序。候选查询不接收前提 ID 和标准答案。补查可能增加读取耗时。过早丢弃的候选仍无法恢复。
- Reader 来自 `ModelRuntime.bind`。适配器收到 `(完整 JSON 字符串, (), allowance)`，返回一次调用的 ReaderAssessment。选证和发送使用相同适配器的本地整包计数器，模板、问题和引用均计费，输出及推理另留额度。计数漂移、拒绝授权或超限抛错，不重试。模型授权后、回答交付前分别在原生库复核。外部独有内容不能获得原生验证。
- `answered` 返回模型建议及宿主从交付原文生成的引用。引用证明输入来源，不能证明生成语句正确。空答或报告缺口返回 `abstained`。复核发现变化返回 `delivery_changed`，保留已发生的调用与用量，清空答案和引用。实际用量未知时保持空值。计数与调用之间的最终检查无法撤回已发请求，也不证明未读新更正不存在。
- 此接口仅用于当前独立事件。历史、注册事实、集合穷尽及状态冲突沿用原有专用路径。默认 recall 不变。停止使用新入口即可回退。

运行 `PYTHONPATH=src python examples/v8_evidence_answer.py "$FLAN_DIR"`。四个合成场景分别只允许整条事件，或允许整条与完整短引文二选一。两路使用相同 SQLite 事件及本地 FLAN，预算 512 输入和 48 输出。不截断、不作正确率推断。示例输出仅适用于合成内容。

#### 小模型的原文抽取

[首轮 FLAN 运行](https://github.com/agent-memory-lab/agent-memory/actions/runs/50010322193)中，最小片段四题均可发送，但三次只返回空数组。增加可选 ExtractiveEvidenceReader。宿主保留 ID、修订和坐标，仅将问题与已选原文排成文本。计数器必须使用与发送相同的 `binding.adapter.render(packet)`，计入模板。两种模板对照均要求非空且匹配一段引文，记录拒答的消耗。该检查能过滤复制的定位信息或无依据文本，不能证明语义正确、回答完整或已保留所有例外。跨证据综合、日期计算等需要其他适配器。

[同事件复测](https://github.com/agent-memory-lab/agent-memory/actions/runs/50010885439)中短引文四次调用，JSON 模板输入 589 token，文本模板 113 token。后者末题只答 Friday，原文含节假日例外。抽取适配器现要求提供同步本地 `count_output`。命中限定词或有多段必要引文时，宿主按顺序返回原文，保留 `reader_answer` 并用 `answer_source` 区分 reader 与 evidence。若全文超出答案预算或 8192 字节，返回 `incomplete_answer`，不给出残缺答案。实际生成用量只计模型，宿主引用不计作生成。提示词表有遗漏，因此仍须逐题核对限定条件。原文是数据，展示时须按不可信内容处理。

### 从问题和候选事件生成证据提案

```python
result = await memory.answer_from_evidence(question, reader=reader, discover=True)
if result.status == "proposed":
    review(result.answer, result.citations, result.reader_answer)
```

自动模式与手工前提互斥。它只看当前问题和授权后的事件，要求完整原文或无缺口的同版本窗口。先检查问题中的主体和分项，再保留同一主体下更具体的单项匹配、并列候选和带修订或限制条件的记录。跨事件补齐分项只允许沿共同专名关联一次。原值和修订值同时被问到时，需要先有原始陈述，再有变更。每条入选事件都必须交付，整条原文和带定位的句组可互相替换。搜索使用实际 Reader 模板计数，超预算、命中搜索上限或证据缺失都不会调用模型。

`proposed` 只说明提出了带引用的候选答案。专名与日期识别主要依赖英文词形，词项重合可能误配，省略、指代、未召回的更正与隐含关系可能漏检。计数、全称、缺失或历史类问题遇到已识别的提示词时返回 `needs_explicit_premises`。这些规则不能证明语义完整性，正式核验仍需宿主给出可信前提。默认召回策略不变。

[离线示例](../../../examples/v8_evidence_answer.py)对同一记录比较整条、声明句组和自动选证，再在 28 条混合事件上独立执行 16 个问题，冻结结果后才用标签评分。分列候选、实际送入 Reader 和最终带引用答案三个环节的来源齐全数。答案词面命中仅用于排障。原始模型输出与宿主补全的原文分列，这组数据不用于对外报告准确率。

首轮混合语料中，模型把属性图表和另一项价格误当作答案。自动模式对简短的英文名词式属性问句要求同句出现主题、属性及赋值表达，提示不完整时停止调用。这个保守判断会漏掉同义改写。是非问句提示 Reader 抽取来源句，仍校验是否存在于原文。合成诊断额外统计缺少标注来源却给出提案的题数 `incomplete_proposal`。

可向 CPU 示例追加第二个目录参数（固定版本 E5 模型），使用同一份索引、候选上限、问答入口和 Reader 比较 lexical、dense、hybrid、joint。候选统计点在权限校验后、自动发现前。joint 仅在第一阶段打包时联合分配空间。和只测 3 条 / 1,024 token 的召回示例分开报告，问答入口保留默认 8 条 / 1,200 token 的候选上限，Reader 输入 512、输出 48。报告中 `mixed` 是原生路径，`arms` 是四组插件路径，`embedding` 单列编码用量。

### 可选语义选证实验

`answer_from_evidence(question, reader=reader, discover=True, selector=selector)` 为额外的一次选择调用显式授权。仅在未降级的 Dense 或 Hybrid 返回完整事件、英文短属性问句无法按字面取值时尝试。只允许语义排名前四的短单句，遇到相关更正、限定、缺口或复杂问题时保守停止。选择器与 Reader 各自通过 ModelRuntime 计数、授权和复核。选择器只能返回当前包中从 1 开始的十进制序号或拒选。宿主用序号取原文引用，重新按 Reader 模板预算选证，模型生成的内容不会成为来源。选证与回答共用最终 Reader 的逐题输入上限，选证还受自身路由限制，均要求精确计数。选证后按本地计数与已报告输入量的较大值扣减，剩余额度不足时不发送回答请求。结果中 `selector_calls` 和 `selector_input_tokens` 单列，`model_calls` 与 `input_tokens` 仍指最终 Reader；`total_model_calls` 计入两阶段，不含检索编码。

[MiniLM 对照](../../../examples/v8_span_selector.py)按来源分别比较可抽取片段与无答案的模型分数，只允许唯一正分来源。混合语料中 `hybrid_selector` 与 `hybrid` 逐题校验候选集合相同，额外开销单列。词面近似、别名错配和模型误选仍可能发生。默认关闭，结果仍为待复核提案。模型来源为 [deepset/minilm-uncased-squad2](https://huggingface.co/deepset/minilm-uncased-squad2)，CC BY 4.0，实验不修改权重或将其打包发布。

### 区分限制范围与真实开发集诊断

英文简短日程问句中，独立保单、合约或保修条款仅约束另一项保障内容时，可继续检查语义候选。条款本身不能作为日期答案。含具体时间、预约限制、否定或更正的记录仍按关联约束处理。此判断是受限词法规则，不能取代完整的语义核验。

[LongMemEval-S 开发集回放](../../../experiments/public_longmemeval/v8_reader_delivery.py)使用固定的 50 个开发编号。按全角色单轮 BM25 取前 8 条，跳过超过 4,096 字符的轮次并统计，不补取。共用 SQLite 原生校验、候选包、512 输入与 48 输出 token 上限，比较按排名逐条装入能放下的完整轮次和自动发现。两组均调用同一离线 FLAN-T5。先冻结匿名来源、坐标和用量，再按标注出现位置计算候选、实际提示和最终引用的覆盖率。部分命中不等于包含答案。该设置不同于此前 2,048 token 的窗口回放，不能直接比较。没有给 Reader 原始会话标识、答案、题型或评分标注。未进行留出集推理或官方 QA 评分。

### 独立取证与输出预算

可用 `packet = await memory.prepare_evidence(question, reader=reader, input_budget=256)` 单独获取原文。传入与问答入口相同的 `premises` 时，在可行备选中按 Reader 模板的真实输入长度最小化。仅当声明的前提都有对应原文时返回 `covered`。这不证明前提清单完整。省略前提时按候选排名试装完整轮次，跳过部分没有新增词项的重复内容，保留时间、数字、限定和多项请求的候选。若检测到无法一并装入的相关变更，停止交付。此路径成功也只返回 `partial`，不能用来确定否定结论、总数或最终答案。词面检查可能错过指代或同义改写。

取证复用来源校验并在返回前再次核对。来源失效时返回 `delivery_changed`，不提供正文或引用。成功时 `prompt` 为含问题和原文的规范 JSON，`citations` 标有来源版本与区间，`input_tokens` 是套用 Reader 模板后的输入长度。这里没有派发 Reader，检索仍可能涉及编码。后续调用须重新授权并校验来源。

抽取式问答若必须逐字保留多段原文或限定条件，在选证时同时检查输出额度。可改选满足全部前提和输入、输出上限的其他组合。仅当存在输入可行组合且所有此类组合均无法按要求输出时，返回 `output_budget`，不请求最终 Reader。已执行的选证调用仍单列计费。模型返回后仍检查实际答案。

[首轮开发集回放](https://github.com/agent-memory-lab/agent-memory/actions/runs/50046098740)中，44 题有 79 轮来源标注，整轮对照的实际提示包含其中 53 轮，最终交付的引用包含 0 轮。整轮对照把入选原文全部设为必需，输出仅有 48 token。第二版另存预选坐标以便对照调用前后的差异，独立记录 128、256、512 三档取证预算。按题计算标注轮次是否全部交付，拒答题不计入该分母。证据覆盖和问答正确率分开报告。

### 优先保留更正并单列短答案提案

[第二版回放](https://github.com/agent-memory-lab/agent-memory/actions/runs/50048022839)中，512 token 下只取证据交齐 18/44 题，15/50 题没有可交付的材料。先装入高排名整轮再核查变更，可能耗尽更正需要的空间。[始终提前预留的对照](https://github.com/agent-memory-lab/agent-memory/actions/runs/50049006568)在 128 token 下从 15 轮降至 11 轮。现优先保留已包含全部检测到的关联变更的整轮方案。仅有遗漏时，为首条可装入的命中保留含锚点、限定、数字和时间的连续区间，同时保留每条关联变更及相邻限定原文，再按排名恢复整轮和补入可选记录。无法确定指代的独立修订仍要求所有候选完整保留。没有触发更正保留的普通排序路径继续按整轮装入。所有排序材料仍为 `partial`。

回放第三版增加独立的 `focused` 对照。以首条词面命中及相关更正为前提，比较整轮与保留相关句组的输入成本。显式聚合、并列问题或独立修订不走该实验。继续使用相同的抽取式 Reader 和输入、输出校验。只记录为提案，不参与默认问答。每组对已交付提案记录模型原答和交付文本的摘要，评分阶段才比较参考答案。字面完全匹配仅忽略大小写和空白差异，不做数值改写或语义裁判。部分轮次不计入整轮指标，字面相同也不保证前提完整。
