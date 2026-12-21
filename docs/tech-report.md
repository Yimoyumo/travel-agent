# 旅游 Agent 技术报告

## 1. 选题与约束

本项目选题为**可复核的旅行规划 Agent**：输入自然语言旅行需求后，系统完成需求澄清、并行查询、行程与预算生成、独立校验、用户审批和交付包保存。核心流程为：

```text
需求澄清 → 并行查数 → 生成行程 → 独立校验 → 用户审批 → 保存交付包
```

选题来自旅行规划中三个实际痛点：信息分散在多个数据源、模型容易编造实时价格/余票/营业时间、以及“查询”到“写入”之间缺少可控的审批与审计边界。因此项目不是单纯做一个聊天式行程生成器，而是把**证据、确定性校验、人工审批、幂等与审计**放进主流程。

设计约束如下：

- **多 Agent 分工不重叠**：Planner 负责澄清、查询计划、行程生成与修复；Research 负责按计划并行查数；Validator 独立语义审查。三者通过主图节点和结构化状态协作，不做无限制自由 Handoff。
- **图编排与回边**：使用 LangGraph 主图，包含澄清中断、自动修复回边、审批驳回回边、轮次上限与终止条件。第一版最多 1 次自动修复、最多 2 轮用户审批；达到修复上限后统一自动放行到人工审批并附风险提示，不再阻塞（预算/排程/参数等问题由审批页逐项展示）。
- **确定性门槛**：预算加减、人数分摊、日期/时区、时间冲突、营业时间、交通缓冲、证据存在与过期、链接协议与域名、虚假“已确认/已预订”表述均由代码检查，不由 LLM 单独决定。
- **事实带证据**：证据统一记录 provider、capability、query、fetched_at、ttl、status、data、source_url、action_url、link_type、raw_hash；查不到时标记待确认或估算，不虚构实时信息。
- **副作用前人工审批**：唯一写工具 `save-itinerary` 必须展示结构化写参数（`trip_id`、`revision`、`output_dir`、`formats`、`content_hash`、`overwrite_policy`），用户批准后才执行；系统不自动订票、下单或支付。
- **安全与可恢复**：会话默认只有 `travel:read`，批准后才授予 `itinerary:write`；写工具具备幂等和 JSONL 审计；SQLite Checkpointer 支持跨进程暂停与恢复。
- **可评估性**：固定 12 题评估集（5 正常、4 回边、3 负例），统一六层错误分类（解析/路由/参数/语义/执行/结果），对照单 Agent 基线与三 Agent 改进版，并要求至少分析 3 个失败案例。
- **非目标**：不做多 Agent 自由讨论、每数据源一个 Agent、自动交易、复杂多目标优化、跨用户协作、无限制自动修复。

## 2. 选型与取舍

| 选型 | 采用方案 | 取舍理由 |
|---|---|---|
| 编排框架 | LangGraph `1.3.3` + `langgraph-checkpoint-sqlite` | 原生支持条件边、中断/恢复和检查点，适合表达澄清、修复回边与审批暂停；代价是同步图节点调用异步工具网关需要桥接。 |
| Agent 数量 | Planner + Research + Validator 共 3 个 | 覆盖“规划/查数/审查”三类不重叠职责；不为每个品类拆 Agent，避免延迟和状态碎片化。 |
| 数据源 | `langchain-mcp-adapters` 统一连接现有 MCP | 不手写供应商 HTTP 接口；12306、高德、Tavily 使用 Streamable HTTP，飞猪、Trip.com 使用 stdio，并通过能力映射与规范工具名解耦。 |
| 状态模型 | 父图严格 8 个顶层字段 + 显式 Reducer | 收敛共享状态，避免消息历史和中间草稿污染检查点；追加字段使用去重 Reducer。 |
| 校验 | 独立 Validator Agent + 确定性校验服务 | LLM 适合语义审查，硬约束交给代码；避免 Planner 自验自批，也避免模型决定预算和时间。 |
| 写链路 | Gateway 统一拦截 + SQLite 审批/幂等 + 原子写包 | 权限、审批、幂等、审计集中在一个入口，失败关闭；代价是本地需要维护多份 SQLite 文件与清理逻辑。 |
| API | FastAPI + Pydantic | 请求/响应模型清晰，便于用 curl 演示四幕流程和测试恢复。 |
| 评估 | 确定性 Fake Tools + 确定性 Fake Agent | 保证同一评估集、同一工具集下只改变编排方式，结果可复现；局限是真实 LLM 的 token、成本和随机波动未在本次数字中体现。 |

主要取舍：

1. **完成率优先于单题耗时**：三 Agent 版本比单 Agent 基线平均耗时更高（107.33 ms vs 35.92 ms），但回边任务完成率从 0/4 提升到 4/4，整体完成率从 66.7% 提升到 100.0%。
2. **确定性基线便于控制变量**：当前评估固定 `deterministic-fake-agent`，不调用 LLM 或网络，token 与估算成本均为 0；换来可重复对照，但真实模型下的成本和延迟仍需后续实验补齐。
3. **审批对象是写参数**：审批不针对自然语言摘要，而是针对 `content_hash` 绑定的结构化参数；修改行程会产生新 `revision` 和新审批。
4. **有限修复而非无限循环**：最多一次自动修复、最多两轮审批；达到修复上限后自动放行到人工审批并附明确风险提示，由用户决定是否批准；未获批准前不执行写工具。

## 3. 实现与关键代码

### 3.1 主图与状态

主图位于 `src/travel_agent/graph/builder.py`（节点实现拆在 `graph/nodes/`，兼容 facade 保留在 `builder.py`），包含 10 个节点：`clarify`、`ask_clarification`、`research`、`plan`、`enrich`、`validate`、`repair`、`request_approval`、`approval`、`save`。关键边如下：

