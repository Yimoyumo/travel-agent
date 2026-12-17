# Travel Agent

基于 LangGraph 的可复核旅行规划 Agent。设计文档见 [`DESIGN.md`](./DESIGN.md)。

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
- 12306、高德、飞猪、Trip.com、Tavily MCP 接入；
- 高德 MCP 增强：POI 详情/坐标回填、路线与每日交通衔接、打车/导航/专属地图唤端、返程缓冲提醒、天气范围校验与雨天备选；
- 确定性预算、排程、证据与校验服务；未知费用显示「待确认」、已知免费标注「免费」并保留；
- 澄清、校验修复、用户审批、驳回重做；
- SQLite 跨进程检查点、持久幂等与审批存储；
- `save-itinerary` 原子写入与旅行交付包渲染：默认生成 `itinerary.md`、`itinerary.html`、`itinerary.ics`、`trip.json`、`evidence.json`、`budget.md`、`booking-checklist.md`、`manifest.json`；
- 交互式单文件 HTML 行程指南（Jinja2 模板 + 内联 CSS/JS，离线可用、响应式、打印友好）与 ICS 日历导出；
- FastAPI 会话、恢复、重规划和交付包查询接口；
- 代码结构分层：`core/` 公共工具、`agents/` 子包、`tools/mcp/` 与 `tools/normalizing/`、`services/validation/` 与 `services/scheduling/`、`graph/nodes/`、`rendering/{templates,static,markdown,html}`、`evaluation/scenarios/`，旧模块路径保留兼容 facade；
- pytest / Ruff / mypy / Pylint 检查入口。

## MCP 数据源

项目优先使用现成 MCP，不手写供应商 HTTP 接口：

- 12306：托管 Streamable HTTP MCP
- 高德：官方 Streamable HTTP MCP
- Tavily：官方远程 MCP
- 飞猪：FlyAI MCP Server（stdio，需要 Node.js/npx；正式 Key 使用 `FLYAI_API_KEY`）
- Trip.com：`china-travel-mcp==1.0.2`（stdio，需要 uvx；固定版本避免上游启动回归）

具体端点和环境变量见 `.env.example`。

## 快速开始

```bash
uv sync --all-extras
cp .env.example .env
uv run uvicorn travel_agent.api.app:app --reload
```

健康检查：

```bash
curl http://127.0.0.1:8000/health
```

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/trips` | 创建行程并运行到澄清/审批中断或完成 |
| `GET` | `/trips/{trip_id}` | 查询行程状态与待处理中断 |
| `POST` | `/trips/{trip_id}/resume` | 回答澄清或提交审批决定 |
| `POST` | `/trips/{trip_id}/replan` | 提交反馈并重新规划 |
| `GET` | `/trips/{trip_id}/package` | 查询已批准的交付包 |
| `GET` | `/tools/status` | 查看 MCP 工具可用性 |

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
├── itinerary.html       # 交互式单文件行程指南（主视图，离线可用）
├── itinerary.md         # Markdown 行程卡（仅展示关联证据摘要）
├── itinerary.ics        # RFC 5545 日历，可导入手机/日历应用
├── trip.json            # 完整行程结构化数据
├── evidence.json        # 完整证据与溯源数据
├── budget.md            # 已知费用/待确认项预算汇总
├── booking-checklist.md # 待预订清单（免费项目标注免费）
└── manifest.json        # 文件哈希、大小与版本清单
```

HTML 卡片面向普通用户，不展示内部 ID、原始枚举代码和大段证据；完整审计信息保留在 JSON 文件中。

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
