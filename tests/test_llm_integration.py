"""Tests for optional LLM extraction, service wiring and LLM metrics."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

import travel_agent.api.service as service_module
from travel_agent.agents.planner import ExtractedConstraints, PlannerAgent
from travel_agent.agents.validator import (
    SemanticFinding,
    SemanticReviewOutput,
    ValidatorAgent,
)
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.domain.enums import (
    Capability,
    ErrorLayer,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    Pace,
)
from travel_agent.domain.models import (
    Budget,
    BudgetRange,
    Constraints,
    DateRange,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelRequest,
)
from travel_agent.services.metrics import CallType, MetricsRecorder
from travel_agent.tools.registry import ToolRegistry


class _ScriptedStructuredRunnable:
    def __init__(self, model: FakeChatModel, schema: type[Any], *, include_raw: bool) -> None:
        self._model = model
        self._schema = schema
        self._include_raw = include_raw

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        del config, kwargs
        self._model.calls.append(str(input))
        index = self._model.call_index
        self._model.call_index += 1
        if index >= len(self._model.responses):
            raise IndexError(f"fake chat model has no scripted response for call {index}")
        response = self._model.responses[index]
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, dict) and "parsed" in response:
            return response
        if self._include_raw:
            raw = AIMessage(
                content="{}",
                usage_metadata={
                    "input_tokens": self._model.input_tokens,
                    "output_tokens": self._model.output_tokens,
                    "total_tokens": self._model.input_tokens + self._model.output_tokens,
                },
            )
            return {"raw": raw, "parsed": response, "parsing_error": None}
        return response


class FakeChatModel(BaseChatModel):
    """Minimal scripted chat model supporting structured output calls."""

    responses: list[Any] = Field(default_factory=list)
    calls: list[str] = Field(default_factory=list)
    call_index: int = 0
    model_name: str = "deepseek-chat"
    input_tokens: int = 120
    output_tokens: int = 30
    reject_include_raw: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake-chat-model"

    def _generate(
        self,
        messages: Sequence[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del messages, stop, run_manager, kwargs
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="{}"))])

    def with_structured_output(  # type: ignore[override]
        self,
        schema: type[Any],
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> Any:
        del kwargs
        if include_raw and self.reject_include_raw:
            raise TypeError("include_raw is not supported by this fake")
        return _ScriptedStructuredRunnable(
            self,
            schema,
            include_raw=include_raw and not self.reject_include_raw,
        )


def _settings(tmp_path: Path, *, llm_api_key: str = "") -> Settings:
    return Settings(
        data_dir=str(tmp_path / "data"),
        output_dir=str(tmp_path / "output"),
        checkpoint_db_path=str(tmp_path / "checkpoints.sqlite"),
        approval_db_path=str(tmp_path / "approvals.sqlite"),
        idempotency_db_path=str(tmp_path / "idempotency.sqlite"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        llm_api_key=llm_api_key,
    )


def _itinerary() -> Itinerary:
    return Itinerary(
        trip_id="trip-llm-1",
        revision=1,
        title="杭州一日",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 20)),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                items=[
                    ItineraryItem(
                        item_id="item-free",
                        kind=ItineraryItemType.FREE_TIME,
                        title="自由活动",
                        start_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
                        end_at=datetime(2026, 12, 20, 11, 0, tzinfo=UTC),
                        city="杭州",
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                ],
            )
        ],
        budget=Budget(),
    )


def test_planner_structured_extraction_merges_with_regex_results() -> None:
    model = FakeChatModel(
        responses=[
            ExtractedConstraints(
                origin="北京",
                destinations=["苏州"],
                date_range=DateRange(
                    start_date=date(2027, 1, 1),
                    end_date=date(2027, 1, 2),
                ),
                travelers=9,
                budget_range=BudgetRange(min_amount=0, max_amount=9999),
                interests=["美食", "博物馆"],
                pace=Pace.RELAXED,
            )
        ]
    )
    metrics = MetricsRecorder()
    planner = PlannerAgent(model=model, metrics=metrics)
    request = TravelRequest(
        request_id="req-llm-1",
        raw_input="2026-12-20 至 2026-12-24 从上海去杭州，2个人，预算5000",
    )

    enriched = planner.enrich_request(request)

    constraints = enriched.constraints
    assert constraints.origin == "上海"
    assert constraints.destinations == ["杭州"]
    assert constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 24),
    )
    assert constraints.travelers == 2
    assert constraints.budget_range == BudgetRange(min_amount=5000, max_amount=5000)
    assert constraints.interests == ["美食", "博物馆"]
    assert constraints.pace is Pace.RELAXED
    assert len(model.calls) == 1
    assert "2026-12-20 至 2026-12-24" in model.calls[0]

    records = metrics.records
    assert len(records) == 1
    record = records[0]
    assert record.call_type is CallType.LLM
    assert record.name == "planner.extract_constraints"
    assert record.node == "planner"
    assert record.input_tokens == 120
    assert record.output_tokens == 30
    assert record.estimated_cost > 0
    assert record.success is True
    assert record.error_layer is None
    summary = metrics.summary()
    assert summary.llm_calls == 1
    assert summary.input_tokens == 120
    assert summary.output_tokens == 30
    assert summary.total_tokens == 150
    assert summary.estimated_cost > 0


def test_planner_model_fills_fields_regex_cannot_parse() -> None:
    model = FakeChatModel(
        responses=[
            {
                "destinations": ["杭州"],
                "date_range": {
                    "start_date": "2026-12-20",
                    "end_date": "2026-12-21",
                },
                "travelers": 3,
                "budget": {"currency": "CNY", "min_amount": 1000, "max_amount": 3000},
                "interests": [" 美食 ", "美食", "博物馆"],
                "pace": "relaxed",
            }
        ]
    )
    planner = PlannerAgent(model=model)
    request = TravelRequest(
        request_id="req-llm-2",
        raw_input="从上海去杭州，想吃点好的，节奏轻松",
    )

    constraints = planner.enrich_request(request).constraints

    assert constraints.origin == "上海"
    assert constraints.destinations == ["杭州"]
    assert constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 21),
    )
    assert constraints.travelers == 3
    assert constraints.budget_range == BudgetRange(min_amount=1000, max_amount=3000)
    assert constraints.interests == ["美食", "博物馆"]
    assert constraints.pace is Pace.RELAXED


def test_planner_falls_back_to_regex_when_model_raises() -> None:
    model = FakeChatModel(responses=[RuntimeError("model unavailable")])
    metrics = MetricsRecorder()
    planner = PlannerAgent(model=model, metrics=metrics)
    request = TravelRequest(
        request_id="req-llm-fail",
        raw_input="2026-12-20 至 2026-12-24 从上海去杭州，2个人，预算5000",
    )

    enriched = planner.enrich_request(request)

    constraints = enriched.constraints
    assert constraints.origin == "上海"
    assert constraints.destinations == ["杭州"]
    assert constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 24),
    )
    assert constraints.travelers == 2
    assert constraints.budget_range == BudgetRange(min_amount=5000, max_amount=5000)
    assert constraints.interests == []
    assert constraints.pace is None
    records = metrics.records
    assert len(records) == 1
    assert records[0].success is False
    assert records[0].error_layer is ErrorLayer.EXECUTION
    assert "model unavailable" in str(records[0].metadata.get("error"))


def test_planner_records_parsing_failure_and_falls_back() -> None:
    model = FakeChatModel(
        responses=[
            {
                "raw": AIMessage(
                    content="not json",
                    usage_metadata={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                ),
                "parsed": None,
                "parsing_error": ValueError("cannot parse structured output"),
            }
        ]
    )
    metrics = MetricsRecorder()
    planner = PlannerAgent(model=model, metrics=metrics)
    request = TravelRequest(request_id="req-llm-parse", raw_input="从上海去杭州，2个人")

    enriched = planner.enrich_request(request)

    assert enriched.constraints.origin == "上海"
    assert enriched.constraints.destinations == ["杭州"]
    assert enriched.constraints.travelers == 2
    record = metrics.records[0]
    assert record.success is False
    assert record.error_layer is ErrorLayer.PARSING
    assert record.input_tokens == 10
    assert record.output_tokens == 5


def test_planner_without_model_keeps_deterministic_behavior() -> None:
    planner = PlannerAgent()
    request = TravelRequest(
        request_id="req-no-model",
        raw_input="2026-12-20 至 2026-12-24 从上海去杭州，2个人，预算5000",
    )

    enriched = planner.enrich_request(request)

    constraints = enriched.constraints
    assert constraints.origin == "上海"
    assert constraints.destinations == ["杭州"]
    assert constraints.date_range == DateRange(
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 24),
    )
    assert constraints.travelers == 2
    assert constraints.budget_range == BudgetRange(min_amount=5000, max_amount=5000)
    assert constraints.interests == []
    assert constraints.pace is None


def test_validator_model_review_records_metrics() -> None:
    model = FakeChatModel(
        responses=[
            SemanticReviewOutput(
                findings=[
                    SemanticFinding(
                        code="pace_too_full",
                        message="第一天安排偏紧",
                        severity="warning",
                        item_id="item-free",
                        suggested_fix="减少一个景点",
                    )
                ]
            )
        ]
    )
    metrics = MetricsRecorder()
    validator = ValidatorAgent(model=model, metrics=metrics)
    request = TravelRequest(
        request_id="req-validator-llm",
        raw_input="杭州一日",
        constraints=Constraints(origin="上海", destinations=["杭州"]),
    )

    report = validator.validate(_itinerary(), request=request)

    assert any(issue.code == "semantic_pace_too_full" for issue in report.warnings)
    records = metrics.records
    assert len(records) == 1
    record = records[0]
    assert record.call_type is CallType.LLM
    assert record.name == "validator.semantic_review"
    assert record.node == "validator"
    assert record.success is True
    assert record.error_layer is None
    assert record.input_tokens == 120
    assert record.output_tokens == 30
    assert record.estimated_cost > 0
    assert record.metadata["revision"] == 1


def test_validator_semantic_review_uses_weather_evidence_and_filters_contradictions() -> None:
    day_one = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        items=[
            ItineraryItem(
                item_id="item-free",
                kind=ItineraryItemType.FREE_TIME,
                title="自由活动",
                start_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
                end_at=datetime(2026, 12, 20, 11, 0, tzinfo=UTC),
                city="杭州",
                information_status=InformationStatus.USER_PROVIDED,
            )
        ],
    )
    day_two = ItineraryDay(
        day=2,
        date=date(2026, 12, 21),
        items=[
            ItineraryItem(
                item_id="item-day-two",
                kind=ItineraryItemType.FREE_TIME,
                title="自由活动",
                start_at=datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
                end_at=datetime(2026, 12, 21, 11, 0, tzinfo=UTC),
                city="杭州",
                information_status=InformationStatus.USER_PROVIDED,
            )
        ],
    )
    itinerary = _itinerary().model_copy(
        update={
            "date_range": DateRange(
                start_date=date(2026, 12, 20),
                end_date=date(2026, 12, 21),
            ),
            "days": [day_one, day_two],
        }
    )
    sunny_evidence = Evidence(
        evidence_id="ev-weather-day2",
        provider="amap",
        capability=Capability.WEATHER,
        query="杭州",
        fetched_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
        ttl=3600,
        status=EvidenceStatus.LIVE,
        data={"date": "2026-12-21", "condition": "晴", "temperature": 12},
    )
    finding = SemanticFinding(
        code="weather_backup_missing",
        message="第 2 天预报晴但没有天气备选，缺少室内备选",
        severity="hard",
        item_id="day:2",
        suggested_fix="补充室内备选",
    )
    model = FakeChatModel(responses=[SemanticReviewOutput(findings=[finding])])
    validator = ValidatorAgent(model=model)

    report = validator.validate(itinerary, evidence=[sunny_evidence])

    assert not any(
        issue.code == "semantic_weather_backup_missing"
        for issue in report.hard_errors
    )
    assert model.calls
    assert "预报=晴" in model.calls[0]
    assert "非雨天" in model.calls[0]
    assert "证据摘要:" in model.calls[0]

    rainy_evidence = sunny_evidence.model_copy(
        update={
            "evidence_id": "ev-weather-day2-rain",
            "data": {"date": "2026-12-21", "condition": "小雨", "temperature": 12},
        }
    )
    rainy_model = FakeChatModel(responses=[SemanticReviewOutput(findings=[finding])])
    rainy_report = ValidatorAgent(model=rainy_model).validate(
        itinerary,
        evidence=[rainy_evidence],
    )
    assert any(
        issue.code == "semantic_weather_backup_missing"
        for issue in rainy_report.hard_errors
    )


def test_validator_model_failure_falls_back_and_records_error() -> None:
    model = FakeChatModel(responses=[RuntimeError("validator model down")])
    metrics = MetricsRecorder()
    validator = ValidatorAgent(model=model, metrics=metrics)

    report = validator.validate(_itinerary())

    assert report.status is not None
    assert not any(issue.code == "semantic_pace_too_full" for issue in report.warnings)
    record = metrics.records[0]
    assert record.success is False
    assert record.error_layer is ErrorLayer.EXECUTION
    assert record.name == "validator.semantic_review"


def test_service_without_llm_key_does_not_create_model(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    calls: list[Settings] = []

    def fail_on_create(settings: Settings | None = None) -> BaseChatModel:
        assert settings is not None
        calls.append(settings)
        raise AssertionError("create_chat_model must not be called without an API key")

    monkeypatch.setattr(service_module, "create_chat_model", fail_on_create)
    service = TravelService(
        settings=_settings(tmp_path),
        registry=ToolRegistry(),
    )
    try:
        assert calls == []
        assert service.chat_model is None
        assert service.planner.model is None
        assert service.validator.model is None
        assert service.graph_builder is not None
        assert isinstance(service.graph_builder.planner, PlannerAgent)
        assert service.graph_builder.planner.model is None
        assert isinstance(service.graph_builder.validator, ValidatorAgent)
        assert service.graph_builder.validator.model is None
    finally:
        service.close()


def test_service_with_llm_key_injects_shared_model_and_metrics(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    fake_model = FakeChatModel()
    created: list[Settings | None] = []

    def fake_create(settings: Settings | None = None) -> BaseChatModel:
        created.append(settings)
        return fake_model

    monkeypatch.setattr(service_module, "create_chat_model", fake_create)
    settings = _settings(tmp_path, llm_api_key="sk-test")
    service = TravelService(
        settings=settings,
        registry=ToolRegistry(),
    )
    try:
        assert created == [settings]
        assert service.chat_model is fake_model
        assert service.planner.model is fake_model
        assert service.validator.model is fake_model
        assert service.planner.metrics is service.metrics
        assert service.validator.metrics is service.metrics
        assert service.gateway.metrics is service.metrics
        assert service.graph_builder is not None
        assert isinstance(service.graph_builder.planner, PlannerAgent)
        assert service.graph_builder.planner.model is fake_model
        assert isinstance(service.graph_builder.validator, ValidatorAgent)
        assert service.graph_builder.validator.model is fake_model
    finally:
        service.close()


def test_validator_semantic_findings_deduplicate_same_scope_and_bucket() -> None:
    model = FakeChatModel(
        responses=[
            SemanticReviewOutput(
                findings=[
                    SemanticFinding(
                        code="weather_outdoor_conflict",
                        message="第 1 天大雨却安排户外活动",
                        severity="hard",
                        item_id="item-free",
                        suggested_fix="改为室内",
                    ),
                    SemanticFinding(
                        code="outdoor_plan_in_heavy_rain",
                        message="第 1 天户外活动与大雨冲突",
                        severity="hard",
                        item_id="item-free",
                        suggested_fix="改为室内场馆",
                    ),
                    SemanticFinding(
                        code="weather_backup_not_actionable",
                        message="第 1 天 weather_backups 是第三方攻略文章",
                        severity="hard",
                        suggested_fix="替换为具体室内场馆",
                    ),
                ]
            )
        ]
    )
    validator = ValidatorAgent(model=model)
    request = TravelRequest(
        request_id="req-validator-dedupe",
        raw_input="杭州一日",
        constraints=Constraints(origin="上海", destinations=["杭州"]),
    )

    report = validator.validate(_itinerary(), request=request)

    weather_errors = [
        issue
        for issue in report.hard_errors
        if issue.code
        in {
            "semantic_weather_outdoor_conflict",
            "semantic_outdoor_plan_in_heavy_rain",
            "semantic_weather_backup_not_actionable",
        }
    ]
    assert [issue.code for issue in weather_errors] == [
        "semantic_weather_outdoor_conflict",
        "semantic_weather_backup_not_actionable",
    ]
