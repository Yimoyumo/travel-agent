# 旅游 Agent 设计文档

## 1. 目标

构建一个可复核的旅行规划 Agent，核心流程：

```text
需求澄清 → 并行查数 → 生成行程 → 独立校验 → 用户审批 → 保存交付包
```

第一版采用 **3 个 Agent + 确定性服务**，优先保证执行效率、流程简单和结果可复核，不追求 Agent 数量。

## 2. 基本原则

1. **主 Agent 统一编排**：负责需求澄清、查询计划、行程生成和修复。
2. **检索 Agent 统一查数**：负责并行调用 12306、高德、飞猪/Trip.com、Tavily。
3. **校验 Agent 独立审查**：负责语义一致性、证据完整性和问题定位，不直接修改行程。
4. **确定性代码负责最终门槛**：预算、排程约束、时间冲突、状态和链接校验必须通过代码检查。
5. **所有事实带证据**：来源、抓取时间、状态、查询参数和跳转链接。
6. **不虚构实时信息**：查不到就标记“待确认”或“估算”。
7. **用户审批后写入**：校验通过后展示结构化写参数，用户批准后才能保存行程交付包。
8. **业务查询只读，不自动交易**：不自动订票、下单或支付；正式交付包写入必须经过权限校验、审批、幂等和审计。

## 3. 总体架构

```text
用户 / API
   │
   ▼
Planner Agent
   ├── 需求澄清
   ├── 生成查询计划
   ├── 调用 Research Agent
   ├── 生成预算与排程
   └── 根据校验结果修复
   │
   ▼
Research Agent
   ├── 12306 城际交通
   ├── 高德 POI / 路径 / 天气
   ├── 飞猪或 Trip.com 酒店 / 景点（含门票价格参考）
   └── Tavily 攻略兜底
   │
   ▼
证据与候选集
   │
   ▼
Planner Agent: 生成行程与预算
   │
   ▼
Validator Agent: 独立语义审查
   │
   ▼
确定性服务
   ├── 预算计算复核
   ├── 排程约束检查
   ├── 时间冲突检查
   ├── 来源与状态检查
   └── 链接检查
   │
   ▼
用户审批
   ├── 批准 save-itinerary
   ├── 驳回并填写意见
   └── 取消
   │
   ▼
save-itinerary 写工具
   ├── 权限校验
   ├── 幂等去重
   └── 结构化审计
   │
   ▼
行程卡片与旅行交付包
```

### 3.1 为什么保留 3 个 Agent

- 景点、交通、酒店、门票的差异主要由工具适配器处理，不需要每个品类一个 Agent。
- 预算和排程需要确定性计算，拆成多个 Agent 只会增加延迟和不一致。
- 校验需要独立视角，因此单独设置 Validator Agent，避免 Planner 自验自批。
- Validator Agent 只做语义审查和问题定位，最终通过条件仍由确定性校验器决定。
- 主 Agent 已经承担 Supervisor 职责，不再增加独立 Supervisor。

### 3.2 多 Agent 与图编排的关系

多 Agent 仍然采用 LangGraph 图编排，分为两层：

1. **主图负责流程编排**
   - 控制需求澄清、并行查数、行程生成、校验、用户审批和输出。
   - 通过条件边控制修复循环和审批分支。
   - 通过 `interrupt` 实现用户澄清和用户审批。
   - 通过 Checkpointer 保存暂停、恢复和版本状态。

2. **Agent 作为子图或节点执行**
   - `Planner Agent`：主控制子图，负责任务分解、行程生成和修复决策。
   - `Research Agent`：工具子图，内部并行调用数据源。
   - `Validator Agent`：校验子图，执行语义审查并调用确定性校验服务。

Agent 之间不进行无限制的自由 Handoff，而是通过主图节点、结构化状态和条件边协作。这样既保留多 Agent 的独立上下文，又保证整体流程简单、可控、可恢复。

### 3.3 图编排设计图

```mermaid
flowchart TD
    START(["START"]) --> CLARIFY["clarify<br/>Planner 需求提取/澄清"]
    CLARIFY -->|"信息缺失"| ASK["ask_clarification<br/>interrupt 等待用户回答"]
    ASK -.->|"提交 answers 后恢复"| CLARIFY
    CLARIFY -->|"信息完整，生成 ResearchTask"| RESEARCH["research<br/>Research Agent 并行查数<br/>+ 可选 ReAct 补查缺口"]

    RESEARCH --> PLAN["plan<br/>Planner 生成行程/预算/排程<br/>（修复模式可含 RepairAgent）"]
    PLAN --> ENRICH["enrich<br/>坐标/详情、交通衔接、链接、雨天备选、费用估算<br/>+ 可选 ReAct 缺口补查"]
    ENRICH --> VALIDATE["validate<br/>Validator 语义审查 + 确定性校验"]

    VALIDATE -->|"PASS"| REQUEST["request_approval<br/>生成 save-itinerary 参数"]
    VALIDATE -->|"NEEDS_REPAIR 且未超修复上限"| REPAIR["repair<br/>prepare_repair 生成定向修复任务"]
    VALIDATE -->|"NEEDS_REPAIR 达上限<br/>附风险提示放行"| REQUEST
    VALIDATE -->|"BLOCKED / 无报告"| END(["END"])

    REPAIR -->|"需要补查能力"| RESEARCH
    REPAIR -->|"只需调整方案 / 用户反馈"| PLAN

    REQUEST --> APPROVAL["approval<br/>interrupt 等待用户决定"]
    APPROVAL -->|"approve（授权 itinerary:write）"| SAVE["save<br/>save-itinerary 写工具<br/>权限/幂等/审计/原子写包"]
    APPROVAL -->|"reject 且未达审批上限"| REPAIR
    APPROVAL -->|"reject 达上限 / cancel"| END
    SAVE --> END

    MCP["MCP 数据源层<br/>12306 / 高德 / 飞猪 FlyAI / Trip.com / Tavily<br/>持久会话 + 并发发现 + 冷却重试 + 熔断"]
    GATEWAY["ToolGateway<br/>Schema 校验 / 权限 / 缓存 / 限流 / 重试 / 审计"]
    CHECKPOINT[("SQLite Checkpointer<br/>跨进程恢复")]
    AUDIT[("JSONL 审计日志")]

    RESEARCH <--> GATEWAY
    ENRICH <--> GATEWAY
    GATEWAY <--> MCP
    CHECKPOINT -.-> CLARIFY
    CHECKPOINT -.-> APPROVAL
    SAVE -.-> AUDIT
```

节点执行/LLM 视角（详细工具清单见下表）：

