# Travel Agent

基于 LangGraph 的可复核旅行规划 Agent。设计文档见 [`DESIGN.md`](./DESIGN.md)。

## 任务流程

```mermaid
flowchart TD
    START(["START"]) --> CLARIFY["clarify<br/>需求提取/澄清"]
    CLARIFY -->|"信息缺失"| ASK["ask_clarification<br/>interrupt 等用户回答"]
    ASK -.-> CLARIFY
    CLARIFY -->|"信息完整"| RESEARCH["research<br/>并行查数 + 可选 ReAct 补缺口"]
    RESEARCH --> PLAN["plan<br/>行程/预算/排程；修复模式可走 RepairAgent"]
    PLAN --> ENRICH["enrich<br/>坐标/详情/交通/链接/费用估算 + 可选 ReAct"]
    ENRICH --> VALIDATE["validate<br/>语义审查 + 确定性校验"]
    VALIDATE -->|"PASS"| APPROVAL["request_approval / approval<br/>interrupt 等用户审批"]
    VALIDATE -->|"NEEDS_REPAIR 未超上限"| REPAIR["repair<br/>定向修复任务"]
    VALIDATE -->|"NEEDS_REPAIR 达上限"| APPROVAL
    VALIDATE -->|"BLOCKED"| END(["END"])
    REPAIR -->|"需补查"| RESEARCH
    REPAIR -->|"仅重排"| PLAN
    APPROVAL -->|"approve"| SAVE["save<br/>save-itinerary 原子写交付包"]
    APPROVAL -->|"reject 未超审批轮次"| REPAIR
    APPROVAL -->|"reject 达上限 / cancel"| END
    SAVE --> END
```

