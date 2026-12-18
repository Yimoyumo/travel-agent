# AGENTS.md

本项目是「可复核的旅行规划 Agent」：基于 LangGraph 的 3 Agent（Planner / Research / Validator）+ 确定性服务。详细设计见 `DESIGN.md`，交付文档见 `docs/`。

## 开发环境

- 使用 `uv` 管理依赖与虚拟环境，Python 要求 `>=3.11`（当前 `.venv` 为 3.12）。
- 依赖源已在 `pyproject.toml` 配置为清华 PyPI 镜像，不要修改该配置。
- 首次准备或依赖变更后：

```bash
uv sync --all-extras
cp .env.example .env
```

- `.env` 含密钥且已被 `.gitignore` 忽略，不要提交。本地默认使用 Fake Tools 即可跑通测试，真实端到端需要填写 `LLM_API_KEY`、`AMAP_API_KEY`、`FLYAI_API_KEY`、`TAVILY_API_KEY`。
- 前端位于 `frontend/`，使用 Node.js + `pnpm`（依赖源已配置为 npmmirror，见 `frontend/.npmrc`）。首次准备：`cd frontend && pnpm install`。前端技术栈为 Vue 3 + TypeScript + Vite + Naive UI + Pinia + Vue Router + `@lucide/vue`。

## 常用命令

```bash
uv run pytest              # 全量测试（无需真实密钥）
uv run ruff check .        # Lint（line-length=100，规则 E/F/I/B/UP）
uv run mypy src evaluation tests  # 严格类型检查
uv run --with pylint pylint -E src/travel_agent evaluation  # Pylint 错误级检查
uv run --with pylint pylint --disable=all --enable=C0114,C0115,C0116 src/travel_agent evaluation  # 缺失文档字符串检查
uv run uvicorn travel_agent.api.app:app --reload  # 启动 FastAPI
```

也可以用 `Makefile`：`make install`、`make test`、`make lint`、`make type`、`make pylint`、`make check`。
提交前至少运行 Ruff、mypy、Pylint 与 pytest，保持全部通过；代码写完后必须用 Pylint 做静态检查。

前端命令（在 `frontend/` 目录执行）：

```bash
pnpm dev         # Vite 开发服务器（5173，代理 /trips、/tools、/health 到 8000）
pnpm build       # vue-tsc 类型检查 + Vite 生产构建到 frontend/dist
pnpm lint        # ESLint（eslint-plugin-vue + @vue/eslint-config-typescript）
pnpm typecheck   # vue-tsc --noEmit
pnpm test        # Vitest
```

构建后重启 `uv run uvicorn travel_agent.api.app:app --reload`，FastAPI 会托管 `frontend/dist` 并在页面路由上回退到 SPA；开发时不要修改 Vite 的 HTML 导航 bypass 规则，否则浏览器刷新前端路由会命中同名 API 返回 JSON。

## 目录结构

