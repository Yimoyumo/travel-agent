# Travel Agent

基于 LangGraph 的可复核旅行规划 Agent。设计文档见 [`DESIGN.md`](./DESIGN.md)。

## 当前状态

项目主干已初始化，包含：

- Python + uv 环境；
- FastAPI 健康检查；
- Pydantic Settings 配置骨架；
- pytest / Ruff / mypy 检查入口。

功能模块正在按独立 Git 功能分支开发。

## MCP 数据源

项目优先使用现成 MCP，不手写供应商 HTTP 接口：

- 12306：托管 Streamable HTTP MCP
- 高德：官方 Streamable HTTP MCP
- Tavily：官方远程 MCP
- 飞猪：FlyAI MCP Server（stdio，需要 Node.js/npx）
- Trip.com：`china-travel-mcp`（stdio，需要 uvx）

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

## 检查命令

```bash
uv run ruff check .
uv run mypy src
uv run pytest
```