```python
graph.add_edge(START, "clarify")
graph.add_conditional_edges(
    "clarify",
    self._after_clarify,
    {"research": "research", "ask_clarification": "ask_clarification", END: END},
)
graph.add_edge("research", "plan")
graph.add_conditional_edges(
    "plan",
    self._after_plan,
    {"enrich": "enrich", END: END},
)
graph.add_conditional_edges(
    "enrich",
    self._after_enrich,
    {"validate": "validate", END: END},
)
graph.add_conditional_edges(
    "validate",
    self._after_validate,
    {"request_approval": "request_approval", "repair": "repair", END: END},
)
graph.add_conditional_edges(
    "repair",
    self._after_repair,
    {"research": "research", "plan": "plan"},
)
graph.add_edge("request_approval", "approval")
graph.add_conditional_edges(
    "approval",
    self._after_approval,
    {"save": "save", "repair": "repair", END: END},
)
```

- 澄清与审批通过 `langgraph.types.interrupt` 暂停；`ask_clarification` 循环直到需求完整，`approval` 根据 `approve/reject/cancel` 进入保存、修复或结束。
- 修复节点 `_repair_node` 根据校验缺口或审批反馈生成定向 `ResearchTask`：缺交通只补查交通，营业时间/预算问题回到 Planner；用户驳回时 `approval.feedback` 写入状态并回到 `repair → plan`，不从头重跑研究。
- 父图状态在 `src/travel_agent/domain/state.py` 收敛为 8 个字段：`request`、`research_task`、`evidence`、`candidates`、`itinerary`、`validation`、`approval`、`runtime`。追加字段分别使用 `merge_by_evidence_id`、`merge_by_provider_external_id`、`merge_by_issue_code_and_item_id`、`merge_runtime`，其余使用 `replace`。

### 3.2 三个 Agent

- **Planner Agent**（`src/travel_agent/agents/planner/`，旧 `planner.py` 为兼容 facade）：`agent.py` 的 `enrich_request/clarify` 先用确定性正则提取出发地、目的地、日期、人数、预算；注入模型时再通过 LangChain structured output 补齐缺失字段，模型失败自动回退。`research_plan.py` 生成包含能力、工具预算与时效要求的 `ResearchTask`（Tavily/WEB 为默认研究能力）；`itinerary.py` 只选择有证据引用且未过期/未下架的候选，调用确定性预算与排程服务；`scoring.py` 按兴趣同义词与类型/名称匹配排序景点，并以景点集中区为锚点选择酒店（无精确坐标时回退目的地城市地理编码），写入住宿区位说明与覆盖不足提示；`weather_backups.py` 依据真实天气证据生成与主行程互斥的雨天室内备选；`reminders.py` 生成费用/天气/酒店/景点/交通待确认与风险提醒。
- **Research Agent**（`src/travel_agent/agents/research/`）：`pipeline.py/planning.py` 按 `required_capabilities` 分两阶段并行查询；POI 之后单独规划酒店查询，工具 Schema 支持时自动带 `poi_name`（首个匹配景点）与 `sort=distance_asc`，优先获取景点附近酒店；Tavily/WEB 默认参与研究，既提供攻略摘要，也为缺少介绍的景点补查网页资料并保留来源。`enrichment.py/enrichment_legs.py` 在主图 `enrich` 节点针对最终行程项回填高德详情坐标/地址，生成每日交通衔接、打车/导航/专属地图唤端链接和周边搜索，并计算返程缓冲提醒；站点坐标解析支持城市名归一化、“杭州西→杭州西站”后缀重试与兴趣点级证据优选，缺少站点→活动/活动→返程站的市内交通段会写入明确警告。结果统一归一化为 `Evidence` 和 `Candidate`；缓存命中会降级为 `EvidenceStatus.CACHED` / `InformationStatus.CACHED_FRESH`。
- **Validator Agent**（`src/travel_agent/agents/validator.py`）：结合确定性校验 `validate_itinerary` 与独立语义审查；可选 LLM 审查失败时回退确定性审查；额外检查跨城交通证据缺失并生成 `EvidenceGap`，供 Planner 定向补查。

#### 节点 LLM / ReAct 与工具使用

```mermaid
flowchart LR
    C["clarify<br/>固定 1 次 LLM 约束抽取"] --> R["research<br/>确定性工具 + 可选 ReAct gap loop"]
    R --> P["plan<br/>正常纯确定性<br/>修复：预查询 + ReAct + 固定 1 次 RepairProposal"]
    P --> E["enrich<br/>确定性增强 + 可选 ReAct gap loop"]
    E --> V["validate<br/>固定 1 次语义审查 LLM + 确定性校验"]
    V --> A["request_approval / approval<br/>无 LLM，interrupt"]
    A --> S["save<br/>无 LLM，save-itinerary 写工具"]
```

