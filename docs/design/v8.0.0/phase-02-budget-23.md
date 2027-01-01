# 256 Token 下的 23 道共同超预算题

[基线四路实测](https://github.com/agent-memory-lab/agent-memory/actions/runs/51234653392)使用 LongMemEval 开发集 50 题。44 道可答题中，下表 23 题的 BM25、E5、RRF 全部返回 over_budget，均未调用 Reader。无记忆路线不提供来源，不参与交集。

13 题三路候选均齐，5 题部分路线齐全，5 题没有一路齐全。69 个题与路线组合中 46 个候选齐全。命中只代表标注轮在候选池内。原日志未保存具体超预算分支、题面及正文，末列为逐题复核动作，不能据此认定具体丢失原因。

|匿名题号|类型|需几轮|BM25|E5|RRF|复核重点|
|---|---|---:|---:|---:|---:|---|
|case-004dd3108f56f34bd0e0ea8a|multi-session|2|2|2|2|两个会话各留一个事实，检查第二条是否被首条长文本挤掉|
|case-020e09f40baf75df4fca348e|single-session-assistant|1|1|1|1|优先核对助手长回复中的命中句和相邻限定|
|case-02691a50f0349f229573cab8|temporal-reasoning|2|2|2|2|保留两个事件的时间锚点，核对先后顺序|
|case-03a285ddd52c7e809f1dfe15|knowledge-update|2|1|2|2|BM25 缺一轮，另两路检查旧值和更正是否共同送达|
|case-04b4e918009711ecb05852cc|temporal-reasoning|2|2|2|2|核对双时间证据是否因日期开销只能留一条|
|case-0674065b09b234e772f18720|multi-session|2|2|2|2|分别压缩两个会话，检查跨会话联系是否仍在|
|case-07a4892765aa8d20c7a49db7|single-session-user|1|1|1|1|单条用户事实，检查最短整轮与固定开销之和|
|case-08a6fce266adcbdf56c9bf9e|single-session-assistant|1|1|1|1|定位助手答复中的关键片段，复核是否保留否定条件|
|case-0949e33e06133d488693090c|single-session-user|1|1|1|1|压缩用户自述，核对主体和数值能否同时保留|
|case-0a277fc8e261199ab07d0574|temporal-reasoning|2|0|0|0|三路均零命中，先追查时间查询召回，压缩不能恢复两条缺失证据|
|case-0c1056c7c4abd9ad811efac7|knowledge-update|2|2|2|2|两轮均在池内，核对更正是否与旧值一起被引用|
|case-0cafe522c2aca60517bece0c|multi-session|3|3|3|3|三轮全在池内，检查预算向短窗倾斜后第三轮是否仍缺失|
|case-0d03f8a5e6f40550a344546c|temporal-reasoning|2|1|2|1|仅 E5 齐全，先核对 E5 两个日期能否共存，再查融合丢失|
|case-0ecc7f01309adf8093feb5ea|single-session-user|1|1|1|1|单条用户事实，对照整轮和短窗的实际输入差额|
|case-0f9ce5f4aa8b01f84e8eeb05|knowledge-update|2|2|2|2|核对更正链截断及旧值误答，单独统计遗漏更新|
|case-0fddb9ec809f125f04beaf7f|multi-session|2|2|2|2|核对两会话互补窗口是否被当作重复内容过滤|
|case-11f3b50539224451212d6760|temporal-reasoning|2|0|1|1|标注未全部可用，优先核对时间截点和不可用标注，禁止补入未来证据|
|case-1575e047ecf36ecdbe919266|temporal-reasoning|3|1|1|1|三路各缺两轮，先查多事件召回，不能据一条推断完整时间线|
|case-1643f5516476d0ed7bfd1010|multi-session|2|1|2|2|BM25 缺一条，比较 E5 与融合的双来源交付|
|case-1c38f676bd648a1a7be5ff07|multi-session|2|1|2|1|仅 E5 找齐，两条互补事实应分别保留，复核融合排序|
|case-1d065e370f7870bd9baf47f2|multi-session|5|2|3|1|五条需求，最优 E5 仍缺两条，先补召回再评估多来源开销|
|case-22e829d10627091ccafad61b|single-session-assistant|1|0|1|0|仅 E5 有目标助手轮，检查高排名长答复能否抽取有效引用|
|case-2671d305af4d70e6d01ed7e0|single-session-preference|3|2|2|2|各路均缺一条，先核对偏好限定与例外是否被召回|

## 复测判定

保持各路深度 8、完整输入 256、输出 48、相同系统提示、模型与种子。只处理原选证器超预算的空包。候选全文按原文偏移切连续窗口，以新增问题词、互补事实和版本差异为线索，在实际整包计量下搜索。每来源至多一段。显式依赖前文的整组仍放不下时拒送。其他组允许缩减，记录被省略的更新来源数，可能漏掉必要限定。此为探索性策略，无法证明语义充分或替代正式验收。

预测前移除标签和原题号映射。只在封存预测后比对候选、送达、全文、引用和独立判分。新日志 BUDGET_PLAN 记录原分支、原强制组开销、空模板开销、最短完整单轮包和最终计量。核对 6 道拒答、实际调用量及延迟，不能把增加调用或命中来源等同于回答正确。旧运行缺少独立有序池摘要，需另核对逐题命中变化。
