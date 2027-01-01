# V8-24 非空无词项查询隔离

2026-12-21 · 基线 `9c3fcb358b245f482fb74520d6751e1cf4b2b5ae` · 从 [PR #59](https://github.com/agent-memory-lab/agent-memory/pull/59) 独立迁移。旧 PR 同时包含数值绑定、模型适配及 Reader 预算，不能直接并入 R11；本批只修复查询边界，不修改其工作分支。

## 根因与范围

SQLite 词法候选的空词项分支此前按浏览处理；非空的未支持文字、符号可能错误返回无关记忆。PostgreSQL 直接历史查询亦会按重要性返回声明。明确区分空白浏览和非空无词项，注册事实点读、显式当前状态、历史授权终验及独立语义检索不改。保留现有词法分析器，不能视为完整多语言支持。无迁移、无模型调用。

## 验收

```sh
python examples/v8_mvp.py
python -m pytest -q tests/test_v8_empty_lexical_query.py tests/test_registered_fact_lookup.py tests/test_bitemporal_claims.py tests/test_temporal_precision.py tests/test_lexical_retrieval.py tests/test_sqlite_lexical_index.py tests/test_architecture.py packages/postgres/tests/test_native_lexical_analyzer.py
```

真实 SQLite、隔离 PostgreSQL、历史及当前开放搜索、注册事实和空白浏览均需核对。原 #59 旧基线的通过结果不能代替本次 R11 回归。本批当前仅静态迁移，CI 与真实双库结果待验证。若不兼容，撤销此批三个源码修改，不改数据、权限或默认模型；V8-23/27 仍在原 PR 独立跟踪。