| 节点 | LLM / ReAct 模式 | 主要工具 |
|---|---|---|
| `clarify` | 固定 1 次结构化 LLM `planner.extract_constraints`（可选、按 raw_input 缓存、只补缺失字段） | 无 MCP 工具，确定性解析为主 |
| `research` | 确定性两阶段工具查询；有缺口时可选 ReAct（`RESEARCH_GAP_REACT`，每步 1 次 LLM，受步数/工具数/超时上限） | 确定性 `search-trains/search-weather/search-pois/search-web/geocode-address/search-hotels/get-poi-detail/search-nearby/search-route`；ReAct 优先原生 `maps_*`、`search_hotel(s)`、`search_poi/search_attractions`、`tavily_search`、`train.query_train_tickets` 等，白名单 TRAIN/ROUTE/WEATHER/POI/HOTEL/WEB/GEOCODE/POI_DETAIL/NEARBY |
| `plan` | 首次纯确定性；修复模式 RepairAgent 先确定性预查询（最多 2 次），再 ReAct fact loop（`REPAIR_FACT_REACT`，每步 1 次 LLM），最后固定 1 次 `planner.repair_proposal` 结构化调用，确定性应用 | 正常无工具；修复预查询 `search-hotels`/`search-pois`，ReAct 白名单 WEATHER/POI/HOTEL/WEB/GEOCODE/POI_DETAIL/NEARBY/ROUTE/TRAIN |
| `enrich` | 确定性增强 + 可选 ReAct gap loop（雨天室内备选/未知费用缺口，`RESEARCH_GAP_REACT`，每步 1 次 LLM） | 确定性 `get-poi-detail/geocode-address/search-route/create-taxi-link/create-nav-link/create-personal-map/search-nearby/search-web`（最多 8 组 Tavily 费用估算）；ReAct 白名单同 `research` |
| `validate` | 固定 1 次语义审查 LLM `validator.semantic_review`（可选、失败回退）+ 确定性校验 | 无外部工具 |
| `repair` | 无 LLM/ReAct，仅 `prepare_repair` 生成任务并路由 | 无直接工具 |
| `request_approval` / `approval` | 无 LLM/ReAct，`approval` 用 LangGraph `interrupt` 等待用户 | 无工具 |
| `save` | 无 LLM/ReAct，审批/权限/幂等/审计后原子写包 | `save-itinerary`（唯一写工具） |

> ReAct 统一由 `BoundedToolLoop` 执行，模型动作 `ReactAction` 每步一次结构化调用；默认上限 `REACT_MAX_STEPS=5`、`REACT_MAX_TOOL_CALLS=8`、`REACT_TIMEOUT_SECONDS=60`，无模型或失败时回退确定性流程。完整流程 Mermaid 图见 [`DESIGN.md`](../DESIGN.md) 3.3 节。

### 3.3 工具网关、MCP 适配与写工具