```text
src/travel_agent/
  config.py        # pydantic-settings 配置，环境变量来自 .env
  prompts.py       # 提示词、澄清问题文案与版本
  core/            # 跨层纯工具：hashing / geo / links / mapping / text / time（仅依赖标准库）
  api/             # FastAPI 薄路由与请求模型；service.py 为兼容入口，内部拆为 bootstrap/trips/views/errors
  graph/           # builder.py 负责编译/注册；streaming.py 流式节点事件；nodes/* 拆 clarify/research/plan/enrich/validate/repair/approval/save
  agents/
    react/         # 有界 ReAct 底座：models / loop / policies（只读工具白名单、步数/工具数/超时上限）
    planner/       # Planner 包：agent / extraction / research_plan / itinerary / weather_backups / reminders / repair_agent / repair_models / repair_ops 等
    research/      # Research 包：pipeline / planning / enrichment / gap_loop / normalization / helpers / routes 等
    validator.py   # Validator Agent
  domain/          # 领域枚举、Pydantic 模型、协议与共享状态
  services/
    validation/    # 确定性校验规则：budget / weather / evidence / links / service 等
    scheduling/    # 排程：opening_hours / checks / repair / models
    run_store.py / run_coordinator.py / run_events.py  # 持久化后台任务表、事件总线、SSE 与断点恢复
    budget.py, evidence.py, weather.py, transport.py, persistence 等
  tools/
    mcp/           # MCP 拆分：specs / params / compatibility / discovery / adapter / errors
    normalizing/   # MCP 结果归一化：payload / provider_fields / result / models
    registry.py, gateway.py, write_itinerary.py 等
  rendering/
    templates/     # Jinja2 模板 itinerary.html.j2
    static/        # itinerary.css / itinerary.js（渲染时内联为单文件）
    markdown/      # Markdown 分块：itinerary / amap / budget / sections
    html/          # HTML context / days / panels / links / renderer
    renderers.py   # 兼容 facade；package.py 负责格式/manifest/交付包
  evaluation/
    scenarios/     # 评估场景包：common / normal / back_edge / negative / toolkit
    runner.py, execution.py, report.py, dataset.py 等
evaluation/        # 固定 12 题评估集与说明（README.md / tasks.json / models.py）
tests/             # pytest 测试（按渲染/研究/评估等主题拆分），conftest.py 自动隔离本地 .env
docs/              # 技术报告、评估结果、演示脚本等
frontend/
  src/
    api/           # client.ts（fetch 封装与错误处理）/ types.ts（对齐 api/schemas.py 与领域模型）
    stores/        # Pinia：trips（列表/当前行程/交付包）、app（工具状态）
    router/        # Vue Router 路由：/ /trips /trips/:tripId/{agents,approval,package} /tools
    views/         # Home / Trips / TripDetail / TripAgents / TripApproval / TripPackage / Tools
    components/    # AppShell / TripCard / TripBanner / TripSubnav / DayItinerary
    utils/         # labels.ts（中文状态文案、金额/日期格式化）/ motion.ts（入场、高光、涟漪）
    styles/        # main.css（设计变量、统一深青主题、旅行背景、卡片与响应式）
    App.vue        # Naive UI ConfigProvider themeOverrides 与 Provider
  tests/           # Vitest 单元测试
  preview/         # 早期静态 HTML 视觉原型与截图，仅作设计参考，不参与构建
  public/          # bg-travel.svg 等静态资源
```

- 阶段 1~3 重构后，旧模块路径（如 `agents/planner_common.py`、`agents/planner_itinerary.py`、`tools/mcp_schemas.py`、`tools/mcp_adapter.py`、`tools/normalizers.py`、`services/validator.py`、`services/scheduler.py`、`rendering/renderers.py`、`graph/builder.py`、`api/service.py`）保留为兼容 facade/re-export，新代码优先放到对应子包。

## 架构与修改约定

- 流程主线：需求澄清 → 并行查数 → 生成行程 → 独立校验 → 用户审批 → 保存交付包。
- Planner 统一编排，Research 统一并复查数，Validator 只做语义审查与问题定位；最终硬约束（预算、排程、时间冲突、来源/状态、链接）必须由 `services/` 中的确定性代码把关，不能只依赖 LLM。
- ReAct 仅用于 Research/Enrich 证据缺口补查与校验失败后的定向修复，必须有 `REACT_MAX_STEPS` / `REACT_MAX_TOOL_CALLS` / `REACT_TIMEOUT_SECONDS` 等硬上限，只允许只读工具通过 `ToolGateway` 调用，失败或未配置模型时回退确定性流程；ReAct 工具描述与参数 Schema 直接使用 discovery 得到的 MCP 原生工具（`tools/mcp/native.py`），不重复维护本地参数定义；疑似写操作 MCP 工具在 discovery 阶段即被过滤，`save-itinerary` 等写工具永不暴露给模型。Repair 提案只能由 `repair_ops.py` 确定性校验并应用，预算重新计算，不得直接改预算数字或伪造证据。`ParentState` 仍保持 8 个顶层字段。
- 用户澄清和审批通过 LangGraph `interrupt` 实现；跨进程恢复依赖 SQLite Checkpointer，幂等与审批存储同样持久化。
- 所有事实必须携带证据（来源、抓取时间、状态、查询参数、链接）；查不到时标记「待确认」或「估算」，不得虚构实时信息。
- 业务查询只读；任何保存都必须经过用户审批、权限校验、幂等去重与结构化审计。禁止自动订票、下单或支付。
- MCP 数据源固定为 12306、高德、飞猪（FlyAI，Node/npx）、Trip.com（`china-travel-mcp==1.0.2`，uvx）、Tavily；优先通过现有 MCP 适配，不要手写供应商 HTTP 接口。Trip.com 版本已在依赖锁定，勿随意升级。
- 依赖通过 `uv add` / `uv sync` 管理并同步更新 `uv.lock`；不要手工编辑锁文件。当前渲染层使用固定版本 `jinja2` 加载包内模板并自动转义 HTML；模板/静态资源位于 `rendering/templates`、`rendering/static`，修改后需确认 `uv build --wheel` 仍包含这些 package data。
- `tests/conftest.py` 会自动清空环境变量与 `.env` 配置，测试应保持确定性且不依赖真实网络或密钥；需要真实服务的测试用显式标记或跳过。
- 代码风格遵循现有分层：纯工具放 `core/`，领域模型放 `domain/`，确定性逻辑放 `services/`，外部工具适配放 `tools/`，编排与节点放 `graph/`/`agents/`，渲染放 `rendering/`；避免把业务逻辑堆进 API 路由或 Agent 提示词，也避免在业务代码中重复实现 `core/` 已有辅助函数。
- 修改大型模块时优先拆到对应子包并保留原模块的薄 facade/re-export，维持既有 public import 路径兼容（参考各包 `__init__.py` 与 `tests/test_*_structure.py`）。

