# 真实 Key 端到端测试报告

> 说明：本文记录 2026-12-15 与 2026-12-18 的真实 Key 回归结果。2026-12-18 为 P0 修复后的最新端到端回归；2026-12-15 条目保留为历史记录。当前默认交付包为 8 个文件（含 `itinerary.html`、`itinerary.ics`），最新结构与检查方式见 `README.md`、`DESIGN.md` 与 `AGENTS.md`。

## 最新回归：2026-12-18

- 请求：`2026年12月19日从上海去杭州玩2天，2人，预算3000元，高铁往返，市内公交，轻松节奏，喜欢自然风光`
- 方式：FastAPI 后台任务 `POST /trips?background=true`，真实 DeepSeek + 真实 MCP（12306、高德、飞猪、Trip.com、Tavily）
- 结果：约 181 秒到达 `awaiting_approval`（revision 2）；确定性校验与语义校验 `pass`，`hard_errors=0`、`warnings=7`；证据 892 条、候选 184 个
- 预算语义：`total=0.0`、`within_budget=null`、`unconfirmed_count=5`，不再在全部费用未知时误判“预算内”
- 修复链路：revision 1 校验失败后自动修复仅执行 1 次；revision 2 校验通过并生成新审批；修复后的 `item_id`、交通时刻、风险/待确认与预算保持一致
- 天气口径：第 1 天大雨使用真实预报并附室内备选；第 2 天预报为多云/晴，修复提案中的 `add_weather_backup` 被确定性拒绝，未再写入“第 2 天有雨”伪事实
- 工具隔离：审计记录确认 ReAct 使用原生只读 MCP 工具（如 `search_hotel`、`search_poi`、`search_train`、`maps_geo` 等）；`/tools/status` 基于 discovery binding 如实标记 `ticket` 不可用；审批前无 `save-itinerary` 调用
- 审批与交付：批准后 `status=completed`、8 文件交付包生成；`file_entries` 中 7 个内容文件 SHA-256 与大小全部匹配，`content_hash` 与审批参数一致；重启服务后仍可读取 `completed/approved` 状态与 8 文件交付包
- 已知软警告：语义校验仍提出酒店离景点较远、第 1 天雨天备选与主行程场馆重复、第 2 天缺少到杭州西站的可验证通勤段、杭州西站坐标偏差、自然风光比例偏少等 7 条 `warnings`，均不阻塞审批且已保留在交付包中

---

## 历史回归：2026-12-15

- 测试日期：2026-12-15
- 测试方式：真实 MCP + DeepSeek API + FastAPI 跨进程恢复
- 测试范围：只读查询、行程生成、校验、审批和本地交付包写入；不包含真实订票、下单或支付
- 密钥：仅从本地 `.env` 读取，不写入仓库、日志或本文档

## 1. 环境与配置

| 组件 | 配置 |
|---|---|
| LLM | DeepSeek `deepseek-flash`，OpenAI-compatible API |
| 12306 | 托管 Streamable HTTP MCP |
| 高德 | 官方 Streamable HTTP MCP |
| 飞猪 | FlyAI MCP Server，正式 Key 使用 `FLYAI_API_KEY` |
| Tavily | 官方远程 MCP |
| Trip.com | `china-travel-mcp==1.0.2`，固定版本避免 `1.0.3` 的上游启动错误 |

## 2. 测试结果

### 2.1 LLM 结构化抽取

输入：

```text
12月20日从上海去杭州玩5天，2个人
```

输出：

```json
{"origin":"上海","destination":"杭州","days":5,"travelers":2}
```

结果：通过；记录 277 tokens。

### 2.2 MCP 发现与单能力调用

5 个 MCP Server 均发现成功。代表性真实调用结果：

| 能力 | 结果 |
|---|---|
| 12306 车次 | 成功，返回 354 条车次与余票证据 |
| 高德 POI | 成功，返回博物馆、餐饮等候选 |
| 高德天气 | 成功，返回目的地预报证据 |
| 高德公交路径 | 成功，返回路径证据 |
| 飞猪酒店 | 成功，正式 Key 返回真实价格与预订链接 |
| Tavily 攻略 | 成功，返回攻略与来源链接 |
| 门票 | 当前 MCP 工具集无兼容的独立门票查询能力，明确标记为不可用 |

