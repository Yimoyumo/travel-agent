# 旅游 Agent 评估结果

## 实验条件

- 模式：`multi_agent`
- 编排方式：`planner_research_validator_graph`
- 模型：`deterministic-fake-agent` (v1)
- 提示词版本：`evaluation-prompts-v1`
- 工具版本：`fake-tools-v1`
- 评估集版本：`sha256:8b30655f778e73d1`
- 运行时间：`2026-12-15T07:22:22.167094+00:00`
- 数据源：`fake_tools`（Fake Tools=True，网络=False，真实 Key=False）
- 写工具：`fake_write_handler`，LLM 模式：`deterministic_no_llm_calls`
- 缓存策略：per-task isolated TTL cache; tool spec TTLs unchanged
- 并发：1，重复轮次：1

## 总体汇总

| 指标 | 数值 |
|---|---:|
| 任务数 | 12 |
| 完成数 | 12 |
| 完成率 | 100.0% |

### 分类完成情况

| 类别 | 完成/总数 | 完成率 |
|---|---:|---:|
| normal | 5/5 | 100.0% |
| back_edge | 4/4 | 100.0% |
| negative | 3/3 | 100.0% |

### 指标统计（均值 / 中位数）

| 指标 | 平均值 | 中位数 | 合计 |
|---|---:|---:|---:|
| Agent 轮数 (`agent_rounds`) | 5.17 | 4 | 62 |
| 工具调用次数 (`tool_calls`) | 9.75 | 11 | 117 |
| 耗时(ms) (`duration_ms`) | 107.33 | 117 | 1288 |
| 总 token (`total_tokens`) | 0 | 0 | 0 |
| 修复次数 (`repair_count`) | 0.42 | 0 | 5 |
| 审批轮次 (`approval_rounds`) | 0.83 | 1 | 10 |
| 重复工具调用 (`duplicate_tool_calls`) | 0 | 0 | 0 |
| 估算成本(USD) (`estimated_cost`) | 0 | 0 | 0 |

### 错误层分布

| 错误层 | 数量 |
|---|---:|
| parsing | 0 |
| routing | 0 |
| parameter | 1 |
| semantic | 2 |
| execution | 1 |
| result | 3 |

## 逐题结果

| 任务 | 完成 | 轮数 | 工具调用 | 耗时(ms) | token | 修复 | 审批 | 重复调用 | 错误层 | 失败原因 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| normal-01 | 是 | 4 | 12 | 161 | 0 | 0 | 1 | 0 | - |  |
| normal-02 | 是 | 4 | 10 | 109 | 0 | 0 | 1 | 0 | - |  |
| normal-03 | 是 | 4 | 10 | 125 | 0 | 0 | 1 | 0 | - |  |
| normal-04 | 是 | 4 | 10 | 127 | 0 | 0 | 1 | 0 | - |  |
| normal-05 | 是 | 4 | 12 | 104 | 0 | 0 | 1 | 0 | - |  |
| backedge-01 | 是 | 8 | 16 | 163 | 0 | 1 | 2 | 0 | result |  |
| backedge-02 | 是 | 8 | 12 | 171 | 0 | 1 | 1 | 0 | execution |  |
| backedge-03 | 是 | 8 | 11 | 138 | 0 | 1 | 1 | 0 | semantic |  |
| backedge-04 | 是 | 8 | 13 | 108 | 0 | 1 | 1 | 0 | result |  |
| negative-01 | 是 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | parameter |  |
| negative-02 | 是 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | semantic |  |
| negative-03 | 是 | 8 | 11 | 82 | 0 | 1 | 0 | 0 | result |  |

## 说明

- 评估集固定为 `evaluation/tasks.json` 的 12 题；基线（`single_agent`）与改进版（`multi_agent`）使用同一评估集、同一 Fake Tools、同一确定性服务，唯一控制变量为编排方式。
- 错误层采用统一六层：解析 / 路由 / 参数 / 语义 / 执行 / 结果；成功且未触发任何错误层时记录为 `null`。
- 当前运行不调用真实 LLM 或网络，token 与估算成本为 0；指标口径仍按 DESIGN.md 第 18–19 节输出，便于替换真实模型后对比。