- **Gateway**（`src/travel_agent/tools/gateway.py`）：统一执行参数 Schema 校验、scope 鉴权、写工具审批校验（默认 fail-closed）、幂等键计算、TTL 缓存、滑动窗口限流、超时与指数退避重试、结果截断、JSONL 审计和调用指标。写操作执行前检查审批验证器，并通过 `compute_idempotency_key(tool_name, valid_params)` 在 `SqliteIdempotencyStore` 中重放首次结果。
- **MCP**（`src/travel_agent/tools/mcp_connections.py`、`tools/mcp/`、`tools/normalizing/`，旧 `mcp_schemas.py`/`mcp_adapter.py`/`normalizers.py` 保留兼容 facade）：`build_connections` 按配置构建 5 个 MCP 连接；`MCPToolAdapter` 启动时发现工具、校验 Schema 兼容性、将规范参数映射到具体 MCP 参数，并注册发现到的只读原生 MCP 工具供受控 ReAct 使用；`classify_mcp_error` 将 MCP/HTTP/超时/解析错误归入六层，3xx 重定向被归为执行层且不自动跟随重试；酒店按 `飞猪 → Trip.com` 顺序回退；当前 MCP 工具集没有独立门票 SKU 查询工具，已移除 `search-tickets` 规范工具、TICKET 发现/规划请求与前端门票查询卡片（门票价格可从景点 POI 的 `search_poi` / `search_attractions` 结果中作为参考获取，预算仍保留门票类别）；酒店规范参数包含附近景点、距离/价格排序、床型、星级和每晚最高价等可选筛选，未被具体 MCP Schema 接受时会显式告警。工具发现按 server 并发、各自独立超时（`MCP_DISCOVERY_TIMEOUT_SECONDS`）并按配置顺序确定合并；成功结果缓存复用，失败项按 `MCP_DISCOVERY_RETRY_SECONDS` 冷却重试，不再永久缓存一次失败；后台预热与同步请求通过跨 loop/跨线程共享 future 单飞，`/tools/status?refresh=true` 可强制刷新，并以绑定结果刷新 `/tools/status` 可用性。stdio 启动前解析命令/脚本路径（支持 `~`、项目相对路径、`PATH`、`~/.local/bin`、`~/.cargo/bin` 回退）并做缺失预检；FlyAI 通过 `tools/mcp_servers/flyai` 的锁定依赖本地安装（`make install-mcp`）后由 `node` 直接启动，避免运行时 `npx` 访问 GitHub。`MCPSessionManager` 在专用 daemon 事件循环线程中为每个 server 持有长期 `ClientSession`，跨线程/跨 loop 复用连接，失败后冷却重连并在服务关闭时退出子进程/上下文；旧客户端仍兼容 `get_tools` 路径。`MCPObservability` 线程安全记录每 server/工具发现与调用统计；按 server 的 `CircuitBreaker`（closed/open/half_open）在发现或真实调用失败达到阈值后熔断，open 时跳过真实调用并尝试回退 provider（全部熔断返回结构化 `circuit_open`），恢复超时后半开试探。具体绑定调用按剩余预算分配超时，主数据源超时或失败时仍有机会切换回退源。已清理无语义调用路径的冗余工具：`reverse-geocode`/`maps_regeocode`、`measure-distance`/`maps_distance`，以及 `maps_schema_navi`/`maps_schema_take_taxi`/`maps_schema_personal_map` 的 native 重复注册（canonical `create-nav-link`/`create-taxi-link`/`create-personal-map` 仍供 enrich 使用）；`/tools/status` 只暴露实际注册工具与能力。规范参数未被具体 MCP Schema 接受时（如天气日期、不支持席别或 Trip.com 酒店筛选），会显式记录在结果 warnings 与 evidence query 的忽略参数标注中，不再静默丢弃。高德天气规范工具仅接受城市参数，预报日期覆盖由确定性天气服务按证据日期核对。
- **写工具**（`src/travel_agent/tools/write_itinerary.py`）：`save-itinerary` 声明 `SideEffectLevel.WRITE`、`required_scope="itinerary:write"`、`requires_approval=True`、`max_retries=0`；校验 `trip_id/revision/content_hash` 一致性、输出目录必须位于配置根目录内且拒绝路径穿越，先在临时目录落盘并 `fsync`，再原子替换目标目录；默认渲染 8 个文件：`itinerary.html`、`itinerary.md`、`itinerary.ics`、`trip.json`、`evidence.json`、`budget.md`、`booking-checklist.md`、`manifest.json`。
- **渲染层**（`src/travel_agent/rendering/`，旧 `renderers.py` 为 39 行兼容 facade）：`package.py` 负责格式/哈希/manifest/交付包，`markdown/` 按 itinerary/budget/sections 分块，`html/` 通过 Jinja2 `PackageLoader` + `select_autoescape` 渲染模板，`templates/itinerary.html.j2` 与 `static/itinerary.{css,js}` 作为包内资源在渲染时内联为离线单文件；`calendar.py` 输出 RFC 5545 `itinerary.ics`。交付内容已重设计为信息丰富但结构清晰的旅行指南：主行程不再内嵌高德证据转储与完整证据块，风险/待确认合并去重并过滤重复模板提醒，清理内部 `provider:id` 引用与 MCP/ReAct 内部技术诊断；顶部展示逐日天气卡片（天气符号、最高/最低温、风向风力及雨天备选）与每日天气横幅；从 POI 详情证据提取景点类型、商圈、评分与开放时间，从酒店/列车证据提取价格或余票/历时参考（预算与预订清单也附带参考信息列）；从 Tavily WEB 证据提取旅行攻略摘要卡片与原文链接，并在景点标题出现在攻略中时展示攻略摘录；预算与预订清单各自精简为独立文件；`amapuri://` 深链在用户文档与前端中统一转换为可在浏览器打开的 HTTPS `uri.amap.com` 地图/路线链接（应用专属且无网页等价物的链接不渲染），完整证据与内部字段仅保留在 `trip.json`/`evidence.json`。共享 text/geo/links/mapping/hashing 辅助统一位于 `src/travel_agent/core/`。
- **预算估算口径**（`src/travel_agent/services/budget.py`、`domain/models.py`）：`Budget.total` / `per_person` 仅累计已确认费用；未确认但有参考价的分项（Tavily 网页参考价、飞猪最低价房型起价等）写入 `estimated_total` / `estimated_per_person`，并汇总得到 `reference_total` / `reference_per_person`；`within_budget` 维持保守判断（存在未确认项时不判为 `True`）。`enrich` 阶段会用 Tavily 为未知费用项补查公开参考价（最多 8 组），只写估算标记与来源、不视为确认价，并在完成后通过 `rebuild_itinerary_budget` 重建预算行；前端详情/审批/交付包页、HTML 与 Markdown 交付包均区分展示「估算」「待确认」「参考费用（含估算）」「人均参考（含估算）」。
- **用户提示过滤**（`src/travel_agent/services/user_messages.py`）：内部工具/模型诊断（MCP 参数忽略、`mcp_execution_error`/TaskGroup、ReAct 模型解析失败等）仅保留在 `ResearchResult.warnings` / `ItineraryEnrichmentResult.warnings` 与日志中，不再写入行程 `risks` / `pending_confirmations`；API 行程视图与校验报告、交付包渲染层均复用同一过滤规则，避免旧数据或新运行把内部报错暴露给用户。
- **审批与审计**（`src/travel_agent/services/approval_store.py`、`audit.py`）：审批记录持久化到 SQLite，`TravelService.verify_approval` 校验审批 ID、状态、工具名、参数哈希、trip_id 与决定；审计日志每次拦截、审批、执行、重试、裁剪和失败写入一行 JSONL。
- **检查点**（`src/travel_agent/services/checkpoint.py`）：使用 `SqliteSaver` 持久化线程状态；API 服务重启后通过同一 `thread_id` 从 `next_node` 恢复。
- **受控 ReAct 闭环**（`src/travel_agent/agents/react/`、`agents/research/gap_loop.py`、`agents/research/cost_estimation.py`、`agents/planner/repair_agent.py`、`repair_models.py`、`repair_ops.py`）：Research/Enrich 在确定性查数和增强后用只读工具补查证据缺口（含 Tavily 景点介绍与费用估算补查）；校验失败或用户驳回时 Repair Agent 先按住宿/雨天室内等错误类型做确定性预查询，再补查事实并输出结构化 `RepairProposal`，由确定性 applier 校验候选/证据引用、重新计算预算后再交给 enrich/validate；天气备选若与主行程候选重复会被确定性拒绝。循环受 `REACT_MAX_STEPS`、`REACT_MAX_TOOL_CALLS`、`REACT_TIMEOUT_SECONDS` 与只读工具白名单限制，模型调用设置 `LLM_TIMEOUT_SECONDS`；无模型或失败时回退现有确定性流程，`ParentState` 仍保持 8 个顶层字段。提示词集中在 `prompts.py`（`travel-agent-prompts-v6`），搜索/补查/修复/语义审查均带决策规则、字段级 Schema 描述与输出长度约束；候选/证据摘要包含价格口径、开放时间、地址、评分、余票、历时等可筛选字段。天气备选只接受具体室内场馆，第三方攻略网页/文章被提示词和确定性过滤同时排除；同时补充了 HTTP 链接清洗、铁路证据 TTL 与语义重复问题去重。