```mermaid
flowchart LR
    C["clarify<br/>固定 1 次结构化 LLM<br/>planner.extract_constraints<br/>无 MCP 工具"] --> R["research<br/>确定性并行 MCP 工具<br/>+ 可选 ReAct gap loop<br/>每步 1 次 LLM"]
    R --> P["plan<br/>首次：纯确定性无 LLM<br/>修复：预查询 + ReAct fact loop<br/>+ 固定 1 次 planner.repair_proposal"]
    P --> E["enrich<br/>确定性 MCP 增强/估价<br/>+ 可选 ReAct gap loop<br/>每步 1 次 LLM"]
    E --> V["validate<br/>固定 1 次语义审查 LLM<br/>validator.semantic_review<br/>+ 确定性校验"]
    V --> A["request_approval / approval<br/>无 LLM；interrupt"]
    A --> S["save<br/>无 LLM；save-itinerary 写工具"]
```

图例：

- 实线箭头：主流程与条件分支。
- 虚线箭头：持久化 Checkpointer / 用户恢复路径 / 审计。
- `interrupt` 节点：用户澄清和用户审批。
- 确定性 `Validator`：最终硬约束门槛，不由 LLM 单独决定。
- ReAct 受 `REACT_MAX_STEPS` / `REACT_MAX_TOOL_CALLS` / `REACT_TIMEOUT_SECONDS` / 只读白名单限制；任一模型调用失败回退确定性流程。

### 3.4 节点 LLM / ReAct 与工具使用清单

约定：**固定一次**指该节点每次执行最多发起 1 次结构化 LLM 调用（未配置模型时跳过）；**ReAct** 指有步数上限的“模型决策 → 只读工具 → 观察结果”循环，每次迭代 1 次结构化 LLM 调用。当前 `REACT_MAX_STEPS=5`、`REACT_MAX_TOOL_CALLS=8`、`REACT_TIMEOUT_SECONDS=60`。

| 节点 | LLM / ReAct 模式 | Prompt / 触发条件 | 使用的工具 / 数据源 |
|---|---|---|---|
| `clarify` | **固定 1 次结构化 LLM**（可选，按 `raw_input` 缓存） | `PLANNER_EXTRACT_CONSTRAINTS`；仅补齐确定性正则没提取到的字段，失败静默回退规则解析 | 无 MCP 工具；仅本地规则 + 结构化抽取 |
| `research` | **确定性工具流程 + 可选 ReAct gap loop**（无固定 LLM 调用） | 确定性：两阶段并行查数；ReAct：存在证据缺口且模型+ReAct 开启时运行 `RESEARCH_GAP_REACT`，每步 1 次 LLM | 确定性：`search-trains`、`search-weather`、`search-pois`、`search-web`、`geocode-address`、`search-hotels`（POI 后带附近景点/排序）、`get-poi-detail`、`search-nearby`、`search-route` 等；ReAct 白名单：TRAIN/ROUTE/WEATHER/POI/HOTEL/WEB/GEOCODE/POI_DETAIL/NEARBY，优先原生 `maps_*`、`search_hotel(s)`、`search_poi/search_attractions`、`tavily_search`、`train.query_train_tickets` 等；ReAct 不可用时景点缺介绍会确定性调用 1 次 `search-web` |
| `plan` | 首次：**纯确定性（无 LLM）**；修复模式：**ReAct fact loop + 固定 1 次结构化 LLM** | 正常 `generate_itinerary` 确定性选候选/排程/预算；修复时 RepairAgent 先确定性预查询（酒店/博物馆雨天备选，最多 2 次），再跑 `REPAIR_FACT_REACT` ReAct 循环，最后固定调用一次 `PLANNER_REPAIR_PROPOSAL` 生成 `RepairProposal`，由 `repair_ops` 确定性校验应用；失败回退确定性重排 | 正常无外部工具；修复模式预查询 `search-hotels`（可带 `poi_name`+`sort=distance_asc`）、`search-pois`；ReAct 白名单：WEATHER/POI/HOTEL/WEB/GEOCODE/POI_DETAIL/NEARBY/ROUTE/TRAIN |
| `enrich` | **确定性 MCP 增强 + 可选 ReAct gap loop**（无固定 LLM 调用） | 确定性：POI 详情/坐标、路线/打车/导航/专属地图链接、周边、雨天备选、Tavily 费用估算（最多 8 组）；存在雨天室内备选或未知费用缺口且 ReAct 开启时运行 `RESEARCH_GAP_REACT`，每步 1 次 LLM | 确定性：`get-poi-detail`、`geocode-address`、`search-route`、`create-taxi-link`、`create-nav-link`、`create-personal-map`、`search-nearby`、`search-web`（费用估算/天气备选兜底）；ReAct 白名单同 `research` |
| `validate` | **固定 1 次结构化 LLM 语义审查** + 确定性校验 | `VALIDATOR_SEMANTIC_REVIEW`；每次进入 validate 节点最多 1 次；模型失败回退确定性校验；无 ReAct | 不调用外部工具；只调用本地确定性校验服务（预算/排程/天气/证据/链接等） |
| `repair` | 无 LLM / 无 ReAct（仅生成修复任务与路由） | 确定性 `prepare_repair`：根据校验 gaps/硬错误或用户驳回反馈生成定向 `ResearchTask`，决定回 `research` 或 `plan`，并递增修复计数 | 无直接工具调用 |
| `request_approval` / `approval` | 无 LLM / 无 ReAct | 确定性构建 `save-itinerary` 参数；`approval` 使用 LangGraph `interrupt` 等用户 approve/reject/cancel | 无工具调用 |
| `save` | 无 LLM / 无 ReAct | 校验审批状态、revision、scope，通过网关执行写工具；幂等重放与审计 | `save-itinerary`（唯一写工具） |

> 当前 MCP 没有独立门票查询工具：`search-tickets` 与 TICKET 能力请求已移除，景点结果中的门票价格仅作参考。无业务调用路径的 `reverse-geocode`/`maps_regeocode`、`measure-distance`/`maps_distance` 以及 `maps_schema_navi`/`take_taxi`/`personal_map` 的 native 重复注册也已清理；`create-nav-link`、`create-taxi-link`、`create-personal-map` 仍由 canonical 工具在 enrich 阶段使用。

## 4. Agent 职责

### 4.1 Planner Agent

职责：

- 提取目的地、日期、出发地、人数、预算、节奏和偏好。
- 信息不足时通过 `interrupt` 向用户批量提问。
- 将需求转换为结构化查询计划。
- 调用 Research Agent 获取证据和候选。
- 选择景点、餐饮、交通、酒店和门票候选；多日行程分别选择去程与返程车次，并使用证据中的真实发到站时刻。
- 调用确定性预算与排程服务生成行程；交通/门票/餐饮按人数计费，住宿按晚数计费。
- 根据校验结果进行最多一轮修复。
- 在校验通过后提交 `save-itinerary` 审批，并将驳回意见写入状态后定向修复。
- 输出用户可理解的行程说明。

