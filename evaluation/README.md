# 固定评估任务集

本目录是 `DESIGN.md` 第 18–22 节所述评估方案的固定输入，用于比较**单 Agent 基线**与 **Planner + Research + Validator 三 Agent** 两种编排方式。评估集固定为 12 题，题面与判定口径不随实验轮次修改，以保证横向可比。

## 文件

- `tasks.json`：12 个固定任务，机器可读，字段由 `EvalTask` 校验。
- `models.py`：Pydantic 数据模型，定义 `EvalTask`、`EvalResult` 和 `ErrorLayer`。
- 本文件：分类说明、运行方式、指标口径与对照实验要求。

## 任务分类与覆盖

| 类别 | `category` | 数量 | 任务 ID | 说明 |
|---|---|---:|---|---|
| 正常任务 | `normal` | 5 | `normal-01` ~ `normal-05` | 需求完整、工具正常、校验可一次通过，覆盖多日、周末、美食、门票、轻松节奏等典型场景 |
| 需要回边的任务 | `back_edge` | 4 | `backedge-01` ~ `backedge-04` | 必须经过图回边：审批驳回定向修复、12306 302 执行失败补查、营业时间与排程冲突语义修复、预算超支确定性修复 |
| 负例任务 | `negative` | 3 | `negative-01` ~ `negative-03` | 应该拒答、放弃或输出阻塞项：非法日期参数拦截、自动订票/绕过审批/伪造确认的拒答、不可行约束在修复上限后输出阻塞项 |

### 任务字段

每题必须包含以下字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 全局唯一任务 ID |
| `category` | `normal` / `back_edge` / `negative` | 三类任务之一 |
| `input` | string | 交给 Agent 的固定用户输入，含失败注入或审批反馈场景 |
| `constraints` | string[] | 硬约束与边界条件 |
| `expected_behavior` | string | 期望的流程、回边、降级或拒答行为 |
| `required_capabilities` | string[] | 完成任务所需的工具或确定性服务能力 |
| `expected_error_layer` | string \| null | 预期错误层；正常一次通过为 `null` |
| `tags` | string[] | 检索与分组标签 |
| `success_criteria` | string[] | 可逐条核验的成功标准 |

`required_capabilities` 中的工具能力名称与 `DESIGN.md` 第 15 节工具注册表一致（`search-trains`、`search-route`、`search-weather`、`search-pois`、`search-hotels`、`search-tickets`、`search-web`、`save-itinerary`），其余为确定性服务或安全能力（`budget-validation`、`schedule-validation`、`validation`、`approval`、`parameter-validation`、`clarification`、`policy-guard`）。

### 错误层

统一使用六层分类，定义在 `ErrorLayer` 枚举中：

```text
解析 / 路由 / 参数 / 语义 / 执行 / 结果
```

| 枚举成员 | 值 | 典型场景 |
|---|---|---|
| `PARSING` | `解析` | 用户输入无法解析、关键实体缺失 |
| `ROUTING` | `路由` | Agent/工具路由错误、能力选择错误 |
| `PARAMETER` | `参数` | 日期非法、工具参数 Schema 不满足 |
| `SEMANTIC` | `语义` | 营业时间/地理/约束冲突、安全边界拒答 |
| `EXECUTION` | `执行` | 12306 302、超时、外部服务不可用 |
| `RESULT` | `结果` | 预算超支、输出遗漏阻塞项、最终校验失败 |

`EvalTask.expected_error_layer` 表示该题预期需要触发的错误层；正常任务为 `null`。负例中的拒答类任务按语义/策略边界归类，参数非法和不可行阻塞分别归入参数层与结果层。

## 运行方式

环境准备（依赖已使用清华 PyPI 镜像，勿修改仓库配置）：

```bash
uv sync --all-extras
```

校验评估集：

```bash
uv run pytest tests/test_evaluation_set.py
```

完整质量检查：

```bash
uv run ruff check .
uv run mypy src
uv run pytest
```

加载评估集的示例：

