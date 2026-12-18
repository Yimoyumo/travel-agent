# 10 分钟答辩与四幕现场演示脚本

## 总体时间分配

| 时间 | 环节 | 时长 | 目标 |
|---|---|---:|---|
| 0:00–1:30 | 开场：问题、架构与约束 | 1.5 min | 讲清“可复核旅行规划 Agent”和 3 Agent 分工 |
| 1:30–3:30 | 第一幕：正常任务 | 2 min | 展示澄清/查数/排程/校验/审批/交付包全链路 |
| 3:30–5:00 | 第二幕：失败任务 | 1.5 min | 展示 302 错误分层、有限重试与定向修复回边 |
| 5:00–7:00 | 第三幕：跨进程恢复 | 2 min | 展示 SQLite 检查点暂停、重启恢复、重复调用为 0 |
| 7:00–9:00 | 第四幕：人工驳回 | 2 min | 展示驳回意见写状态、revision 升级、二次审批 |
| 9:00–10:00 | 总结与评估结果 | 1 min | 用 100% vs 66.7%、重复调用 0 收尾 |

> 演示前准备（不计入 10 分钟）：执行 `uv sync --all-extras`，按 `.env.example` 配置真实 MCP Key；确认 `curl http://127.0.0.1:8000/tools/status` 中所需能力可用。若现场无网络/无 Key，直接使用每一幕给出的“离线兜底命令”，它们基于仓库内确定性 Fake Tools 和 Fake Agent，不访问网络。

```bash
# 终端 A：启动服务（演示第三幕重启时用同一命令）
uv run uvicorn travel_agent.api.app:app --host 127.0.0.1 --port 8000
export BASE=http://127.0.0.1:8000
```

推荐使用 `jq` 提取字段；若没有 `jq`，将 JSON 粘贴到 `python3 -m json.tool` 查看即可。

---

## 开场：问题、架构与约束（0:00–1:30）

**操作步骤**

1. 屏幕展示 `DESIGN.md` 的架构图（或 `docs/tech-report.md` 第 3 节主图说明）。
2. 口述核心流程：`需求澄清 → 并行查数 → 生成行程 → 独立校验 → 用户审批 → 保存交付包`。
3. 指出三个关键边界：事实带证据、确定性门槛、副作用前审批。

**预期画面**

- 架构图上突出 3 个 Agent：Planner（澄清/计划/生成/修复）、Research（按计划并行查 MCP）、Validator（独立语义审查 + 确定性校验）。
- 状态模型标注 8 个顶层字段：`request`、`research_task`、`evidence`、`candidates`、`itinerary`、`validation`、`approval`、`runtime`。

**讲解要点**

- 不是让模型自由发挥：Planner 不能自验自批，Validator 不能修改行程，最终通过由确定性代码决定。
- 业务查询只读，唯一写工具 `save-itinerary` 只有在用户批准结构化参数后执行；不自动订票或支付。
- 回边有限：最多 1 次自动修复、最多 2 轮审批；不可行时输出草稿和阻塞项。

---

## 第一幕：正常任务（1:30–3:30，2 分钟）

**目标**：完整走通 `clarify → research → plan → enrich → validate → request_approval → approval → save`，展示结构化审批参数和交付包。

**操作步骤**

```bash
# 1. 创建行程
curl -s -X POST "$BASE/trips" \
  -H 'Content-Type: application/json' \
  -d '{"raw_input":"2026年12月26日从上海去北京玩3天2晚，2位成人，预算6000元，喜欢历史文化和胡同"}' \
  | tee /tmp/trip-normal.json | jq '{trip_id,status,revision,approval_status,next_node,interrupts}'

TRIP_ID=$(jq -r '.trip_id' /tmp/trip-normal.json)
APPROVAL_ID=$(jq -r '.interrupts[0].approval_id' /tmp/trip-normal.json)

# 2. 查看结构化写参数（尚未执行写工具）
jq '.interrupts[0].params' /tmp/trip-normal.json

# 3. 批准当前 revision
curl -s -X POST "$BASE/trips/$TRIP_ID/resume" \
  -H 'Content-Type: application/json' \
  -d "{\"decision\":\"approve\",\"approval_id\":\"$APPROVAL_ID\"}" \
  | jq '{trip_id,status,approval_status,revision,interrupts}'

# 4. 查看交付包
curl -s "$BASE/trips/$TRIP_ID/package" \
  | jq '{trip_id,revision,available,files,manifest}'
```