模块划分（Planner 已拆分为包，旧模块名保留兼容 facade）：

- `agents/planner/agent.py`：PlannerAgent 入口、澄清、LLM 约束抽取和查询计划编排。
- `agents/planner/extraction.py`：模型约束抽取与缺失字段补全逻辑。
- `agents/planner/research_plan.py`：`plan_research`、查询能力/新鲜度要求与修复计划。
- `agents/planner/itinerary.py`：行程生成、候选选择、预算行和每日交通衔接组装。
- `agents/planner/weather_backups.py`：真实天气证据覆盖判断与雨天室内备选选择（备选与主行程互斥）。
- `agents/planner/scoring.py`：兴趣同义词匹配、酒店按景点核心区选址与区位说明、兴趣覆盖提示。
- `agents/planner/reminders.py`：费用、天气、酒店、景点、交通等待确认/风险提醒聚合。
- `agents/planner/parsing.py`、`common.py`、`constants.py`：解析、共享状态/哈希/文案常量。
- `agents/planner/repair_agent.py`、`repair_models.py`、`repair_ops.py`：校验失败/用户驳回时的有界 ReAct 补查、结构化 `RepairProposal` 与确定性应用（候选/证据引用校验、预算重算）。
- 旧 `planner.py`、`planner_parsing.py`、`planner_common.py`、`planner_itinerary.py` 仅作 re-export 兼容。

限制：

- 不直接调用供应商工具。
- 不能修改原始证据。
- 不能自行宣布校验通过。
- 不能编造价格、余票、车次或营业时间。

### 4.2 Research Agent

职责：

- 接收结构化 `ResearchTask`。
- 并行执行互不依赖的工具调用。
- 对结果做基础规范化、去重和状态标记；按兴趣分别查询 POI，并保留查询关键词用于景点/餐饮分类。
- 景点与酒店联合检索：先查 POI 候选，再规划酒店查询；酒店工具 Schema 支持时自动传入首个匹配景点名（`poi_name`）并使用距离排序（`sort=distance_asc`），优先获取景点附近酒店，而不是只按城市最低价查询。
- Tavily/WEB 是默认研究能力：既生成通用攻略摘要，也用于为缺少介绍的景点补查“目的地 + 景点名 + 介绍/攻略”，保留来源链接；攻略网页只作参考，不能作为天气备选。
- 多日行程查询去程与返程铁路；返程优先选择 14:00 后发车车次，避免与当天活动冲突。
- 返回 `ResearchResult`，包含候选、证据、警告和失败项。

工具范围：

| 品类 | MCP / 工具来源 |
|---|---|
| 城际交通 | 12306-train-mcp 托管端点 |
| 市内交通 | 高德官方 MCP：路径规划工具 |
| 景点 / POI | 高德官方 MCP：POI 工具 + Tavily MCP |
| 天气 | 高德官方 MCP：天气工具 |
| 酒店 / 景点（含门票价格参考） | 飞猪 FlyAI MCP，失败时切换 `china-travel-mcp==1.0.2` |
| 攻略 | Tavily 官方远程 MCP |

后置增强（主图 `enrich` 节点）：

- 针对最终生成行程中的真实行程项调用高德 POI 详情回填坐标/地址，复用已有详情证据；
- 对酒店/到达站/返程站按需地理编码，基于实际行程项构建每日交通衔接（`search-route`）和打车唤端链接（`create-taxi-link`）；
- 为有坐标的行程项生成高德导航链接（`create-nav-link`）与打车唤端链接，并按天生成专属地图（`create-personal-map`）；这些原始 `amapuri://` 深链保存在结构化数据中，交付包渲染时转换为浏览器可用的 `https://uri.amap.com/...` 地图/路线链接，无法网页化的专属地图链接不渲染；
- 按真实坐标做周边搜索（`search-nearby`），融合结果证据；内部 warnings 保留工具/模型诊断供日志与排障，写入行程 `risks` / `pending_confirmations` 前以及 API/交付包展示前会过滤 MCP 参数忽略、工具调用异常、ReAct 模型解析失败等内部技术信息；外部失败/缺坐标只保留用户可理解的提醒，不中断主流程。
- 配置真实模型且启用 `REACT_AGENTS_ENABLED` 时，确定性查数/增强后运行有界 ReAct 循环（`agents/react/`）：工具目录与参数 Schema 直接取 MCP discovery 结果（`tools/mcp/native.py`），只暴露只读工具并过滤疑似写操作/预订类 MCP 工具；步数/工具次数/超时上限与重复调用/无进展停止；Research 补能力失败、缺坐标、雨天室内备选、景点介绍与费用待确认等缺口（Tavily 可用时查询网页资料，费用只写估算参考），Enrich 只补可执行的雨天备选并重新附加，并用 Tavily 为未知费用项写回估算参考价（不计入确认总额）；无模型或失败时回退确定性流程。
- 提示词统一位于 `prompts.py`（当前 `travel-agent-prompts-v6`）：搜索缺口与事实补查提示词要求先补硬缺口、每轮单工具、严格遵循工具 Schema、失败最多重试一次；修复提案提示词给出规划注意事项（硬约束、景点/酒店联动、节奏缓冲、兴趣与雨天取舍、价格口径、最小改动）和按问题类型的操作规则；语义审查提示词接收精简证据摘要并校准 hard/warning 级别。

模块划分（Research 已拆分为包，旧 `agents/research.py` 导入路径由包 `__init__.py` 保持）：

- `agents/react/loop.py`、`models.py`、`policies.py`：跨 Research/Repair 复用的有界 ReAct 循环、策略与只读工具白名单。
- `agents/research/gap_loop.py`：Research/Enrich 的确定性 gap 检测、ReAct 补查与结果合并。

删除行程时（`DELETE /trips/{trip_id}`）依次清理 LangGraph 检查点、审批与行程注册记录、`trip_runs`/`trip_run_events` 以及交付包目录；存在 queued/running 后台任务时返回 409，避免与正在执行的写入竞争。

- `agents/research/pipeline.py`、`planning.py`：两阶段并行查数与查询计划。
- `agents/research/enrichment.py`、`enrichment_legs.py`：最终行程高德增强、交通腿与唤端链接。
- `agents/research/normalization.py`、`helpers.py`、`routes.py`、`base.py`、`models.py`、`constants.py`：归一化、站点/坐标/路线辅助和状态模型。

限制：

- 只执行查询计划内与最终行程 enrich 所需的工具调用。
- 受全局工具次数、超时和配额限制。
- 不进行最终排程和预算决策。
- 查询失败时返回明确状态，不使用模型补造数据。

### 4.3 Validator Agent

职责：

- 独立检查行程是否满足用户约束。
- 检查证据是否支撑行程中的关键事实。
- 发现时间、地理、天气、预算和状态表述上的语义问题。
- 定位问题来源，并给出定向修复建议。
- 调用确定性校验服务，形成最终校验报告。

