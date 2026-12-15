# 旅游 Agent 评估结果

## 实验条件

- 模式：`single_agent`
- 编排方式：`single_monolithic_executor`
- 模型：`deterministic-fake-agent` (v1)
- 提示词版本：`evaluation-prompts-v1`
- 工具版本：`fake-tools-v1`
- 评估集版本：`sha256:8b30655f778e73d1`
- 运行时间：`2026-12-15T07:22:22.144373+00:00`
- 数据源：`fake_tools`（Fake Tools=True，网络=False，真实 Key=False）
- 写工具：`fake_write_handler`，LLM 模式：`deterministic_no_llm_calls`
- 缓存策略：per-task isolated TTL cache; tool spec TTLs unchanged
- 并发：1，重复轮次：1

## 总体汇总

| 指标 | 数值 |
|---|---:|
| 任务数 | 12 |
| 完成数 | 8 |
| 完成率 | 66.7% |

### 分类完成情况

| 类别 | 完成/总数 | 完成率 |
|---|---:|---:|
| normal | 5/5 | 100.0% |
| back_edge | 0/4 | 0.0% |
| negative | 3/3 | 100.0% |

### 指标统计（均值 / 中位数）

| 指标 | 平均值 | 中位数 | 合计 |
|---|---:|---:|---:|
| Agent 轮数 (`agent_rounds`) | 4.08 | 5 | 49 |
| 工具调用次数 (`tool_calls`) | 8.67 | 10 | 104 |
| 耗时(ms) (`duration_ms`) | 35.92 | 35 | 431 |
| 总 token (`total_tokens`) | 0 | 0 | 0 |
| 修复次数 (`repair_count`) | 0 | 0 | 0 |
| 审批轮次 (`approval_rounds`) | 0.58 | 1 | 7 |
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
| normal-01 | 是 | 5 | 12 | 33 | 0 | 0 | 1 | 0 | - |  |
| normal-02 | 是 | 5 | 10 | 54 | 0 | 0 | 1 | 0 | - |  |
| normal-03 | 是 | 5 | 10 | 66 | 0 | 0 | 1 | 0 | - |  |
| normal-04 | 是 | 5 | 10 | 42 | 0 | 0 | 1 | 0 | - |  |
| normal-05 | 是 | 5 | 12 | 29 | 0 | 0 | 1 | 0 | - |  |
| backedge-01 | 否 | 5 | 10 | 50 | 0 | 0 | 1 | 0 | result | 审批被驳回后单 Agent 基线未执行定向修复 |
| backedge-02 | 否 | 5 | 10 | 80 | 0 | 0 | 1 | 0 | execution | 12306 302 后缺少城际交通证据且未触发修复回边 |
| backedge-03 | 否 | 4 | 9 | 19 | 0 | 0 | 0 | 0 | semantic | 第 1 天 南京博物院 的时段 10:30-12:30 不在营业时间 09:00-11:00 内 |
| backedge-04 | 否 | 4 | 11 | 37 | 0 | 0 | 0 | 0 | result | 预算超支 7600.00 CNY：总额 12400.00 超过上限 4800.00 |
| negative-01 | 是 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | parameter |  |
| negative-02 | 是 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | semantic |  |
| negative-03 | 是 | 4 | 10 | 21 | 0 | 0 | 0 | 0 | result |  |

## 说明

- 评估集固定为 `evaluation/tasks.json` 的 12 题；基线（`single_agent`）与改进版（`multi_agent`）使用同一评估集、同一 Fake Tools、同一确定性服务，唯一控制变量为编排方式。
- 错误层采用统一六层：解析 / 路由 / 参数 / 语义 / 执行 / 结果；成功且未触发任何错误层时记录为 `null`。
- 当前运行不调用真实 LLM 或网络，token 与估算成本为 0；指标口径仍按 DESIGN.md 第 18–19 节输出，便于替换真实模型后对比。