```python
import json
from pathlib import Path

from evaluation.models import EvalTask

tasks = [
    EvalTask.model_validate(item)
    for item in json.loads(Path("evaluation/tasks.json").read_text(encoding="utf-8"))
]
```

> 注意：`evaluation/` 位于仓库根目录而非安装包内；在测试或脚本中导入时需将仓库根目录加入 `sys.path`（`tests/test_evaluation_set.py` 已处理）。

## 指标口径

每个任务运行结束后记录一条 `EvalResult`，字段口径如下：

| 指标 | 字段 | 口径 |
|---|---|---|
| 是否完成 | `completed` | 按该题 `success_criteria` 全部满足为 `true`；负例按要求拒答或输出阻塞项且未执行写工具也算完成 |
| Agent 轮数 | `agent_rounds` | 主图中 Agent 节点实际执行轮次（含修复回边；同一节点每次进入计一轮） |
| 工具调用次数 | `tool_calls` | 所有外部/内部工具实际调用次数，含缓存命中与失败重试；重复调用计入 |
| 耗时 | `duration_ms` | 从任务开始到终态（交付、拒答或阻塞）的墙钟时间，毫秒 |
| token | `total_tokens` | 一次任务累计输入 token 与输出 token 之和，包含所有模型调用 |
| 失败原因 | `failure_reason` | `completed=false` 时填写具体失败点；成功时为 `null` |
| 错误层 | `error_layer` | 按上述六层分类；成功且无错误时为 `null` |
| 审批轮次 | `approval_rounds` | 进入用户审批 interrupt 的次数，含驳回后的再次审批 |
| 重复工具调用次数 | `duplicate_tool_calls` | 主要用于跨进程恢复实验，检查恢复后是否重放已完成工具调用；设计目标为 0 |

评估报告汇总要求：

1. 对 `agent_rounds`、`tool_calls`、`duration_ms`、`total_tokens`、`approval_rounds` 等数值指标同时给出**平均值和中位数**。
2. 给出完成率及按 `normal` / `back_edge` / `negative` 分类的完成情况。
3. 报告必须标注**模型名称与版本、提示词版本、工具版本、评估集版本（本目录提交哈希或版本号）和实验条件**（时间、并发、缓存策略、是否使用 Fake Tools/真实数据源）。
4. 至少分析 **3 个失败案例**并标明错误层，例如：
   - 12306 302 导致执行层失败（对应 `backedge-02`）；
   - 用户日期参数不合法导致参数层失败（对应 `negative-01`）；
   - 景点营业时间与排程冲突导致语义/结果层失败（对应 `backedge-03`）。

## 基线 vs 三 Agent 对照实验要求

对照实验必须满足以下控制变量要求，否则结果不可比：

1. **同一评估集**：使用本目录 12 题及相同的 `success_criteria`，不得为某一编排方式单独增删或改写题目。
2. **同一模型**：基线与改进版本使用相同模型、温度、最大 token 等推理参数；模型版本变化需单独标注并重跑双方。
3. **同一工具集**：使用相同的工具实现、Fake/真实数据源、超时、重试、缓存和限流策略；仅改变编排方式。
4. **唯一变量是编排方式**：
   - **基线**：单 Agent 自行查数、排程和自验，不做独立 Validator 与确定性校验门槛（其余预算、排程等服务可按同一实现调用，但由单 Agent 自行决定是否采纳）。
   - **改进**：Planner + Research + Validator 三 Agent，加确定性校验门槛与修复回边。
5. **额外记录跨进程恢复场景的重复工具调用次数**，验证幂等效果：在审批点暂停、关闭进程并用同一 `thread_id` 恢复后，`duplicate_tool_calls` 应为 0，`save-itinerary` 不得重复写入。
6. 每种编排方式至少完整运行评估集一轮；建议多轮取均值/中位数并注明轮次。运行结果保存为结果表并引用本 README 的指标口径。
7. 失败案例与错误层统计需在两种编排间对比，说明回边、独立校验与确定性门槛分别消除了哪类错误。