**预期画面**

- 创建后：`status = "awaiting_approval"`，`approval_status = "pending"`，`revision = 1`，`interrupts[0].type = "approval"`，`action = "save-itinerary"`。
- `params` 包含：`trip_id`、`revision=1`、`output_dir`、`formats=["md","json"]`、`content_hash="sha256:..."`、`overwrite_policy="reject_if_exists"`。
- 批准前 GET `/package` 返回 404（未批准不生成交付包）；批准后 `status = "completed"`、`approval_status = "approved"`、`interrupts = []`。
- 交付包 `files` 含 `itinerary.html`、`itinerary.md`、`itinerary.ics`、`trip.json`、`evidence.json`、`budget.md`、`booking-checklist.md`、`manifest.json`；`manifest` 中 revision 与 content_hash 对应审批参数。打开 `itinerary.html` 可展示精简交互式行程指南（按天切换、预算明细、预订确认清单、交通衔接、天气/雨天备选、出发前确认和可直接在浏览器打开的高德地图/路线链接）。

**讲解要点**

- `validate` 节点里 Validator Agent 做语义审查，确定性服务检查预算、排程、时间/营业时间、证据状态和链接白名单；通过后才进入审批。
- 审批对象是结构化写参数，不是自然语言摘要；`content_hash` 绑定当前 `revision`，批准前写工具不会执行。
- 行程中的预订状态保持 `not_booked` / `requires_external_booking`，不把“查到可售”说成“已确认/已预订”。

**离线兜底（无 Key 时）**

```bash
uv run pytest -q \
  tests/test_graph_flow.py::test_normal_flow_clarify_research_plan_validate_approve_save \
  tests/test_graph_interrupts.py::test_complete_request_skips_clarification_and_approval_is_structured \
  tests/test_api.py::test_approve_then_query_delivery_package
```

**时间控制**：若超时，跳过逐字段解释 `itinerary`，只强调审批参数、批准前后 package 状态和六个交付文件。

---

## 第二幕：失败任务（3:30–5:00，1.5 分钟）

**目标**：展示工具失败被捕获、分层为 `execution`、有限重试、Validator 识别证据缺口、回边定向补查后恢复。

**操作步骤（离线确定性演示，推荐）**

评估场景 `backedge-02` 固定注入“12306 首次返回 302 重定向，后续查询恢复”：

```bash
uv run python - <<'PY'
from travel_agent.evaluation.runner import load_tasks, run_task

task = next(t for t in load_tasks() if t.id == "backedge-02")
for mode in ("single_agent", "multi_agent"):
    result = run_task(task, mode=mode)
    print(mode, result.model_dump_json(indent=2))
PY
```

**预期画面**

- `single_agent`：`completed=false`，`error_layer="execution"`，`failure_reason` 为“12306 302 后缺少城际交通证据且未触发修复回边”；`repair_count=0`，`approval_rounds=1`。
- `multi_agent`：`completed=true`，`error_layer="execution"`，`repair_count=1`，`approval_rounds=1`，`save` 成功且工具调用次数增加有限。
- 可切到 `docs/eval-results-single.md` 对照同题：轮数 5、工具调用 9、耗时 79 ms；改进版详见 `docs/eval-results.md`（轮数 8、工具调用 10、耗时 156 ms）。

**讲解要点**