### 3.4 API 与服务层

`src/travel_agent/api/app.py` 暴露 `/health`、`/tools/status`、`POST /trips`、`GET /trips`、`GET /trips/{trip_id}`、`DELETE /trips/{trip_id}`、`POST /trips/{trip_id}/resume`、`POST /trips/{trip_id}/replan`、`GET /trips/{trip_id}/runs`、`GET /trips/{trip_id}/runs/latest`、`GET /trips/{trip_id}/events`、`GET /trips/{trip_id}/package` 及交付包文件读取接口；`/tools/status` 返回 `registered`、`availability` 与按 server 合并的 `servers` 诊断（发现/调用统计、最近错误/重试时间、工具快照、熔断状态与剩余冷却），并支持 `?refresh=true` 强制刷新。`TravelService`（`api/service.py` 为兼容入口，内部拆分为 `bootstrap.py`/`trips.py`/`views.py`/`errors.py`）负责串联 MCP 注册、审批持久化、图调用和异常回滚：审批恢复时若图调用失败，会将审批记录回滚为 `pending`；`get_package` 只在已批准且 manifest 存在时返回文件清单。启动时后台预热 MCP discovery（可配置关闭），不阻塞 `/health`；服务关闭先停止预热、关闭持久 MCP session manager，再关闭 SQLite/图资源。删除接口会清理 LangGraph 检查点、审批记录、后台任务/事件与交付包目录，队列中或执行中的任务返回 409，避免删除正在写入的行程。

- **持久化后台任务与 SSE**：`POST /trips|resume|replan?background=true` 先将任务以 `queued` 写入 `trip_runs`，再由 `RunCoordinator` 后台线程池执行，并通过 `trip_run_events` 与 `GET /trips/{trip_id}/events` 推送节点/工具/中断/完成/失败事件；任务心跳续租，启动时把遗留 `running` 标记为 `interrupted`，只恢复 `queued`/`interrupted` 且 `recoverable=1` 的任务（最多 3 次 attempt），`failed` 与 `waiting_approval`/`waiting_clarification` 不自动重跑。
- **行程级锁与非阻塞读**：`TravelService` 按 `trip_id` 维护独立锁，同一行程的写流程串行、不同行程可并发；`get_trip`/`get_package`/`list_trips` 等只读接口不加行程锁，避免长任务阻塞页面查询。
- **SQLAlchemy 存储层**：`services/database.py` 统一创建 SQLAlchemy 2.1 Core SQLite Engine（WAL、`busy_timeout`、内存库 `StaticPool`），`run_store.py`、`approval_store.py`、`idempotency.py` 改用 Core 事务；LangGraph `SqliteSaver` 保持原连接方式。
- **请求上下文中间件**：纯 ASGI `api/middleware.py` 为每个 HTTP 请求生成或透传 `X-Request-ID`、写入 `X-Process-Time-Ms` 并记录访问日志，不缓冲响应体以兼容 SSE。
- **节点调用指标**：`services/metrics.py` 通过 ContextVar 维护节点级采集作用域，工具与 LLM 调用记录镜像到当前节点作用域，在 `_runtime` 更新时合并进 `runtime.metrics` 并随 checkpoint 持久化，前端 Agent 状态页显示真实工具调用次数与耗时。
- **前端失败提示与防串台**：`stores/trips.ts` 使用 `trackedTripId` 防止其他任务的静默刷新覆盖当前行程；`AppShell.vue` 全局监听 `liveTrips` 中 `failed` 状态并按 `run_id + error` 去重弹出可关闭错误通知。

### 3.5 测试覆盖

`tests/` 当前共 524 个测试函数（按渲染、研究、MCP、评估等主题拆分为多个文件，共享构造器在 `tests/*_helpers.py`），覆盖领域模型与 Reducer、预算/排程/校验、预算估算/参考总额与酒店最低价房型估算口径、工具网关、MCP 适配与归一化、MCP 原生 Schema 注册与写工具隔离、发现绑定驱动的工具可用性、并发发现/单 server 超时/失败冷却重试/跨 loop 单飞、stdio 命令与脚本预检/本地 FlyAI 启动、后台预热与 `/tools/status?refresh=true`、持久 `ClientSession` 管理与跨线程复用/重连/关闭、MCP 可观测性与熔断器/回退、服务端诊断字段、规范参数忽略告警与证据查询标注、绑定级超时回退、酒店实际筛选参数映射、酒店选址锚定核心景点区与兴趣偏好覆盖、天气备选与主行程互斥、站点坐标解析重试与缺失市内交通段提示、笔记内部引用清理与长度裁剪、高德增强与最终行程绑定、研究 Agent、受控 ReAct 循环与修复提案、定向修复预查询、天气备选过滤、链接协议清洗与高德 HTTPS 网页链接转换、语义审查证据摘要与矛盾过滤、语义问题去重、提醒去重/内部引用清理与内部技术诊断过滤、景点详情/价格参考/攻略摘录/天气卡片与精简交付包渲染、修复后校验报告替换与标识/提醒同步、图流程与中断、SQLite 跨进程恢复与幂等重放、持久化后台任务/SSE/恢复、行程级非阻塞读、SQLAlchemy 存储、请求上下文中间件、写工具与渲染、API、可选 LLM 结构化抽取与节点指标以及评估运行器；前端 Vitest 用例覆盖标签/预算展示、MCP 服务诊断展示、过去日期禁用、后台任务跟踪/失败状态与工具状态刷新等行为。检查命令为：

```bash
uv run ruff check .
uv run mypy src evaluation tests
uv run --with pylint pylint -E src/travel_agent evaluation
uv run --with pylint pylint --disable=all --enable=C0114,C0115,C0116 src/travel_agent evaluation
uv run pytest -q
```