节点级 LLM / ReAct / 工具使用明细见 [DESIGN.md 3.4 节](./DESIGN.md#34-节点-llm--react-与工具使用清单) 与 [技术报告](./docs/tech-report.md)。

## 交付文档

- [技术报告](./docs/tech-report.md)
- [真实 Key 端到端测试报告](./docs/real-key-test.md)
- [10 分钟答辩与四幕演示脚本](./docs/demo-script.md)
- 评估结果：[三 Agent 改进版](./docs/eval-results.md) / [单 Agent 基线](./docs/eval-results-single.md)
- [团队分工表](./docs/division.md)

## 当前状态

项目已实现完整主链路：

- Python + uv 环境，依赖精确锁定；
- 3 Agent 多 Agent 图编排（clarify → research → plan → enrich → validate → approval → save）；
- 12306、高德、飞猪、Trip.com、Tavily MCP 接入；MCP 模块支持本地固定依赖启动（`make install-mcp` 安装 FlyAI）、可执行文件与脚本路径解析、按 server 并发发现与独立超时、失败冷却重试、后台预热与 `/tools/status?refresh=true` 强制刷新；每个 server 由独立事件循环线程持有常驻 `ClientSession` 复用连接（跨线程/跨 loop 调度、失败冷却重连、关闭时清理子进程），并记录发现/调用耗时与失败次数，接入按 server 熔断与 `/tools/status` 服务诊断；已移除无 MCP 依据的独立门票查询工具 `search-tickets` 及无业务调用路径的逆地理编码/距离测量/重复 native 注册；
- 高德 MCP 增强：POI 详情/坐标回填、路线与每日交通衔接、打车/导航/专属地图唤端、返程缓冲提醒、天气范围校验与雨天备选；
- 确定性预算、排程、证据与校验服务：`total` / `per_person` 只统计已确认费用，未确认但有参考价的分项（含 Tavily 网页估算与飞猪最低价房型起价）计入 `estimated_total` / `estimated_per_person`，并汇总为 `reference_total` / `reference_per_person` 供页面与交付包标注「参考费用（含估算）」「人均参考（含估算）」；未知费用显示「待确认」、已知免费标注「免费」，估算不视为确认价；Research/Enrich/Repair 均开放只读搜索工具，可用 Tavily 为费用待确认项补查公开参考价并保留来源；内部工具/模型报错不展示给用户，仅保留在内部 warnings 与日志中；
- 受控 ReAct 闭环：Research/Enrich 根据失败与证据缺口补查只读工具，校验失败/用户驳回时 Repair Agent 补查事实并输出结构化修复提案，由确定性代码应用与复核（支持步数、工具次数、超时上限与无模型回退）；ReAct 工具描述与参数 Schema 直接使用 MCP 原生 Schema，写操作工具在 discovery 阶段被过滤且不会暴露给模型；
- 提示词集中管理（`prompts.py`，当前 `travel-agent-prompts-v6`）：约束抽取、搜索缺口、事实补查、修复提案与语义审查均有明确决策规则与严重级别校准；Research 默认具备 Tavily 网页搜索能力，可为缺少介绍的景点补查攻略/介绍并保留来源；酒店查询在景点候选之后执行，工具支持时自动带附近景点与距离排序，优先找景点附近且合适的酒店；
- 澄清、校验修复、用户审批、驳回重做；
- SQLite 跨进程检查点、持久幂等、审批与后台任务存储；存储层统一使用 SQLAlchemy 2.1 Core（`services/database.py`，WAL、`busy_timeout`、事务提交），LangGraph 自身检查点继续使用 `SqliteSaver`；
- `save-itinerary` 原子写入与旅行交付包渲染：默认生成 `itinerary.md`、`itinerary.html`、`itinerary.ics`、`trip.json`、`evidence.json`、`budget.md`、`booking-checklist.md`、`manifest.json`；
- 交互式单文件 HTML 行程指南（Jinja2 模板 + 内联 CSS/JS，离线可用、响应式、打印友好）与 ICS 日历导出；
- FastAPI 会话、恢复、重规划、行程删除、历史行程列表与交付包查询/文件读取接口；开发环境配置 CORS，存在 `frontend/dist` 时自动托管前端生产构建并支持页面路由回退；纯 ASGI 请求上下文中间件生成/透传 `X-Request-ID`、返回 `X-Process-Time-Ms` 并记录访问日志，不缓冲 SSE 流；行程级锁允许不同行程并发执行，只读接口不被规划/补查任务阻塞；
- 持久化后台任务：`trip_runs` / `trip_run_events` SQLite 任务与事件表、进程内后台执行器、SSE 实时事件流（节点开始/结束、工具调用、审批/澄清中断、完成/失败）与断点恢复（启动时恢复 `queued`/`interrupted` 且 `recoverable=1` 的任务，最多 3 次 attempt；`failed` 与等待用户输入的 `waiting_approval`/`waiting_clarification` 不自动重跑；写工具依赖持久化幂等与审批记录避免重复写入）；
- 节点级调用指标采集：工具与 LLM 调用按节点作用域统计并写入 `runtime.metrics`（checkpoint 持久化），Agent 状态页显示真实工具调用次数、缓存命中与耗时；
- Vue 3 + TypeScript + Vite + Naive UI 前端（`frontend/`）：新建行程、历史任务筛选搜索与删除（含交付包清理）、每日行程与预算（参考费用/估算/人均参考）、澄清问答、Agent 执行状态、校验与审批（批准/驳回/取消/重新规划）、交付包在线预览与文件下载、工具状态；全局监听后台任务失败并弹出可关闭错误通知，当前行程跟踪避免列表静默刷新串台；
- 前端采用 Pinia 状态管理、Vue Router、Lucide 图标与统一深青主题，包含旅行主题背景、卡片层次、入场动画、鼠标高亮、涟漪与进度动效；
- 代码结构分层：`core/` 公共工具、`agents/{react,planner,research}/` 子包、`tools/mcp/` 与 `tools/normalizing/`、`services/validation/` 与 `services/scheduling/`、`graph/nodes/`、`rendering/{templates,static,markdown,html}`、`evaluation/scenarios/`，旧模块路径保留兼容 facade；
- 后端 pytest / Ruff / mypy / Pylint 与前端 ESLint / vue-tsc / Vitest 检查入口。

## MCP 数据源

项目优先使用现成 MCP，不手写供应商 HTTP 接口：

- 12306：托管 Streamable HTTP MCP
- 高德：官方 Streamable HTTP MCP
- Tavily：官方远程 MCP
- 飞猪：FlyAI MCP Server（stdio，`make install-mcp` 安装固定版本到 `tools/mcp_servers/flyai/`，由本地 `node` 脚本直接启动；正式 Key 使用 `FLYAI_API_KEY`）
- Trip.com：`china-travel-mcp==1.0.2`（stdio，需要 uvx，可在 PATH、`~/.local/bin` 或 `~/.cargo/bin`；固定版本避免上游启动回归；首次冷启动可能较慢，预热/重试会自动恢复）

具体端点和环境变量见 `.env.example`。首次安装依赖后执行一次 `make install-mcp`（需要 Node.js/npm，且可走本地代理）。发现超时、重试冷却和后台预热可通过 `MCP_DISCOVERY_TIMEOUT_SECONDS`、`MCP_DISCOVERY_RETRY_SECONDS`、`MCP_WARMUP_ENABLED` 调整。

## 快速开始

```bash
uv sync --all-extras
cp .env.example .env
make install-mcp
uv run uvicorn travel_agent.api.app:app --reload
```

健康检查：

```bash
curl http://127.0.0.1:8000/health
```

## 前端

前端位于 `frontend/`，技术栈为 **Vue 3 + TypeScript + Vite + Naive UI + Pinia + Vue Router + @lucide/vue**，包管理使用 `pnpm`（依赖源已配置为 `https://registry.npmmirror.com`）。

### 开发模式

```bash
# 终端 1：启动后端（默认 8000）
uv run uvicorn travel_agent.api.app:app --reload

# 终端 2：启动前端开发服务器（默认 5173，代理 /trips、/tools、/health 到后端）
cd frontend
pnpm install
pnpm dev
```

打开 `http://127.0.0.1:5173`。Vite 已配置代理：浏览器直接刷新前端页面路由时返回 SPA，API 请求转发到 FastAPI。

### 生产构建 / 由 FastAPI 托管

```bash
cd frontend
pnpm build
```

构建产物输出到 `frontend/dist`。重新启动后端后，FastAPI 会自动托管 `frontend/dist`，直接访问 `http://127.0.0.1:8000` 即可；前端页面路由（`/trips`、`/trips/{id}`、`/trips/{id}/approval`、`/trips/{id}/package` 等）会按浏览器 `Accept` 回退到 SPA，API 路径仍返回 JSON。

### 前端页面与结构

| 路由 | 页面 |
|---|---|
| `/` | 首页：新建旅行任务表单 + 最近行程 |
| `/trips` | 我的行程：状态筛选与搜索 |
| `/trips/:tripId` | 行程详情：每日行程、预算概要、澄清问卷、规划进度 |
| `/trips/:tripId/agents` | Agent 执行状态：Planner / Research / Validator、节点轨迹、最近动态 |
| `/trips/:tripId/approval` | 校验与审批：校验报告、批准/驳回/取消/重新规划 |
| `/trips/:tripId/package` | 行程交付包：`itinerary.html` 预览与 8 个文件下载 |
| `/tools` | 工具状态：已注册工具、能力可用性与 MCP 服务诊断（发现/调用耗时、错误、熔断状态，可强制刷新） |

```text
frontend/
├── index.html / package.json / pnpm-lock.yaml
├── vite.config.ts / vitest.config.ts / eslint.config.js / tsconfig.json
├── public/bg-travel.svg            # 旅行主题矢量背景
├── src/
│   ├── api/                        # client.ts / types.ts（对齐后端 schemas 与领域模型）
│   ├── stores/                     # Pinia：trips / app
│   ├── router/                     # Vue Router 路由
│   ├── views/                      # Home / Trips / TripDetail / TripAgents / TripApproval / TripPackage / Tools
│   ├── components/                 # AppShell / TripCard / TripBanner / TripSubnav / DayItinerary
│   ├── utils/                      # labels.ts（中文文案与格式化）/ motion.ts（动效）
│   ├── styles/main.css             # 设计变量、卡片、响应式与动效
│   └── App.vue / main.ts           # Naive UI ConfigProvider 主题覆盖
├── tests/                          # Vitest 单元测试
└── preview/                        # 早期静态 HTML 视觉原型与截图（仅作设计参考，不参与构建）
```

### 前端检查命令

```bash
cd frontend
pnpm lint        # ESLint（eslint-plugin-vue + @vue/eslint-config-typescript）
pnpm typecheck   # vue-tsc --noEmit 严格类型检查
pnpm test        # Vitest
pnpm build       # 类型检查 + Vite 生产构建
```

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/trips` | 历史行程列表（含状态、日期、预算与交付包可用性） |
| `POST` | `/trips` | 创建行程并运行到澄清/审批中断或完成；`?background=true` 立即返回并转入后台任务 |
| `GET` | `/trips/{trip_id}` | 查询行程状态与待处理中断 |
| `DELETE` | `/trips/{trip_id}` | 删除行程及其检查点、审批记录、后台任务和交付包；执行中的任务返回 409 |
| `POST` | `/trips/{trip_id}/resume` | 回答澄清或提交审批决定；支持 `?background=true` |
| `POST` | `/trips/{trip_id}/replan` | 提交反馈并重新规划；支持 `?background=true` |
| `GET` | `/trips/{trip_id}/runs` | 查询行程的持久化后台任务列表 |
| `GET` | `/trips/{trip_id}/runs/latest` | 查询最新后台任务状态（queued/running/waiting_*/succeeded/failed/interrupted） |
| `GET` | `/trips/{trip_id}/events` | SSE 事件流；支持 `Last-Event-ID` / `after_seq` 断线续传，`?follow=false` 仅回放已持久化事件 |
| `GET` | `/trips/{trip_id}/package` | 查询已批准的交付包 |
| `GET` | `/trips/{trip_id}/package/files/{filename}` | 读取或预览交付包文件；`?download=1` 以附件下载 |
| `GET` | `/tools/status` | 查看 MCP 工具可用性与 `servers` 服务诊断；`?refresh=true` 强制重新发现 |

> 后台任务状态持久化在 `RUN_DB_PATH`（默认 `./data/runs.sqlite`），任务先以 `queued` 状态入库再调度执行；同一行程的任务由行程级锁串行化，不同行程可并发。任务因进程崩溃/强制退出中断时，下次启动会把遗留的 `running` 任务标记为 `interrupted`，并恢复 `queued`/`interrupted` 且 `recoverable=1` 的任务，从 LangGraph SQLite Checkpoint 继续执行（`failed` 或超过 `max_attempts=3` 不再自动恢复）；等待澄清/审批的任务保持等待，不会自动重跑。前端页面在刷新或 SSE 断线后会通过 `Last-Event-ID` 与 `/runs/latest` 恢复状态并继续接收实时事件。

> 浏览器直接访问页面路由时若命中同名 API 路径（如 `/trips`、`/trips/{id}`、`/trips/{id}/package`），后端会根据 `Accept: text/html` 返回前端入口；`fetch`/`curl` 等非 HTML 请求仍返回 JSON。

创建行程示例：

```bash
curl -X POST http://127.0.0.1:8000/trips \
  -H 'Content-Type: application/json' \
  -d '{"raw_input":"2026年12月26日从上海去北京玩3天，2人，预算6000元，喜欢历史文化"}'
```

## 交付包

批准 `save-itinerary` 后，输出目录默认包含 8 个文件：

```text
output/<trip_id>/
├── itinerary.html       # 精简单文件行程指南（主视图，离线可用）
├── itinerary.md         # 精简文字版行程卡
├── itinerary.ics        # RFC 5545 日历，可导入手机/日历应用
├── trip.json            # 完整行程结构化数据
├── evidence.json        # 完整证据与溯源数据
├── budget.md            # 预算汇总与待确认费用
├── booking-checklist.md # 预订与确认清单
└── manifest.json        # 文件哈希、大小与版本清单
```

交付包以“旅行者打开就能用”为目标：`itinerary.html` / `itinerary.md` 展示每日时间线、醒目的逐日天气卡片与天气横幅、景点简介/开放时间/评分、酒店 起价参考与列车余票/历时参考、住宿日期、交通衔接、雨天备选（与主行程互斥，缺失时显式提醒）、可用的高德 HTTPS 地图/路线链接、去重后的“出发前确认”，并从 Tavily 攻略中提取带原文链接的旅行攻略摘要；景点缺少高德文案介绍时可用匹配到的 Tavily 攻略摘录补充。研究阶段先查景点候选，再按附近景点与距离筛选酒店；规划阶段按兴趣偏好与景点核心区选择酒店/景点，校验阶段将证据摘要提供给语义审查并过滤与已有天气证据矛盾的误报。预算明细、预订清单分别放在 `budget.md`、`booking-checklist.md`（未确认费用附参考信息列；有估算时额外展示估算小计、参考费用合计与参考人均，未确认项不视为确认价），完整证据与内部字段只保留在 `evidence.json` 和 `trip.json`。风险与待确认项会合并去重，过滤已在预算或雨天备选中展示的模板化文案，并过滤 MCP/ReAct 参数忽略、工具调用异常、模型解析失败等内部技术诊断信息。高德 `amapuri://` 深链在用户文档中自动转换为可在浏览器直接打开的 `https://uri.amap.com/...` 地图/路线链接，不支持网页化的专属地图链接不渲染。

## 目录结构

详细结构见 [`AGENTS.md`](./AGENTS.md) 与 [`DESIGN.md`](./DESIGN.md#12-项目结构)，核心分层：

```text
src/travel_agent/
├── core/          # 跨层纯工具（hashing/geo/links/mapping/text/time）
├── domain/        # 领域模型、枚举、协议与图状态
├── agents/        # planner/ research/ validator/ 模型与结构化输出
├── graph/         # 图编译与 nodes/ 节点实现
├── services/      # validation/ scheduling/ budget/ evidence/ weather/ transport/ 持久化
├── tools/         # mcp/ normalizing/ registry/ gateway/ write_itinerary
├── rendering/     # templates/ static/ markdown/ html/ package/ calendar
├── evaluation/    # dataset/ runner/ execution/ report/ scenarios/
└── api/           # app/ schemas/ service（bootstrap/ trips/ views/ errors）
frontend/          # Vue 3 + TypeScript + Vite + Naive UI 前端
```

## 检查命令

```bash
uv run ruff check .
uv run mypy src evaluation tests
uv run --with pylint pylint -E src/travel_agent evaluation
uv run --with pylint pylint --disable=all --enable=C0114,C0115,C0116 src/travel_agent evaluation
uv run pytest
```

也可直接运行 `make check`（Ruff + mypy + Pylint + pytest）。

前端检查（在 `frontend/` 目录执行）：

```bash
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```