限制：

- 不直接修改行程、预算或证据。
- 不能把语义审查通过当作最终通过。
- 不能编造缺失证据来消除问题。
- 不直接调用供应商工具；需要补查时返回建议，由 Planner 决定是否派发 Research Agent。

输出：

```text
ValidationReport
├── status                 pass / needs_repair / blocked
├── hard_errors[]
├── warnings[]
├── evidence_gaps[]
├── suggested_actions[]
└── reviewed_at
```

## 5. LangGraph 流程

```mermaid
flowchart TD
    A[START] --> P[Planner Agent: 需求澄清]
    P --> Q{需求是否完整?}
    Q -- 否 --> U[向用户提问 interrupt]
    U --> P
    Q -- 是 --> R[Research Agent: 并行查数]
    R --> E[证据合并与候选集]
    E --> S[Planner Agent: 预算与排程]
    S --> EN[Research Agent: enrich 最终行程高德增强与交通链]
    EN --> VA[Validator Agent: 独立语义审查]
    VA --> V[确定性校验器]
    V -->|通过| C[用户审批 interrupt]
    C -->|批准| W[save-itinerary 写工具]
    W --> O[输出行程卡片与交付包]
    C -->|驳回并反馈| F[Planner Agent: 定向修复]
    C -->|取消| X[结束]
    V -->|失败且未修复| F
    F --> R2[Research Agent: 只补查缺失项]
    R2 --> S
    V -->|达到修复上限且仅剩语义问题| C
    V -->|确定性硬约束失败| D[输出草稿与阻塞项]
    O --> Z[END]
    D --> Z[END]
    X --> Z[END]
```

第一版只允许一次自动修复；用户审批最多两轮，避免无限调整。达到修复上限后不再阻塞，统一自动放行到人工审批，并在行程风险与待确认项中写明“已达到自动修复上限”；预算、排程、时间冲突、参数等问题会逐项展示，由用户决定批准、驳回或重新规划。超过审批轮次后保留行程预览和用户意见，不执行写工具。

## 6. 状态模型

为满足检查点与恢复要求，父图状态收敛为 8 个顶层字段。追加型字段必须显式声明 Reducer。

| 字段 | 内容 | 更新方式 | Reducer / 合并规则 |
|---|---|---|---|
| `request` | 原始输入、约束、澄清答案、默认假设 | 覆盖 | `replace` |
| `research_task` | 当前查询计划、工具预算、时效要求 | 覆盖 | `replace` |
| `evidence` | 证据列表 | 追加并去重 | `merge_by_evidence_id` |
| `candidates` | 景点、交通、酒店、门票候选 | 追加并去重 | `merge_by_provider_external_id` |
| `itinerary` | 行程、预算、`revision` | 覆盖 | `replace` |
| `validation` | Validator 报告、确定性问题清单 | 覆盖报告、合并问题 | `merge_by_issue_code_and_item_id` |
| `approval` | 审批状态、结构化写参数、驳回意见、轮次 | 覆盖 | `replace` |
| `runtime` | 当前状态、修复次数、节点轨迹、指标 | 覆盖状态、追加轨迹 | `merge_runtime` |

关键规则：

- `evidence` 和 `candidates` 不保存供应商全文，只保存规范化字段、URL、标题和原始响应哈希。
- `approval.feedback` 必须写入状态，驳回后回到 Planner 修复，不能从头开始。
- `runtime.next_node`、`runtime.last_step`、`runtime.progress` 必须进入检查点快照。
- Agent 私有消息历史和中间草稿放在各自 Subgraph 私有状态中，不直接进入父图共享状态。

需求澄清字段与默认策略：

- 必填字段：`origin`、`destinations`、`date_range`、`travelers`；澄清阶段只追问这些真正缺失的必填信息，根据用户输入与历次回答动态计算缺口，可多轮暂停直到必填项齐全。
- 日期只询问单个出发日期；若 `trip_days` 也缺失则同时询问旅游天数，`date_range` 由出发日期和 `trip_days` 自动推导（`end_date = start_date + trip_days - 1`）；未回答旅游天数时沿用默认 3 天并记录默认假设。
- 可选字段：`budget_range`、`intercity_transport`（`train` / `flight` / `car` / `bus` / `flexible`）、`local_transport`（`public_transit` / `walking` / `cycling` / `driving` / `flexible`）、`trip_days`、`pace`（`relaxed` / `balanced` / `packed`）、`interests`；不在澄清阶段固定逐项提问，用户原始输入或澄清回答中明确提到时仍会被抽取。
- `DateRange.days` 按含首尾日期计算；`constraints.trip_days` 与 `constraints.date_range.days` 同时存在时必须一致，否则触发模型校验错误。
- 必填字段齐全后，未提供的可选字段自动应用默认值并写入 `default_assumptions`：预算默认 5000 CNY 以内，城际与市内交通默认 `flexible`，节奏默认 `balanced`，兴趣默认 `["景点"]`，天数优先取日期范围天数，否则默认 3 天。
- 兼容历史检查点/API 直接提交的“跳过/不确定/都可以”回答：可选字段仍会解析为默认值并记录到 `clarification_answers`。
- `runtime.next_node=ask_clarification` 在仍有缺失必填字段时决定图路由；必填字段完整后进入查数阶段。

## 7. Agent 通信协议

### 7.1 ResearchTask

```text
ResearchTask
├── destinations[]
├── date_range
├── origin
├── travelers
├── budget_range
├── intercity_transport
├── local_transport
├── interests[]
├── required_capabilities[]
├── tool_budget
└── freshness_requirements
```

### 7.2 ResearchResult

```text
ResearchResult
├── status                 success / partial / failed
├── candidates[]
├── evidence[]
├── warnings[]
├── failed_capabilities[]
└── fetched_at
```

证据统一包含：

```text
Evidence
├── evidence_id
├── provider
├── capability
├── query
├── fetched_at
├── ttl
├── status                 live / cached / estimated / unavailable / conflicting
├── data
├── source_url
├── action_url
├── link_type
└── raw_hash
```

## 8. 数据源与降级

| 品类 | 首选 MCP | 连接方式 | 降级 |
|---|---|---|---|
| 城际交通 | 12306-train-mcp | Streamable HTTP：`https://mcp.pianam.cn/train-mcp/mcp` | 新鲜缓存、官方查询链接、标记待确认 |
| 市内交通 | 高德官方 MCP | Streamable HTTP：`https://mcp.amap.com/mcp?key=...` | 直线距离估算并标记 |
| 天气 | 高德官方 MCP | 同上，调用天气工具 | 新鲜缓存；无数据则不输出天气结论 |
| 景点 / POI | 高德官方 MCP | 同上，调用 POI 工具 | Tavily MCP 补充，标记来源 |
| 酒店 / 景点（含门票价格参考） | 飞猪 FlyAI MCP | stdio：本地固定安装（`make install-mcp`）后由 `node` 直接运行 `flyai-mcp-server` | `china-travel-mcp==1.0.2`（Trip.com） |
| 攻略 | Tavily 官方 MCP | Streamable HTTP：`https://mcp.tavily.com/mcp/` | 仅使用结构化数据，标记攻略缺失 |