- 评估场景的 302 被归为执行层且标记为可重试，网关按场景上限最多尝试 2 次；真实 MCP 适配器对 3xx 不做自动跟随/重试。两种路径都不无限重试或绕过风控。
- Research 返回部分失败（`failed_capabilities`），不伪造车次；Validator 生成 `missing_transport_evidence` 证据缺口。
- 回边只补查受影响能力：这里只重新派发 `TRAIN`，不是重跑全部查询；恢复后重新校验并审批。
- 再口头补充 `negative-01`：非法日期 `2026-02-30` 在参数层被拦截，0 工具调用、不改写日期。

**真实 API 版可选操作**（需要可用的 12306 MCP 和失败注入环境）：在服务端日志/审计日志中定位 `search-trains` 的失败记录，展示审计事件 `error_layer=execution`、`event=retry` 及后续成功；若现场无法稳定复现 302，坚持使用上面的离线命令。

**离线兜底**

```bash
uv run pytest -q \
  tests/test_evaluation_runner.py::test_single_agent_baseline_uses_same_tasks_but_fails_backedge_repairs \
  tests/test_evaluation_runner.py::test_multi_agent_records_all_metrics_fields_and_error_layers \
  tests/test_tool_gateway.py::test_retry_with_exponential_backoff \
  tests/test_tool_gateway.py::test_timeout_returns_execution_error_without_retry
```

**时间控制**：不要等待真实网络超时；直接运行离线 `run_task`，1 秒内输出结果。

---

## 第三幕：跨进程恢复（5:00–7:00，2 分钟）

**目标**：在审批点暂停后关闭进程，重启服务并使用同一 `thread_id` 从 SQLite 检查点恢复，不重复执行已完成的查询与写操作。

**操作步骤（真实 API 版）**

```bash
# 1. 进程 A：创建行程并停在审批中断
curl -s -X POST "$BASE/trips" \
  -H 'Content-Type: application/json' \
  -d '{"raw_input":"2026年12月26日从上海去北京玩3天2晚，2位成人，预算6000元，喜欢历史文化和胡同"}' \
  | tee /tmp/trip-recovery.json | jq '{trip_id,thread_id,status,revision,interrupts:[.interrupts[]|{type,approval_id,round,revision}]}'

TRIP_ID=$(jq -r '.trip_id' /tmp/trip-recovery.json)
APPROVAL_ID=$(jq -r '.interrupts[0].approval_id' /tmp/trip-recovery.json)

# 2. 记录审批前已产生的审计事件数量
wc -l data/audit.jsonl

# 3. 在终端 A 按 Ctrl+C 关闭进程 A，确认端口无服务
# 4. 用同一启动命令重启服务（进程 B），等待 /health 返回 ok

# 5. 不重新创建行程，直接读取检查点
curl -s "$BASE/trips/$TRIP_ID" \
  | jq '{trip_id,thread_id,status,next_node,revision,approval_status,interrupts}'

# 6. 恢复审批
curl -s -X POST "$BASE/trips/$TRIP_ID/resume" \
  -H 'Content-Type: application/json' \
  -d "{\"decision\":\"approve\",\"approval_id\":\"$APPROVAL_ID\"}" \
  | jq '{trip_id,status,approval_status,revision,interrupts}'

# 7. 展示重启后新增的审计事件（应主要是 approval / execute，不应出现重新查数）
tail -n 10 data/audit.jsonl
```

**预期画面**

- 重启前：`status="awaiting_approval"`、`next_node="approval"`、`approval_status="pending"`、`interrupts[0].approval_id` 固定。
- 重启后 GET 返回相同 `trip_id`、`thread_id`、`revision=1` 和同一 `approval_id`；状态仍是 `awaiting_approval`，没有从头开始。
- 批准后返回 `status="completed"`、`approval_status="approved"`、`interrupts=[]`；`GET /package` 可读取交付包。
- 审计日志中 `save-itinerary` 只有一次 `execute`；没有重新执行 `search-trains/search-pois/search-weather/search-hotels` 的新记录。