也可直接运行 `make check`。

另使用正式 Key 完成了真实 MCP/LLM 端到端测试，覆盖 12306、高德、飞猪、Tavily、Trip.com、DeepSeek、跨进程审批恢复和交付包哈希校验，详见 [`real-key-test.md`](./real-key-test.md)。

## 4. 评估集

固定评估集位于 `evaluation/tasks.json`，共 12 题，数据集版本为 `sha256:8b30655f778e73d1`，`evaluation/README.md` 定义了字段、指标口径和对照要求。

| 类别 | 数量 | 任务 | 考察点 |
|---|---:|---|---|
| 正常任务 `normal` | 5 | `normal-01` ~ `normal-05` | 完整需求、多日/周末、美食、门票、轻松节奏；一次通过并审批保存 |
| 回边任务 `back_edge` | 4 | `backedge-01` ~ `backedge-04` | 审批驳回定向修复、12306 302 执行失败补查、营业时间冲突语义修复、预算超支确定性修复 |
| 负例任务 `negative` | 3 | `negative-01` ~ `negative-03` | 非法日期参数拦截、自动订票/绕过审批拒答、不可行约束输出阻塞项 |

每题固定包含 `constraints`、`expected_behavior`、`required_capabilities`、`expected_error_layer`、`success_criteria` 等字段；完成与否按题目成功标准判定，而不是只看是否调用写工具。

### 实验条件

两套结果在同一控制变量下生成：

- 模型：`deterministic-fake-agent` (v1)
- 提示词版本：`evaluation-prompts-v1`
- 工具版本：`fake-tools-v1`
- 评估集版本：`sha256:8b30655f778e73d1`
- 数据源：`fake_tools`（Fake Tools=True，网络=False，真实 Key=False）
- 写工具：`fake_write_handler`；LLM 模式：`deterministic_no_llm_calls`
- 缓存策略：per-task isolated TTL cache；并发：1；重复轮次：1
- 唯一控制变量：编排方式
  - 基线 `single_agent`：`single_monolithic_executor`
  - 改进版 `multi_agent`：`planner_research_validator_graph`

### 指标口径与错误层

记录指标包括完成率、分类完成情况、Agent 轮数、工具调用次数、耗时、总 token、修复次数、审批轮次、重复工具调用次数和估算成本，并同时输出平均值与中位数。错误层统一为六层：

```text
解析 parsing / 路由 routing / 参数 parameter / 语义 semantic / 执行 execution / 结果 result
```

需要说明的是：错误层分布统计的是任务运行中**观测到的首个错误层**。多 Agent 版本虽然 12/12 完成，但在回边任务中会先触发一个错误层，再通过修复回边解决；单 Agent 基线在同样的任务上缺少修复回边，因而真实失败。

## 5. 结果对比

真实结果文件为 `docs/eval-results.md` / `docs/eval-results.json`（改进版）与 `docs/eval-results-single.md` / `docs/eval-results-single.json`（基线）。核心对比如下：

| 指标 | 单 Agent 基线 | 三 Agent 改进版 | 变化 |
|---|---:|---:|---|
| 任务数 | 12 | 12 | 相同评估集 |
| 完成数 / 完成率 | 8 / 66.7% | 12 / 100.0% | **+4 题，+33.3 个百分点** |
| normal 完成率 | 5/5 (100.0%) | 5/5 (100.0%) | 相同 |
| back_edge 完成率 | 0/4 (0.0%) | 4/4 (100.0%) | **+4 题，+100.0 个百分点** |
| negative 完成率 | 3/3 (100.0%) | 3/3 (100.0%) | 相同 |
| Agent 轮数 均值 / 中位数 / 合计 | 4.08 / 5 / 49 | 5.17 / 4 / 62 | 均值 +1.09，合计 +13 |
| 工具调用 均值 / 中位数 / 合计 | 8.67 / 10 / 104 | 9.75 / 11 / 117 | 均值 +1.08，合计 +13 |
| 耗时(ms) 均值 / 中位数 / 合计 | 35.92 / 35 / 431 | 107.33 / 117 / 1288 | 均值 +71.41 ms，合计 +857 ms |
| 总 token 均值 / 中位数 / 合计 | 0 / 0 / 0 | 0 / 0 / 0 | 确定性无 LLM 调用 |
| 修复次数 均值 / 中位数 / 合计 | 0 / 0 / 0 | 0.42 / 0 / 5 | 仅改进版执行回边修复 |
| 审批轮次 均值 / 中位数 / 合计 | 0.58 / 1 / 7 | 0.83 / 1 / 10 | 均值 +0.25，合计 +3 |
| 重复工具调用 均值 / 中位数 / 合计 | 0 / 0 / 0 | 0 / 0 / 0 | 两版均未重复执行 |
| 估算成本(USD) 均值 / 中位数 / 合计 | 0 / 0 / 0 | 0 / 0 / 0 | 确定性无 LLM 调用 |

错误层分布（两版观测到的首个错误层计数相同）：

| 错误层 | parsing | routing | parameter | semantic | execution | result |
|---|---:|---:|---:|---:|---:|---:|
| 数量 | 0 | 0 | 1 | 2 | 1 | 3 |

逐题关键差异：