## 代码规范

### 通用约定

- 目标 Python 3.11+，所有模块文件顶部写 `from __future__ import annotations`。
- 类型标注完整，满足 `mypy --strict`：公共函数/方法写参数和返回类型，避免无类型 `dict`/`list`（用 `dict[str, Any]` 等）；可选值用 `X | None`，不要用 `Optional[X]`。
- 导入顺序遵循 Ruff `I` 规则：标准库 → 第三方 → 本项目 `travel_agent.*`；第三方和项目内部使用绝对导入。集合类型优先从 `collections.abc` 导入（`Sequence`、`Awaitable`、`Callable` 等）。
- 行宽上限 100 字符；格式与可自动修复项以 `uv run ruff check . --fix` 为准，不要手工调整 import 顺序。
- 代码标识符、模块/函数 docstring 使用英文；面向用户的中文文案、领域名称和交付文档可以使用中文。模块和公共类/函数应有简短 docstring。
- 使用现代语法：`match`、`StrEnum`、内置泛型（`list[str]`、`dict[str, Any]`）、`datetime.UTC`；不要新增 `typing.Optional`/`Dict`/`List` 等旧写法。
- 金额计算统一使用 `Decimal` 并按 `ROUND_HALF_UP` 保留两位小数，不要把浮点累计结果直接作为权威金额；需要返回金额时再转 `float`。
- 不要用裸 `except`/宽泛吞异常；外部工具失败应转换为结构化 `ToolError`/`ToolFailure` 并标记 `ErrorLayer`，保持可重试性判断。
- LLM 提示词、澄清问题文案与提示词版本统一放在 `src/travel_agent/prompts.py`，Agent 通过模板渲染获取，不要在业务代码里散落提示词字符串；修改提示词时同步更新模板版本/测试。

### 数据模型与领域层

- 领域模型继承 `DomainModel`（`extra="forbid"`、`validate_assignment=True`、去除字符串首尾空白），不要直接裸继承 `BaseModel` 来定义业务模型。
- 在字段上用 `Field` 声明约束（`min_length`、`ge`、`pattern` 等）；跨字段约束用 `@model_validator(mode="after")`。
- 枚举统一放在 `domain/enums.py`，使用 `StrEnum`，新增状态/类型时同步检查序列化与渲染。
- ID 使用 `new_id(prefix)`，时间使用 `utc_now()`，保持带时区 UTC 时间；不要在业务代码里散落 `datetime.now()`。
- `ParentState` 顶层共享字段固定为 `STATE_FIELDS` 定义的 8 个，不要随意增加顶层字段；扩展状态走既有 reducer/合并函数，避免破坏检查点与跨进程恢复。

### 服务与工具

- 确定性计算和校验放在 `services/`，写成纯函数或显式依赖的类，便于单测；不要依赖 LLM 输出作为最终硬约束结果。
- 函数有多个可选配置时使用 keyword-only 参数（`*, travelers: int = 1, limit: float | None = None`），避免位置参数歧义。
- 工具名称使用动词-名词短横线格式（如 `search-pois`、`save-itinerary`），新增工具必须提供合法 JSON Schema、副作用级别、超时、重试/限流/缓存策略，并在 `tools/registry.py` 注册。
- 写工具必须声明为 `SideEffectLevel.WRITE`，并依赖审批、权限 scope、幂等与审计链路；不要把审批或权限校验写在路由里绕过网关。
- MCP 适配保持分层：连接配置在 `tools/mcp_connections.py`，Schema/参数/兼容/发现/执行分别在 `tools/mcp/{specs,params,compatibility,discovery,adapter,errors}.py`，结果规范化在 `tools/normalizing/`；旧 `mcp_schemas.py`/`mcp_adapter.py`/`normalizers.py` 仅作为兼容 facade，不要把供应商字段细节泄漏到 Agent 或领域模型中。
- 所有外部查询结果转换为统一领域模型/证据结构，并保留来源、抓取时间、状态、查询参数和链接；缺失信息显式标记，不要编造默认事实。