实现约束：

- 使用 `langchain-mcp-adapters` 的 `MultiServerMCPClient` 统一连接 HTTP 与 stdio MCP；每个 server 由一个独立 daemon 事件循环线程持有长期 `ClientSession`（`MCPSessionManager`），跨线程/跨 loop 调用复用到同一会话，异常后按冷却时间重连，关闭时退出会话上下文并清理 stdio 子进程。`MCPToolAdapter` 在注入 session manager 时通过 `manager.list_tools` 发现并通过 `PersistentMCPTool.ainvoke` 调用，保留无 `.session` 的旧客户端 `get_tools` 兼容路径。
- 按 server 并发发现 MCP 工具（每 server 独立超时），单点超时/失败不影响其他 server，结果按配置顺序确定合并并映射到项目规范工具名；成功结果缓存复用，失败项按冷却时间重试，`/tools/status?refresh=true` 可强制全量刷新，`ensure_mcp_discovery` 每次触发受冷却约束的发现。FastAPI lifespan 后台预热 discovery（`MCP_WARMUP_ENABLED`），不阻塞 `/health`；同步节点与后台预热之间的跨 loop/跨线程发现由共享 future 单飞。
- stdio 启动前解析命令与脚本路径（支持 `~`、项目相对路径、PATH 与 `~/.local/bin` / `~/.cargo/bin` 回退）并做缺失预检；飞猪固定依赖安装在 `tools/mcp_servers/flyai`，由本地 `node` 脚本启动，避免运行时 `npx` 拉取 GitHub；`make install-mcp` 安装锁定依赖。
- 可观测性与熔断：`MCPObservability` 线程安全记录每 server / 工具发现与调用次数、失败、耗时；`CircuitBreaker` 按 server 实现 closed/open/half_open 状态机，发现与真实工具调用失败计入熔断，circuit open 时跳过真实调用并尝试回退 provider（全部熔断返回结构化 `circuit_open`），恢复超时后 half-open 试探；`/tools/status` 返回 `servers` 诊断（可用性、最近错误/重试时间、发现/调用统计、工具快照、熔断状态与剩余冷却）。
- 飞猪正式 Key 使用 `FLYAI_API_KEY`（兼容旧名 `FLIGGY_API_KEY`），由 MCP wrapper 转交给 `flyai-cli`。
- 不手写高德、飞猪、Trip.com、Tavily 的 HTTP 接口。
- MCP 返回结果由项目 Normalizer 转为 `Evidence` 和 `Candidate`。
- 第三方 MCP 包固定版本或锁定来源，避免运行时随意升级。
- 12306 托管端点只读、限速 200 次/分钟/IP，可能偶发 302。工具网关必须做超时、退避、限流和缓存，不能循环重试或绕过风控；真实网络超时设置为铁路/攻略 20 秒、高德/景点 15 秒、酒店 30 秒。
- 当前城际实时工具仅覆盖 12306 铁路。若用户偏好为 `flight` / `car` / `bus`，Research Agent 保留 `ResearchTask.intercity_transport` 中的用户偏好，不静默忽略，仍按铁路查询，并在 `warnings` 中明确提示“当前城际实时工具仅覆盖 12306 铁路，已按铁路查询，其他交通偏好需人工确认”；`train` 与 `flexible` 不产生该降级警告。

## 9. 独立校验与确定性门槛

`Validator Agent` 负责独立语义审查，输出 `ValidationReport`。最终输出必须同时满足：

1. `Validator Agent` 没有未处理的 `hard_errors`。
2. 确定性校验器通过所有硬约束检查。
3. 软警告被保留并展示在交付包中。
4. 用户已批准当前 `revision` 的 `save-itinerary` 结构化参数。
5. 写工具执行成功并通过幂等与审计检查。

以下内容不由 LLM 最终决定：

- 预算加减和人数分摊。
- 日期、时区和时间重叠。
- 营业时间、最后入场时间。
- 交通耗时与换乘缓冲。
- 证据是否存在、是否过期。
- 信息状态是否与证据一致。
- 链接协议和域名白名单；所有来源链接必须为 HTTPS，预订/跳转链接还必须属于官方或合作旅行域名。
- 是否出现未获供应商支持的“已确认”或“已预订”。

预算字段口径（`Budget`）：

- `total` / `per_person` 只统计 `cost_known=True` 的已确认费用；
- `estimated_total` / `estimated_per_person` 统计未确认但有参考价的估算分项，包括 Tavily 网页参考价与飞猪最低价房型起价等；
- `reference_total` / `reference_per_person` 为已确认费用与估算参考费用之和，只用于展示「参考费用（含估算）」「人均参考（含估算）」，不将估算视为确认价；
- `within_budget` 仍按保守口径计算：已确认费用超出上限为 `False`，存在未确认项时不判为 `True`，只在全部费用已知且未超限时为 `True`；
- 预算明细行保留未确认项的估算金额，并区分标注「估算」与「待确认」。

校验失败时只做定向修复：

- 缺交通证据 → 只补查交通。
- 时间冲突 → 调整顺序或替换候选。
- 预算超支 → 替换酒店、交通或付费项目。
- 无法修复 → 输出草稿和阻塞项。

## 10. 用户审批

校验通过后进入 `awaiting_approval`，向用户展示行程预览和**结构化写参数**。第一版的副作用动作是 `save-itinerary`，即保存行程交付包。

审批参数示例：

```json
{
  "trip_id": "trip-2026-001",
  "revision": 3,
  "output_dir": "output/trip-2026-001",
  "formats": ["md", "json"],
  "content_hash": "sha256:...",
  "overwrite_policy": "reject_if_exists"
}
```

用户可以选择：

1. **批准**：授予 `itinerary:write` scope，执行 `save-itinerary`。
2. **驳回并填写意见**：将意见写入 `approval.feedback`，退回 Planner 定向修复，重新校验后再次审批。
3. **取消**：结束本次规划，不执行写工具。

规则：

- 审批对象是具体写参数，不是模型生成的自然语言摘要。
- 驳回必须改变后续行为：修改行程或写参数，不能从头开始整条流程。
- 每次调整生成新的 `revision`，保留历史版本和修改原因。
- 用户批准代表同意保存文件，不代表已订票、已预订或已支付。
- 第一版最多进行两轮审批，避免无限调整。
- 进入审批前必须完成需求澄清；澄清阶段只追问缺失的必填信息，未提供的可选偏好默认值写入 `request.default_assumptions`（兼容历史“跳过”回答仍记录到 `clarification_answers`），并在行程预览和交付包中显式保留，审批过程中不得隐式更改。