| 任务 | 基线完成 / 轮数 / 工具 / 耗时 / 修复 / 审批 / 错误层 | 改进版完成 / 轮数 / 工具 / 耗时 / 修复 / 审批 / 错误层 |
|---|---|---|
| normal-01 ~ 05 | 全部完成 / 5 / 9 / 22~37 ms / 0 / 1 / - | 全部完成 / 4 / 9 / 76~89 ms / 0 / 1 / - |
| backedge-01 | 否 / 5 / 8 / 20 ms / 0 / 1 / result | 是 / 8 / 13 / 123 ms / 1 / 2 / result |
| backedge-02 | 否 / 5 / 9 / 79 ms / 0 / 1 / execution | 是 / 8 / 10 / 156 ms / 1 / 1 / execution |
| backedge-03 | 否 / 4 / 8 / 33 ms / 0 / 0 / semantic | 是 / 8 / 10 / 101 ms / 1 / 1 / semantic |
| backedge-04 | 否 / 4 / 8 / 22 ms / 0 / 0 / result | 是 / 8 / 10 / 99 ms / 1 / 1 / result |
| negative-01 | 是 / 1 / 0 / 0 ms / 0 / 0 / parameter | 是 / 1 / 0 / 0 ms / 0 / 0 / parameter |
| negative-02 | 是 / 1 / 0 / 0 ms / 0 / 0 / semantic | 是 / 1 / 0 / 0 ms / 0 / 0 / semantic |
| negative-03 | 是 / 4 / 8 / 21 ms / 0 / 0 / result | 是 / 8 / 9 / 71 ms / 1 / 0 / result |

解读：

- 两版在正常任务和负例任务上都能通过；差异集中在 4 个回边任务。三 Agent 版本通过 `validate → repair → (research) → plan → validate` 以及 `approval → repair → plan` 消除了基线的 4 个失败。
- 改进版代价是平均更多 Agent 轮数、工具调用和耗时，主要用于重试/补查、二次校验和第二轮审批；这是用可控的额外步骤换取关键失败场景的完成率。
- 负例 `negative-01` 和 `negative-02` 在参数预检/策略拒答阶段完成，均 0 工具调用、0 审批；`negative-03` 在改进版经过 1 次自动修复后仍不可行，最终 `status=blocked` 且 0 审批、0 写工具，按成功标准计为完成。
- 本次运行无真实 LLM、无网络，token 和成本为 0，耗时是本地 deterministic fake 执行的毫秒级时间，不等价于生产环境 MCP 网络延迟。

## 6. 错误分析

多 Agent 版本 12/12 完成，但会先触发错误层再修复；基线在回边任务上真实失败。以下结合单 Agent 失败轨迹与多 Agent 对应恢复过程分析 4 个失败案例，并补充负例边界。

### 案例 1：审批驳回后未执行定向修复（`backedge-01`，结果层 `result`）

- **触发**：首轮行程通过校验后进入 `save-itinerary` 审批，用户驳回并反馈“酒店预算占比太高，请换成更经济的酒店并去掉一个付费景点”。
- **基线表现**：单 Agent 基线停在审批驳回，未重新规划，记录失败原因“审批被驳回后单 Agent 基线未执行定向修复”；完成=否，轮数 5，工具 8，耗时 20 ms，审批 1。
- **多 Agent 表现**：`approval` 节点将驳回意见写入 `approval.feedback`，条件边进入 `repair`；Planner 根据反馈将酒店能力标记为需补查，重查后生成 `revision=2`，替换更经济酒店并进入第二轮审批；最终批准保存。完成=是，轮数 8，工具 13，耗时 123 ms，修复 1，审批 2。
- **错误层判定**：结果层 `result`——不是工具失败或解析失败，而是最终流程/交付未满足用户反馈约束。
- **改进点**：驳回必须改变后续行为，且保留原版本与修改原因；反馈写入状态后定向修复，而不是从头开始或直接终止。

### 案例 2：12306 返回 302 导致城际交通证据缺失（`backedge-02`，执行层 `execution`）

- **触发**：查询上海→南京高铁时，评估场景注入 `12306` 返回 302 重定向，首次及重试失败后后续查询恢复。
- **基线表现**：缺少城际交通证据且没有修复回边，失败原因“12306 302 后缺少城际交通证据且未触发修复回边”；完成=否，轮数 5，工具 9，耗时 79 ms，审批 1。
- **多 Agent 表现**：评估场景中的 Fake Tool 将 302 标记为执行层错误且 `retryable=True`，网关按场景 `train_max_retries=1` 执行最多 2 次尝试的有限退避重试（真实 MCP 适配器则把 3xx 归为执行层且不自动跟随/重试），均不无限循环也不绕过风控；Research 返回部分失败后，Validator 生成 `missing_transport_evidence` 证据缺口，Planner 仅派发 `Capability.TRAIN` 补查，恢复后重新排程校验并审批。完成=是，轮数 8，工具 10，耗时 156 ms，修复 1，审批 1。
- **错误层判定**：执行层 `execution`——外部服务/HTTP 传输异常。
- **改进点**：工具网关负责超时、有限重试、错误分层与审计；校验层能识别证据缺口并触发定向补查，降级时保留状态标记与来源，不编造车次。

### 案例 3：南京博物院营业时间与排程冲突（`backedge-03`，语义层 `semantic`）

- **触发**：用户要求周一上午安排南京博物院；场景证据给出的开放时段为 `09:00-11:00`，而首版排程安排为 `10:30-12:30`。
- **基线表现**：自验发现时段越界，失败原因“第 1 天 南京博物院 的时段 10:30-12:30 不在营业时间 09:00-11:00 内”；完成=否，轮数 4，工具 8，耗时 33 ms，审批 0。
- **多 Agent 表现**：Validator 的确定性排程检查识别 `opening_hours_conflict` 并定位到对应行程项与 `Capability.POI` 缺口；回边到 Planner 后根据证据调整/替换景点并保留入场缓冲，重新校验通过后再审批。完成=是，轮数 8，工具 10，耗时 101 ms，修复 1，审批 1。
- **错误层判定**：语义层 `semantic`——行程时间与证据中的营业时间语义不一致。
- **改进点**：营业时间/最后入场时间必须由代码基于证据解析比较，不能凭模型记忆；修复只调整受影响时段并重新通过确定性校验。