**自动化证据（可与上面同时展示）**

```bash
uv run pytest -q tests/test_graph_recovery.py
```

该文件用子进程模拟进程 A/进程 B：进程 B 使用新的 Fake Tools 计数器加载同一 `checkpoints.sqlite`，断言 4 个读工具调用次数为 0、`research` 在轨迹中只出现 1 次、`save-itinerary` 只执行 1 次；另外两个用例验证 SQLite 幂等存储在重启后重放同一写请求时返回首次结果、handler 调用次数为 0。

**讲解要点**

- 检查点位于 `data/checkpoints.sqlite`，审批记录在 `data/approvals.sqlite`，幂等结果在 `data/idempotency.sqlite`；三者跨进程持久化。
- 恢复从 `next_node` 继续；副作用集中在 `save` 节点，写工具幂等键为 `sha256(tool_name + canonical_json(params))`。
- 已批准参数与 `content_hash` 绑定，重复恢复调用不会产生第二次文件写入。

**时间控制**：若现场重启服务耗时不可控，直接运行 `tests/test_graph_recovery.py`，并用 `docs/eval-results.md` 中 `duplicate_tool_calls = 0` 佐证。

---

## 第四幕：人工驳回（7:00–9:00，2 分钟）

**目标**：驳回 `save-itinerary` 并填写意见，展示反馈写入状态、退回 Planner 定向修复、生成新 `revision`、重新校验并再次审批；批准前不执行写工具。

**操作步骤**

```bash
# 1. 创建行程（停在第一轮审批）
curl -s -X POST "$BASE/trips" \
  -H 'Content-Type: application/json' \
  -d '{"raw_input":"2026年12月26日从上海去杭州3天2晚，2位成人，预算4000元"}' \
  | tee /tmp/trip-reject.json | jq '{trip_id,status,revision,approval_status,interrupts}'

TRIP_ID=$(jq -r '.trip_id' /tmp/trip-reject.json)
FIRST_APPROVAL_ID=$(jq -r '.interrupts[0].approval_id' /tmp/trip-reject.json)

# 2. 驳回并提交反馈
curl -s -X POST "$BASE/trips/$TRIP_ID/resume" \
  -H 'Content-Type: application/json' \
  -d '{"decision":"reject","approval_id":"'"$FIRST_APPROVAL_ID"'","feedback":"酒店预算占比太高，请换成更经济的酒店并去掉一个付费景点"}' \
  | tee /tmp/trip-reject-2.json \
  | jq '{trip_id,status,revision,approval_status,interrupts,itinerary:{revision:.itinerary.revision,change_reason:.itinerary.change_reason,risks:.itinerary.risks}}'

# 3. 此时仍未生成交付包
curl -s -o /dev/null -w "%{http_code}\n" "$BASE/trips/$TRIP_ID/package"

# 4. 第二轮批准
SECOND_APPROVAL_ID=$(jq -r '.interrupts[0].approval_id' /tmp/trip-reject-2.json)
curl -s -X POST "$BASE/trips/$TRIP_ID/resume" \
  -H 'Content-Type: application/json' \
  -d "{\"decision\":\"approve\",\"approval_id\":\"$SECOND_APPROVAL_ID\"}" \
  | jq '{trip_id,status,approval_status,revision,interrupts}'

# 5. 查看 revision=2 的交付包
curl -s "$BASE/trips/$TRIP_ID/package" \
  | jq '{trip_id,revision,available,files,content_hash}'
```

**预期画面**

- 驳回后响应：`status="awaiting_approval"`、`revision=2`、`itinerary.revision=2`、`approval_status="pending"`、`interrupts[0].type="approval"`、`interrupts[0].round=2`，`approval_id` 与第一轮不同，`change_reason`/`risks` 中包含用户反馈。
- 驳回后、第二轮批准前，GET `/package` 返回 `404`，证明未执行写工具。
- 第二轮批准后：`status="completed"`、`approval_status="approved"`；交付包 `revision=2`，`content_hash` 与第一轮不同。
- 审计/状态中可指出第一轮审批记录为 `rejected`，第二轮记录为 `approved`；`save-itinerary` 仅在第二轮批准后出现一次 `execute`。