## 11. 输出交付包

只有用户批准当前 `revision` 的 `save-itinerary` 参数后，才执行写工具并生成正式交付包；未批准时只展示行程预览。写工具必须做权限校验、幂等去重和结构化审计。

```text
trip-package/
├── itinerary.html       # 交互式单文件行程指南（Jinja2 模板 + 内联 CSS/JS）
├── itinerary.md
├── itinerary.ics        # RFC 5545 日历
├── trip.json
├── evidence.json
├── budget.md
├── booking-checklist.md
└── manifest.json
```

默认格式为 `md`、`json`、`html`、`ics`（`SUPPORTED_FORMATS` 也支持别名 `ical`/`icalendar` 映射到 `ics`）。HTML 模板与静态资源位于 `rendering/templates/`、`rendering/static/`，渲染时内联为单文件并自动转义。

行程卡片以精简、可执行为目标：

- 顶部概览只保留日期、路线、预算总额/人均/上限/判断与天气覆盖提醒，不再展示修改原因、内部修改说明或重复的风险摘要；
- 每日行程展示时间线（时间、类型、标题、地点、景点简介/类型/评分/开放时间、酒店星级与参考起价、列车余票与历时、费用状态、非实时信息状态、住宿日期、攻略摘录、来源/预订/高德地图链接和可展开的补充说明），不重复供应商/外部 ID、证据编号、逐项预订状态或原始状态徽章；当高德 POI 缺少文案介绍时，可从 Tavily 网页攻略中按景点名称/别名抽取句子化摘录补充介绍；
- 交通衔接使用紧凑的“起终点 · 方式 · 距离 · 耗时 · 高德路线”行，返程缓冲只展示一次；
- 顶部提供逐日天气预报卡片（天气符号、天气状况、最高/最低温、风向风力、雨天及室内备选提示），每天标题处再显示醒目的天气横幅；雨天备选内联在对应日期且不得与主行程重复，缺少独立室内备选时显式标记待确认，不再单独重复日期与天气；
- 浏览 Tavily 攻略的 WEB 证据并生成“旅行攻略”摘要卡片（标题、摘录、原文链接）；景点标题在攻略中出现时额外显示“攻略摘录”；
- 费用：已知免费标注「免费」，未知显示「费用待确认」；有估算时显示「估算 ...」并在顶部/预算摘要展示「参考费用（含估算）」「人均参考（含估算）」，明确说明非确认价；预算明细放在 `budget.md` 或 HTML 预算区块，主行程不重复完整表格；
- 高德链接统一渲染为 HTTPS 网页地图/路线链接（`uri.amap.com`），不再输出浏览器无法直接打开的 `amapuri://` 链接；
- 风险和待确认项合并去重为“出发前确认”，过滤与预算摘要/雨天备选重复的模板化提醒，清理内部 `provider:id` 引用，并过滤 MCP/ReAct 参数忽略、工具调用异常、模型解析失败等内部技术诊断信息；
- 待预订清单单独放在 `booking-checklist.md` 或 HTML 预订区块（免费项目保留并标注免费）；完整证据、内部 ID、原始枚举代码与修改原因只保存在 `trip.json` / `evidence.json`。

状态分两层：

- 信息状态：`live_verified`、`cached_fresh`、`estimated`、`user_provided`、`stale`、`unavailable`、`conflicting`。
- 预订状态：`not_booked`、`requires_external_booking`、`unavailable`。

禁止把“查询到可售”展示为“已确认”或“已预订”。

## 12. 项目结构

阶段 1~3 重构后目录结构如下；旧模块路径保留为薄 facade/re-export，保证既有 public import 兼容：

```text
travel-agent/
├── pyproject.toml
├── .env.example
├── README.md
├── DESIGN.md
├── AGENTS.md
├── src/travel_agent/
│   ├── config.py
│   ├── prompts.py
│   ├── core/              # hashing / geo / links / mapping / text / time（仅标准库）
│   ├── agents/
│   │   ├── react/         # bounded ReAct loop / models / policies
│   │   ├── planner/       # agent / extraction / research_plan / itinerary / weather_backups / reminders / repair_agent / repair_models / repair_ops
│   │   ├── research/      # pipeline / planning / enrichment / enrichment_legs / gap_loop / cost_estimation / normalization / helpers / routes
│   │   ├── validator.py
│   │   ├── model_factory.py / structured.py / protocols.py
│   │   └── 兼容 facade：planner_common.py / planner_parsing.py / planner_itinerary.py
│   ├── graph/
│   │   ├── builder.py     # 图编译与注册
│   │   ├── runtime.py
│   │   ├── nodes/         # clarify / research / plan / enrich / validate / repair / approval / save
│   │   └── state.py
│   ├── tools/
│   │   ├── mcp/           # specs / aliases / params / compatibility / discovery / adapter / errors / queries
│   │   ├── normalizing/   # models / payload / provider_fields / result
│   │   ├── mcp_connections.py / base.py / registry.py / gateway.py / fake.py / write_itinerary.py
│   │   └── 兼容 facade：mcp_schemas.py / mcp_adapter.py / normalizers.py
│   ├── services/
│   │   ├── validation/    # options / helpers / links / budget / weather / evidence / service
│   │   ├── scheduling/    # models / opening_hours / checks / repair
│   │   ├── budget.py / evidence.py / weather.py / transport.py / cache.py / metrics.py / user_messages.py
│   │   ├── database.py / run_store.py / run_coordinator.py / run_events.py
│   │   ├── approval_store.py / audit.py / checkpoint.py / idempotency.py
│   │   └── 兼容 facade：validator.py / scheduler.py
│   ├── domain/            # enums / models / protocols / state
│   ├── rendering/
│   │   ├── renderers.py   # 兼容 facade
│   │   ├── package.py / common.py / labels.py / calendar.py
│   │   ├── markdown/      # itinerary / amap / budget / sections
│   │   ├── html/          # context / days / panels / links / renderer
│   │   ├── templates/     # itinerary.html.j2
│   │   └── static/        # itinerary.css / itinerary.js
│   ├── evaluation/
│   │   ├── scenarios/     # common / normal / back_edge / negative / resolver / toolkit
│   │   └── dataset.py / runner.py / execution.py / report.py / runner_models.py
│   └── api/
│       ├── app.py / middleware.py / schemas.py
│       ├── service.py     # 兼容入口
│       └── bootstrap.py / trips.py / views.py / errors.py
├── evaluation/            # 固定 12 题评估集与说明
├── docs/
├── tests/                 # 按渲染/研究/MCP/评估等主题拆分，共享 helper 在 tests/*_helpers.py
├── frontend/              # Vue 3 + TypeScript + Vite + Naive UI 前端（Pinia / Vue Router / Vitest / ESLint）
└── Makefile / pyproject.toml / uv.lock
```

