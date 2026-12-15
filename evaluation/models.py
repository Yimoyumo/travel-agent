"""评估任务与结果的数据模型。"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from travel_agent.domain.enums import ErrorLayer as ErrorLayer


class EvalCategory(StrEnum):
    """评估任务的三类划分。"""

    NORMAL = "normal"
    BACK_EDGE = "back_edge"
    NEGATIVE = "negative"


class EvalTask(BaseModel):
    """固定评估集中的单个任务。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    category: EvalCategory
    input: str = Field(min_length=1)
    constraints: list[str] = Field(min_length=1)
    expected_behavior: str = Field(min_length=1)
    required_capabilities: list[str] = Field(min_length=1)
    expected_error_layer: ErrorLayer | None = None
    tags: list[str] = Field(min_length=1)
    success_criteria: list[str] = Field(min_length=1)


class EvalResult(BaseModel):
    """单次评估运行中一个任务的记录。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1)
    completed: bool
    agent_rounds: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    failure_reason: str | None = None
    error_layer: ErrorLayer | None = None
    repair_count: int = Field(default=0, ge=0)
    approval_rounds: int = Field(default=0, ge=0)
    duplicate_tool_calls: int = Field(default=0, ge=0)
