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
- 3 Agent 多 Agent 图编排；
- 12306、高德、飞猪、Trip.com、Tavily MCP 接入；
- 确定性预算、排程、证据与校验服务；
- 澄清、校验修复、用户审批、驳回重做；
- SQLite 跨进程检查点、持久幂等与审批存储；
- `save-itinerary` 原子写入与旅行交付包渲染；
- FastAPI 会话、恢复、重规划和交付包查询接口；
- pytest / Ruff / mypy 检查入口。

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

## 检查命令

```bash
uv run ruff check .
uv run mypy src evaluation tests
uv run --with pylint pylint -E src/travel_agent evaluation
uv run --with pylint pylint --disable=all --enable=C0114,C0115,C0116 src/travel_agent evaluation
uv run pytest
```