### API 与图编排

- API 路由只负责请求/响应转换与调用服务层（`api/service.py` 为兼容入口，内部为 `bootstrap.py`/`trips.py`/`views.py`/`errors.py`），业务编排放 `graph/`/`agents/`，确定性逻辑放 `services/`。
- 后台任务与 SSE：`POST /trips|resume|replan?background=true` 创建持久化任务并由 `RunCoordinator` 后台线程执行，`GET /trips/{id}/events` 推送 `run_started/node_started/node_finished/tool_call/approval_required/clarification_required/run_completed/run_failed` 等事件；任务表 `trip_runs` 与事件表 `trip_run_events` 存于 `RUN_DB_PATH`（默认 `./data/runs.sqlite`），启动时自动恢复 `queued/interrupted` 且 `recoverable=1` 的任务并更新租约/attempt。保持默认同步接口兼容，同步接口测试不要改成依赖后台线程时序。修改后台任务、审批重放或恢复逻辑时同步更新 `tests/test_background_runs.py` 与前端 store 的 SSE 处理。
- 图节点应可重入、幂等，并通过条件边表达修复/审批分支；用户交互只通过 `interrupt`，不要在节点内阻塞等待输入。
- 修改图状态、检查点或中断行为时，同步考虑恢复、重放与幂等（参考 `tests/test_graph_recovery.py`、`tests/test_idempotency.py`、`tests/test_graph_interrupts.py`）。

### 前端约定

- 使用 `<script setup lang="ts">` 与严格类型，不新增 `any`；组件显式从 `naive-ui` 导入所需组件（`unplugin-vue-components` 仅作补充），全局主题在 `App.vue` 的 `themeOverrides` 中统一配置。
- API 请求统一走 `src/api/client.ts`，错误解析后端 `{detail, error}`；类型定义放 `src/api/types.ts`，后端 `api/schemas.py` 或领域模型变更时同步更新。
- 页面数据状态放 Pinia store；不要在组件里直接散落 `fetch`（交付包 Markdown 文件预览读取除外）。
- 视觉保持统一的深海青 + 暖琥珀强调色与旅行主题背景，新增卡片/标签复用 `styles/main.css` 中的 `panel-card`、`pill-*`、`tile-*` 与设计变量，不引入多彩拼盘；动效需遵循 `prefers-reduced-motion`。
- 修改 API 路由或新增前端页面路由时，同步检查 `vite.config.ts` 的 SPA bypass 与 `api/app.py` 的 HTML 导航回退逻辑。
- 前端改动提交前运行 `pnpm lint`、`pnpm typecheck`、`pnpm test`、`pnpm build`。

### 测试与质量

- 测试文件命名为 `tests/test_<module>.py`（渲染/研究/MCP 等较大主题可按子主题拆分，共享构造器放在 `tests/*_helpers.py`），使用 pytest 函数风格与 `pytest-asyncio`（`asyncio_mode = "auto"`）；依赖通过 fixture/构造参数注入，不访问真实网络或读取真实 `.env`。
- 新增行为应有对应测试，覆盖正常路径、边界条件、结构化错误/错误层以及必要的恢复或幂等场景；避免只测 happy path。
- 不修改既有测试预期来迁就实现错误，除非需求明确变更；评估集题目和判定口径固定，不要改动 `evaluation/tasks.json`。
- 提交前运行 `uv run ruff check .`、`uv run mypy src evaluation tests`、`uv run --with pylint pylint -E src/travel_agent evaluation`、`uv run --with pylint pylint --disable=all --enable=C0114,C0115,C0116 src/travel_agent evaluation`、`uv run pytest`；必须全部通过。代码写完后要用 Pylint 做静态检查，发现错误级问题（error）必须修复，并消除 C0114/C0115/C0116 缺失文档字符串信息。
- 前端新增/修改功能需补充对应 `frontend/tests/` 用例，并确保 `pnpm lint`、`pnpm typecheck`、`pnpm test`、`pnpm build` 全部通过；后端新增 API 同步在 `tests/test_api.py` 覆盖正常路径与错误路径。

## 评估

- 固定评估集位于 `evaluation/tasks.json`，口径与字段说明见 `evaluation/README.md`，不得随实验轮次修改题目。
- 评估集校验：`uv run pytest tests/test_evaluation_set.py`。
- 修改评估运行器或指标时，同步更新对应测试（`tests/test_evaluation_runner.py`、`tests/test_evaluation_set.py`）及必要的文档。