## 13. 第一版实施顺序

1. 搭建 Python 项目、配置、日志和测试骨架。
2. 定义 8 个顶层状态字段、Reducer、证据、候选、行程、预算、校验报告和审批 Schema。
3. 实现 Fake Tools，先打通 Planner → Research → Validator → 用户审批流程。
4. 实现 `MultiServerMCPClient` 连接管理、工具发现和 Schema 映射。
5. 接入 12306、高德、飞猪、Trip.com、Tavily MCP，并实现结果 Normalizer。
6. 实现确定性预算、排程和校验服务，并接入 Validator Agent。
7. 实现 SQLite 持久化 Checkpointer，验证跨进程暂停与恢复。
8. 实现 `save-itinerary` 写工具、权限校验、幂等键和 JSONL 审计日志。
9. 实现用户审批、驳回修复、行程卡片与交付包导出。
10. 增加模型/工具指标、成本统计、失败注入和审批恢复测试。
11. 建立 12 题评估集，完成基线 vs 改进实验和四幕演示脚本。

## 14. 非目标

第一版不做：

- 多 Agent 自由讨论。
- 每个数据源独立 Agent。
- 自动订票或支付。
- 复杂多目标优化求解器。
- 跨用户社交或协作规划。
- 无限制的自动修复循环。

后续只有在实际指标证明必要时，才考虑拆出独立交通 Agent；校验 Agent 第一版即保留。

## 15. 工具规格

项目对外暴露的是规范化工具名，内部通过 MCP Adapter 映射到具体 MCP Server 工具。每个规范工具仍必须在工具注册表中提供完整参数 JSON Schema、副作用等级、超时和截断上限；MCP 侧 Schema 由启动时的工具发现获得并做契约校验。下表为第一版设计规格摘要。

| 工具名 | 参数 JSON Schema 要点 | 副作用等级 | 超时 | 结果截断上限 |
|---|---|---|---|---|
| `search-trains` | `origin: string`、`destination: string`、`date: string`、`seat_type?: string` | 只读 | 8s | 50 条车次 |
| `search-route` | `origin: object`、`destination: object`、`mode: bus/walk/bike/driving` | 只读 | 5s | 10 条路径 |
| `search-weather` | `city: string`、`start_date: string`、`days: integer` | 只读 | 5s | 7 天 |
| `search-pois` | `city: string`、`keyword: string`、`radius?: integer` | 只读 | 5s | 20 个 POI |
| `search-hotels` | `city: string`、`check_in: string`、`check_out: string`、`guests?: integer`、`key_words?: string`、`poi_name?: string`（附近景点）、`hotel_types?: string`、`hotel_bed_types?: string`、`hotel_stars?: string`、`sort?: string`、`max_price?: integer` | 只读 | 8s | 20 家酒店 |
| `search-web` | `query: string`、`max_results?: integer` | 只读 | 10s | 5 条结果 |
| `save-itinerary` | `trip_id: string`、`revision: integer`、`output_dir: string`、`formats: string[]`、`content_hash: string`、`overwrite_policy: string` | 写入 | 10s | 8 个默认文件（md/json/html/ics） |

`save-itinerary` 参数 Schema 示例：

```json
{
  "type": "object",
  "required": ["trip_id", "revision", "output_dir", "formats", "content_hash", "overwrite_policy"],
  "properties": {
    "trip_id": { "type": "string" },
    "revision": { "type": "integer", "minimum": 1 },
    "output_dir": { "type": "string" },
    "formats": { "type": "array", "items": { "type": "string" }, "maxItems": 6 },
    "content_hash": { "type": "string" },
    "overwrite_policy": { "enum": ["reject_if_exists", "replace_same_revision"] }
  },
  "additionalProperties": false
}
```

工具网关统一处理超时、重试、限流、缓存、截断和错误分类。外部服务不可用时返回明确错误，不静默返回默认值。无调用路径的 `reverse-geocode`/`maps_regeocode`、`measure-distance`/`maps_distance` 及 `maps_schema_navi`/`maps_schema_take_taxi`/`maps_schema_personal_map` native 重复注册已移除；`create-nav-link`、`create-taxi-link`、`create-personal-map` 保留供 enrich 使用。

## 16. 持久化、后台任务与跨进程恢复

- 使用 SQLite 持久化 Checkpointer，数据库文件默认位于 `data/checkpoints.sqlite`；每个超步结束后写入包含 `progress`、`next_node`、完整状态、`last_step`、`revision` 与时间的快照，线程通过 `thread_id` 定位。
- 后台任务与事件持久化在 `RUN_DB_PATH`（默认 `data/runs.sqlite`）的 `trip_runs` / `trip_run_events` 表中；`POST /trips|resume|replan?background=true` 先以 `queued` 状态创建任务，再交由 `RunCoordinator` 后台线程池执行，`GET /trips/{trip_id}/events` 通过 SSE 推送 `run_started`、`node_started`、`node_finished`、`tool_call`、`approval_required`、`clarification_required`、`run_completed`、`run_failed` 等事件。
- 后台任务通过心跳/租约续期；服务启动时先执行 `reset_running_runs()` 将遗留 `running` 任务标记为 `interrupted`，再只恢复 `queued` / `interrupted` 且 `recoverable=1` 的任务，`attempt` 上限为 3。`failed` 以及等待用户输入的 `waiting_approval` / `waiting_clarification` 不会自动重跑。
- 前端 store 在 `liveTrips` 中按行程跟踪后台状态与 SSE 事件，使用 `trackedTripId` 防止其他任务的静默刷新覆盖当前详情；`AppShell` 全局监听 `run_status === "failed"`，无论用户停留在哪个页面都会弹出可关闭的失败通知（按 `run_id + error` 去重）。
- 服务层存储（`run_store.py`、`approval_store.py`、`idempotency.py`）统一通过 `services/database.py` 创建 SQLAlchemy 2.1 Core SQLite Engine（`check_same_thread=False`、WAL、`busy_timeout`、内存库 `StaticPool`），使用事务提交；LangGraph 自身检查点继续使用 `SqliteSaver` 连接方式。
- 行程级锁按 `trip_id` 隔离：同一行程的创建/恢复/重规划串行执行，不同行程可并发；`get_trip`、`get_package`、`list_trips`、`current_interrupts` 等只读接口不获取行程锁，不被长时间规划/补查任务阻塞；MCP discovery 使用跨 loop/跨线程共享 future 单飞与每 server 冷却缓存，后台预热与请求共享同一次发现；持久 MCP session 由独立事件循环线程管理并在服务关闭时回收。
- 副作用动作集中在 `save-itinerary` 工具节点，节点本身保持幂等；幂等结果单独持久化在 `data/idempotency.sqlite`，写入键由 `tool_name + canonical_json_params` 计算，恢复重跑时重复工具调用返回首次结果，审批与控制计划写入 `data/approvals.sqlite` 与 `data/checkpoints.sqlite`。