### 2.3 完整 API 流程

请求：2026-12-20 至 2026-12-22，上海到杭州，3 天，2 人，预算 5000 元，高铁往返，市内公交，轻松节奏，喜欢美食和博物馆。

| 阶段 | 结果 |
|---|---|
| 创建行程 | `awaiting_approval` |
| 证据 / 候选 | 770 / 155 |
| 行程项 | 9 项，包含往返高铁、博物馆、餐饮和酒店 |
| 确定性校验 | 通过 |
| LLM 语义校验 | 通过，无 `hard_errors` |
| 工具调用 | 7 类读调用成功；门票能力不可用但不阻塞主流程 |
| LLM 指标 | 2 次调用，8327 tokens |

### 2.4 跨进程恢复与交付包

使用新进程加载同一 SQLite Checkpoint 后：

| 检查 | 结果 |
|---|---|
| 恢复行程 | `awaiting_approval` |
| 批准当前 revision | 成功 |
| 最终状态 | `completed` |
| 交付包文件 | `itinerary.md`、`trip.json`、`evidence.json`、`budget.md`、`booking-checklist.md`、`manifest.json` |
| SHA-256 | 5 个内容文件全部匹配 |
| 字节大小 | 5 个内容文件全部匹配 |

## 3. 测试中发现并修复的问题

1. `.env ` 文件名末尾多空格，导致项目无法读取且绕过 `.gitignore`；已改名为 `.env`。
2. 飞猪正式 Key 变量应为 `FLYAI_API_KEY`；已支持该变量并兼容旧名 `FLIGGY_API_KEY`。
3. 12306 车次工具被误判为门票能力；已修正能力识别和 `from_city/to_city/date` 映射。
4. 高德公交路径缺少 `city/cityd`；已补充起点/终点城市参数。
5. 飞猪酒店 `dest_name`、嵌套 `itemList`、`shId`、`detailUrl` 未正确归一化；已修复。
6. 并发首次 MCP discovery 会重复冷启动并导致工具超时；已增加共享锁和创建行程前预发现。
7. 真实网络下 5–10 秒超时偏短；已调整为高德 15 秒、铁路/攻略 20 秒、酒店/门票 30 秒。
8. 12306 中文字段未生成车次候选；已支持 `车次/出发站/到达站/出发时间/到达时间`。
9. 多日行程缺少返程车次；已查询返程并优先选择 14:00 后发车车次。
10. POI 未按兴趣细分；已分别查询美食/博物馆，并正确生成景点与餐饮条目。
11. 预算未体现人数和住宿晚数；已按人数/晚数计算数量。
12. 非官方来源链接被误当作预订链接拦截；已区分 HTTPS 来源校验与预订域名白名单。
13. Trip.com MCP `1.0.3` 上游启动报错；已固定到可用的 `1.0.2`。

## 4. 仍需关注

本次真实流程已通过，但 LLM 保留了以下软警告：

- 12306 返回余票但未返回票价，交通费用仍为未知，不能当作免费。
- 酒店价格需要进一步确认是铺位价、单晚价还是其他计价单位。
- 市内公交通勤的线路和耗时尚未全部写入行程。
- 周一博物馆开放情况需要出行前核实。
- 部分跨区域通勤和返程前缓冲仍偏紧。
- 第 2 天下午与退房安排还可以进一步细化。

这些警告已保留在交付包中，没有被静默忽略。

## 5. 代码质量检查

```bash
uv run ruff check .
uv run mypy src evaluation tests
uv run pytest -q
uv run --with pylint pylint -E src/travel_agent evaluation
```

结果：Ruff、mypy、215 项 pytest 和 Pylint 错误级检查全部通过。完整 Pylint 评分约 9.66/10，剩余项主要为模块复杂度、参数数量和文档字符串等风格建议。