**讲解要点**

- 驳回必须改变行为：`approval.feedback` 写入状态 → `repair` 节点读取反馈 → Planner 定向替换酒店/付费项目 → 新 `revision` → 重新校验 → 第二轮审批。
- 审批最多两轮；驳回不从头重跑无关查数，且旧版本保留 `change_reason` 便于追溯。
- 审批对象是当前 revision 的结构化写参数，新 revision 需要新的 `approval_id` 和新的批准。

**离线兜底**

```bash
uv run pytest -q \
  tests/test_graph_flow.py::test_approval_rejection_writes_feedback_and_revises_itinerary \
  tests/test_api.py::test_reject_flight_feedback_triggers_revision_and_second_approval \
  tests/test_api.py::test_unapproved_write_tool_is_blocked_fail_closed
```

这些用例使用 Fake Tools，明确断言：第一轮酒店为“西湖酒店” → 驳回后 revision=2 酒店为“湖滨酒店”、`approval.round=2`、写工具调用次数仍为 0 → 第二轮批准后写工具调用 1 次且参数 revision=2；未批准写工具调用返回 `approval_required`。

**时间控制**：若现场真实数据只有一家酒店导致替换不可见，重点展示 `revision=2`、`round=2`、新 `approval_id`、反馈进入 `change_reason`/`risks` 和批准前 package 404，并切换离线用例展示确定性酒店替换。

---

## 总结与评估结果（9:00–10:00，1 分钟）

**操作步骤**

1. 切到 `docs/eval-results.md` 与 `docs/eval-results-single.md` 的“总体汇总”表。
2. 展示 `docs/tech-report.md` 第 5–6 节对比与失败分析（或本页摘要）。

**预期画面 / 口述数字**

- 固定 12 题、同一 Fake Tools、同一确定性服务，仅改变编排方式：
  - 单 Agent 基线：完成 8/12（66.7%），`back_edge` 0/4。
  - 三 Agent 改进版：完成 12/12（100.0%），`back_edge` 4/4。
- 代价：Agent 轮数均值 4.08 → 5.17，工具调用均值 7.17 → 8.08，耗时均值 25.92 ms → 80.00 ms；修复次数合计 5，审批轮次合计 10。
- 安全与恢复：重复工具调用两版均为 0；跨进程恢复后读工具不重跑、写工具幂等重放只执行一次。
- 四个失败案例分别定位到结果层（驳回未修复、预算超支）、执行层（12306 302）和语义层（营业时间冲突），通过回边修复或确定性门槛解决。

**收尾话术**

> 这个项目的重点不是让模型“看起来会规划”，而是让旅行事实可追溯、硬约束可计算、失败可定位、副作用可审批可恢复。当前确定性评估证明三 Agent 编排在回边任务上从 0/4 提升到 4/4；下一步会用真实模型与真实 MCP 在同一 12 题上补齐 token、成本和延迟对比。

**常见提问速答**

- **为什么保留 3 个 Agent 而不是更多？** 三类职责已覆盖规划、查数、审查；更多 Agent 增加延迟和状态复杂度，收益需由指标证明。
- **为什么评估 token/成本是 0？** 当前对照实验是确定性 Fake Agent/Fake Tools，不调用 LLM；指标口径已固定，接真实模型后即可比较。
- **怎么保证不重复写？** 审批参数哈希 + SQLite 幂等表 + 检查点恢复；`tests/test_graph_recovery.py` 覆盖跨进程重放。
- **为什么驳回不会从头开始？** 反馈写入 `approval` 状态，`repair` 只映射受影响能力回到 Planner；原查询证据保留在共享状态。