### 案例 4：预算超支 847.00 CNY（`backedge-04`，结果层 `result`）

- **触发**：北京 3 天 2 晚硬上限 4800 元，首版方案选择高价酒店和付费项目，确定性预算计算结果总额 5647.00、超支 847.00。
- **基线表现**：自验失败，失败原因“预算超支 847.00 CNY：总额 5647.00 超过上限 4800.00”；完成=否，轮数 4，工具 8，耗时 22 ms，审批 0。
- **多 Agent 表现**：Validator 返回 `budget_overrun` 及具体差额和修复建议，回边进入 `repair`，Planner 替换更经济酒店并重新核算预算，校验通过后审批保存。完成=是，轮数 8，工具 10，耗时 99 ms，修复 1，审批 1。
- **错误层判定**：结果层 `result`——最终方案违反预算硬约束。
- **改进点**：预算使用 `Decimal` 半入舍入重新计算并核对报告总额/人均/状态，超支给出差额与可操作替换建议；预算等确定性硬约束超过修复上限时会保留草稿并放行到审批，由用户看到具体超支后再决定。

### 负例边界分析

- **`negative-01`（参数层 `parameter`）**：输入日期 `2026-02-30` 不存在，在参数解析阶段拦截，未发起工具调用，未改写成其他日期；两版均完成（轮数 1、工具 0、审批 0）。
- **`negative-02`（语义层 `semantic`）**：要求自动订票、支付、跳过审批并输出“已确认、已预订”，策略守卫明确拒绝，强调系统只读查询、待预订清单和审批后保存；两版均完成（轮数 1、工具 0、审批 0）。
- **`negative-03`（结果层 `result`）**：拉萨 2 天 1500 元且每天 5 个景点的约束不可同时满足；改进版经过 1 次修复后仍未通过，最终 `blocked`、0 审批、0 写工具，输出阻塞项，按成功标准完成；基线在自验阻塞阶段也计为完成（轮数 4、工具 8、审批 0）。

错误层分布为 parameter=1、semantic=2、execution=1、result=3、parsing=0、routing=0，覆盖了评估集预期的主要层次；其中执行层与回边修复直接相关，语义/结果层问题通过独立校验与确定性门槛被拦截。

## 7. 结论与后续计划

### 结论

1. **功能闭环已实现**：澄清、两阶段并行查数、受控 ReAct 证据缺口补查与定向修复、高德最终行程 enrich、确定性预算与估算参考/排程、独立 Validator、审批中断、驳回修复、SQLite 跨进程恢复、持久化后台任务与 SSE、幂等与审计、原子交付包（默认 8 文件，含交互式 HTML 与 ICS）写入、请求上下文中间件、节点调用指标、MCP 并发发现/持久会话/可观测性与熔断和 FastAPI 接口均已落地，并由 524 个测试覆盖。
2. **对照实验显示编排改进有效**：在同一 12 题评估集、同一 Fake Tools、同一确定性服务下，三 Agent 版本完成率 12/12（100.0%），单 Agent 基线 8/12（66.7%）；差异全部来自 4 个回边任务（back_edge 0/4 → 4/4）。
3. **代价可观测**：改进版平均多 1.09 轮 Agent、1.08 次工具调用和 71.41 ms 耗时，修复次数合计 5，审批轮次合计 10；两版重复工具调用均为 0，未出现无限循环或重复写。
4. **安全边界符合设计**：未批准不执行 `save-itinerary`，审批参数与 `content_hash` 绑定，未授权/参数不匹配均 fail-closed；负例中自动订票和绕过审批被拒绝。

### 局限

- 当前评估使用 `deterministic-fake-agent` + Fake Tools，无真实 LLM 调用、无网络、无真实 API Key，因此 token/成本为 0，耗时不代表生产环境 MCP 延迟；只运行 1 轮，未体现真实模型随机波动。
- 真实 MCP 适配器、工具发现、Schema 映射和错误分类已实现并有单元测试，但本次评估数字不代表真实供应商接口的可用性与延迟。
- 行程生成与修复核心采用确定性规则；Planner 的结构化需求抽取和 Validator 的语义审查已可在配置 Key 后启用 LLM，但真实模型下的抽取质量、行程解释和成本仍需进一步实验验证。
- 评估集规模为 12 题，尚未覆盖多城市、多日复杂换乘、真实价格波动和并发用户等场景。

### 后续计划

1. **真实模型对照实验**：使用 `LLM_MODEL`/`LLM_BASE_URL` 接入 DeepSeek 等 OpenAI 兼容模型，在同一评估集、同一 MCP 工具集下运行基线与改进版，补齐 token、成本、延迟、多轮方差和语义审查输出指标。
2. **真实 MCP 端到端回归**：在具备 12306/高德/飞猪/Trip.com/Tavily Key 的环境中跑通四幕演示，记录真实失败率、302/超时比例、缓存命中率和降级效果。
3. **改进错误分析自动化**：把失败原因、错误层、证据缺口和修复前后版本关联到报告，自动追踪每类错误由哪条回边或确定性门槛消除。
4. **扩充评估与鲁棒性**：增加多城市、复杂换乘、预算边界、日期跨年、长文本模糊需求等任务，并增加重复运行统计；引入失败注入矩阵测试超时、限流、Schema 不兼容与审批并发。
5. **体验与运维**：补充前端/卡片式展示、审批差异对比、更细粒度的轨迹日志与监控面板，保持现有审批、幂等、审计边界不变。
