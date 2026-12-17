# 团队分工表

## 分工总览（3 人）

| 成员 | 角色 / 负责模块 | 代码归属 | 答辩时可回答的问题 |
|---|---|---|---|
| **成员 A（组长）** | 编排与交互：需求澄清、主图编排、状态模型、审批中断、API 服务与跨进程恢复接入 | `src/travel_agent/domain/`（`models.py`、`state.py`、`enums.py`、`protocols.py`）<br>`src/travel_agent/graph/`（`builder.py`、`nodes/`、`runtime.py`、`state.py`）<br>`src/travel_agent/agents/planner/`、`agents/protocols.py`<br>`src/travel_agent/api/`（`app.py`、`bootstrap.py`、`trips.py`、`views.py`、`errors.py`、`service.py` facade、`schemas.py`）<br>`src/travel_agent/services/checkpoint.py`、`approval_store.py`<br>`tests/test_domain_models.py`、`tests/test_graph_flow.py`、`tests/test_graph_interrupts.py`、`tests/test_graph_recovery.py`、`tests/test_graph_api_structure.py`、`tests/test_api.py`、`tests/test_approval_store.py` | 1. 为什么主图只保留 8 个顶层状态字段，各 Reducer 如何去重/合并？<br>2. 澄清和审批 interrupt 如何暂停与恢复？跨进程恢复为何不会重跑查数？<br>3. 驳回意见如何写入状态并回到 Planner 定向修复？修复/审批轮次上限在哪里控制？<br>4. `enrich` 节点如何把高德数据绑定最终行程项？`approval` 如何保证批准当前 revision 的结构化写参数？<br>5. API 的 `/trips`、`/resume`、`/replan`、`/package` 分别做什么？失败回滚如何实现？ |
| **成员 B** | 数据源与安全写链路：MCP 接入与归一化、工具网关、Research Agent、写工具、幂等/审计/指标、渲染 | `src/travel_agent/core/`（公共 hashing/geo/links/mapping/text/time）<br>`src/travel_agent/tools/`（`mcp/`、`normalizing/`、`base.py`、`registry.py`、`gateway.py`、`mcp_connections.py`、`write_itinerary.py`、`fake.py` 及兼容 facade）<br>`src/travel_agent/agents/research/`<br>`src/travel_agent/services/`（`idempotency.py`、`audit.py`、`cache.py`、`metrics.py`、`weather.py`、`transport.py`）<br>`src/travel_agent/rendering/`（`templates/`、`static/`、`markdown/`、`html/`、`package.py`、`calendar.py`、`renderers.py` facade）<br>`src/travel_agent/config.py`、`.env.example`<br>`tests/test_core.py`、`tests/test_tool_gateway.py`、`tests/test_mcp_connections.py`、`tests/test_mcp_discovery.py`、`tests/test_mcp_execution.py`、`tests/test_normalizers.py`、`tests/test_research_*.py`、`tests/test_write_itinerary.py`、`tests/test_idempotency.py`、`tests/test_audit.py`、`tests/test_rendering_*.py` | 1. 为什么用 `langchain-mcp-adapters` 统一接 HTTP/stdio MCP，而不是手写供应商接口？<br>2. Research Agent 的两阶段查数、工具预算裁剪与最终行程 enrich 如何实现？缓存命中如何降级状态？<br>3. Gateway 的权限、审批、幂等、限流、重试、超时、截断、审计分别在什么顺序执行？<br>4. `save-itinerary` 如何防止路径穿越和覆盖冲突？原子写入、幂等重放和 8 文件交付包如何保证？<br>5. MCP 错误如何归类到六层？12306 302 为什么不自动跟随重试？ |
| **成员 C** | 校验、确定性服务与评估：Validator Agent、预算/排程/证据校验、固定评估集、基线与改进版实验、结果报告与文档 | `src/travel_agent/agents/validator.py`<br>`src/travel_agent/services/`（`validation/`、`scheduling/`、`budget.py`、`evidence.py`、`weather.py`、`validator.py`/`scheduler.py` facade）<br>`src/travel_agent/evaluation/`（`dataset.py`、`runner.py`、`report.py`、`execution.py`、`scenarios/`）<br>`evaluation/`（`tasks.json`、`models.py`、`README.md`）<br>`docs/eval-results.md`、`docs/eval-results.json`、`docs/eval-results-single.md`、`docs/eval-results-single.json`<br>`docs/tech-report.md`、`docs/demo-script.md`、`docs/division.md`（与 A/B 共同校对）<br>`tests/test_budget.py`、`tests/test_scheduler.py`、`tests/test_validator.py`、`tests/test_evidence.py`、`tests/test_services_structure.py`、`tests/test_evaluation_set.py`、`tests/test_evaluation_runner.py`、`tests/test_evaluation_scenarios_structure.py` | 1. 为什么预算/时间/营业时间/链接必须由确定性代码检查？Validator Agent 与确定性校验器如何分工？<br>2. 预算使用什么精度和分摊规则？营业时间/入场缓冲/时间冲突如何计算？<br>3. 12 题评估集如何划分 normal/back_edge/negative？每题完成判定标准是什么？<br>4. 为什么基线 66.7%、改进版 100%？差异为什么集中在 back_edge？代价是什么？<br>5. 六层错误如何定义？请分析 302、营业时间冲突、预算超支、驳回未修复等案例到错误层。<br>6. token/成本为 0 的原因和真实模型实验的后续计划是什么？ |

## 协作与文件分工说明

- **A 负责“流程与状态”**：定义领域模型和父图状态，编排 `clarify/research/plan/enrich/validate/repair/request_approval/approval/save`，实现 API 会话、审批持久化与检查点恢复。
- **B 负责“数据与边界”**：实现公共 `core/` 辅助、所有工具适配与网关保护、Research 并行查数与最终行程高德增强、写工具与交互式交付包渲染、幂等/审计/缓存/指标。
- **C 负责“判定与验证”**：实现独立 Validator、确定性预算/排程/证据/校验服务、固定评估集与双模式运行器、报告生成与错误案例分析。
- **共同评审**：`DESIGN.md`、`README.md`、`.env.example` 与最终文档由三人交叉检查；任何跨模块改动需对应模块负责人确认，确保状态字段、工具规格、评估口径与文档一致。

## 答辩主讲建议

- **开场 1.5 分钟 + 第一幕/第三幕**：由成员 A 主讲（主图、状态、审批、恢复）。
- **第二幕失败任务 + 写工具/网关问答**：由成员 B 主讲（MCP、错误分层、重试、幂等、审计）。
- **第四幕 + 结果对比/错误分析**：由成员 C 主讲（校验、评估集、数字、失败案例）。
- 其他成员可补充，但每幕指定一名主答，避免抢答；被问到代码归属外的问题时先由主负责人回答，再由相关模块负责人补充。