跨进程演示流程：

1. 进程 A 运行到用户审批点并暂停。
2. 关闭进程 A。
3. 进程 B 使用相同 `thread_id` 启动，加载 SQLite 检查点。
4. 从 `next_node` 或后台任务恢复流程继续，不从头执行。
5. 展示恢复后重复工具调用次数为 0。

## 17. 安全边界、幂等与审计

第一版实现以下四项安全能力：

| 能力 | 设计 |
|---|---|
| 权限 | 会话默认只有 `travel:read`；用户批准写操作后才授予 `itinerary:write` |
| 审批 | `save-itinerary` 进入 `pending_approval`，未批准不执行 |
| 幂等 | 使用 `tool_name + canonical_json_params` 计算 SHA-256 去重键 |
| 审计 | 每次拦截、审批、执行、重试、裁剪、失败写入一行 JSONL |

幂等键示例：

```text
sha256("save-itinerary" + canonical_json(params))
```

审计日志字段：

```json
{
  "event_id": "evt-...",
  "timestamp": "2026-12-15T10:00:00+08:00",
  "trip_id": "trip-2026-001",
  "thread_id": "thread-...",
  "node": "save_itinerary",
  "tool": "save-itinerary",
  "params_hash": "sha256:...",
  "event": "execute",
  "approval_id": "approval-...",
  "result_status": "success",
  "latency_ms": 12,
  "error_layer": null
}
```

## 18. 可观测性与成本

每次模型调用和工具调用记录：

- `call_id`、`call_type`、`name`；
- 输入/输出 token；
- 耗时；
- 估算成本；
- 是否命中缓存；
- 重试次数；
- 错误层；
- 所属节点和 `trace_id`。

单任务汇总指标：

- LLM 调用次数；
- 工具调用次数；
- 总 token；
- 总耗时；
- 缓存命中率；
- 估算成本；
- 修复次数；
- 审批轮次。

工具与 LLM 调用指标通过 ContextVar 节点级作用域镜像采集，在节点更新 `runtime` 时合并进 `runtime.metrics` 并随 checkpoint 持久化；Agent 执行状态页从 `runtime.metrics` 与实时 `tool_call` 事件汇总显示。

请求可观测性由纯 ASGI 的 `RequestContextMiddleware` 提供：生成或透传 `X-Request-ID`，在响应头写入 `X-Process-Time-Ms`，请求结束后输出包含方法、路径、状态码、耗时、客户端与请求 ID 的访问日志；实现不缓冲响应体，保持 SSE 流式输出兼容。

评估报告必须给出平均值和中位数，并标注模型、提示词版本、工具版本和实验条件。

## 19. 评估方案

第一版建立 12 个固定任务：

- 5 个正常任务；
- 4 个需要回边的任务；
- 3 个应该放弃、拒答或输出阻塞项的任务。

每题记录：

- 是否完成；
- Agent 轮数；
- 工具调用次数；
- 耗时；
- token；
- 失败原因；
- 错误层。

错误层统一为：

```text
解析 / 路由 / 参数 / 语义 / 执行 / 结果
```

对照实验：

1. **基线**：单 Agent 自行查数、排程和自验。
2. **改进**：Planner + Research + Validator 三 Agent。
3. 同一评估集、同一模型、同一工具集，只改变编排方式。
4. 额外记录跨进程恢复场景中的重复工具调用次数，验证幂等效果。

至少分析 3 个失败案例，例如：

- 12306 302 导致执行层失败；
- 用户日期参数不合法导致参数层失败；
- 景点营业时间与排程冲突导致语义/结果层失败。

## 20. 现场演示四幕

1. **正常任务**：从输入到审批保存，展示编排图与实际轨迹对应。
2. **失败任务**：注入工具错误或参数错误，展示错误捕获、分类和纠正。
3. **跨进程恢复**：审批点暂停后关闭进程，重启服务从检查点继续，展示重复调用为 0。
4. **人工驳回**：驳回 `save-itinerary` 并填写意见，展示状态写入、退回 Planner、重新校验和再次审批。

## 21. 交付物清单

- 可运行源码与启动脚本；
- `.env.example`，不提交真实 API Key；
- README：架构图、安装、快速开始、真实运行日志、FAQ；
- `DESIGN.md`：需求、编排、状态、工具、审批、幂等、错误分层、评估方案；
- 技术报告：选题与约束、选型取舍、关键实现、评估集、结果对比、错误分析、结论；
- 评估集 JSON 与结果表；
- 2 分钟演示视频，包含失败与恢复；
- 10 分钟答辩 PPT；
- 分工表；
- 典型轨迹日志与审计日志样本。

## 22. 作业要求对照

| 任务书要求 | 当前设计覆盖 | 状态 |
|---|---|---|
| 至少 2 个 Agent，分工不重叠 | Planner / Research / Validator 职责明确 | 已覆盖 |
| 图编排、回边、终止条件、失败兜底 | LangGraph 主图、修复回边、轮数与工具预算上限 | 已覆盖 |
| 贯穿全流程的状态与 Reducer | 8 个顶层字段，追加字段有合并规则 | 已覆盖 |
| 跨进程检查点恢复 | SQLite Checkpointer、后台任务租约恢复、快照字段与恢复流程 | 已覆盖并验证 |
| 副作用前人工审批 | `save-itinerary` 结构化参数审批 | 已覆盖 |
| 驳回后改变行为 | 驳回意见写状态，退回 Planner 修复 | 已覆盖 |
| 至少一个读工具和一个写工具 | 多个真实读工具 + `save-itinerary` 写工具 | 已覆盖并验证 |
| 工具规格 | 名称、参数 Schema、副作用、超时、截断上限 | 已覆盖 |
| 安全至少两项 | 权限、审批、幂等、审计四项 | 已覆盖并验证 |
| 模型与工具成本指标 | token、耗时、调用次数、成本、缓存命中；按节点作用域写入 `runtime.metrics` | 已覆盖并验证 |
| 10+ 评估集与对照实验 | 12 题、三类任务、单 Agent vs 三 Agent | 已覆盖 |
| 3 个失败案例与错误层 | 六层错误分类和典型案例 | 已覆盖 |
| 四幕现场演示 | 正常、失败、跨进程恢复、人工驳回 | 已覆盖 |
| 完整交付物 | 源码、README、设计、报告、视频、PPT、分工、评估 | 已覆盖 |

结论：当前实现已覆盖任务书最低要求，跨进程恢复、后台任务与 SSE、写工具审批/幂等/审计、预算估算口径、内部诊断过滤与评估数字均已落地并通过自动化测试验证。
