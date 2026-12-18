"""Tests for the centralized prompt catalog."""

from __future__ import annotations

import pytest

from travel_agent.agents.planner import PlannerAgent
from travel_agent.domain.enums import AgentRole
from travel_agent.domain.models import TravelRequest
from travel_agent.prompts import (
    CLARIFICATION_PROMPTS,
    EVALUATION_PROMPT_VERSION,
    PLANNER_EXTRACT_CONSTRAINTS,
    PLANNER_REPAIR_PROPOSAL,
    PROMPT_VERSION,
    PROMPTS,
    REPAIR_FACT_REACT,
    RESEARCH_GAP_REACT,
    VALIDATOR_SEMANTIC_REVIEW,
    PromptTemplate,
    get_prompt,
)


def test_prompt_registry_exposes_versioned_templates() -> None:
    assert PROMPT_VERSION == "travel-agent-prompts-v5"
    assert EVALUATION_PROMPT_VERSION == "evaluation-prompts-v1"
    assert set(PROMPTS) == {
        "planner.extract_constraints",
        "planner.repair_proposal",
        "planner.repair_react",
        "research.gap_react",
        "validator.semantic_review",
    }
    for name, template in PROMPTS.items():
        assert isinstance(template, PromptTemplate)
        assert template.name == name
        assert template.version == PROMPT_VERSION
        assert template.template.strip()
        assert template.role is not AgentRole.SYSTEM
        assert get_prompt(name) is template
    assert PLANNER_EXTRACT_CONSTRAINTS.role is AgentRole.PLANNER
    assert PLANNER_REPAIR_PROPOSAL.role is AgentRole.PLANNER
    assert REPAIR_FACT_REACT.role is AgentRole.PLANNER
    assert RESEARCH_GAP_REACT.role is AgentRole.RESEARCH
    assert VALIDATOR_SEMANTIC_REVIEW.role is AgentRole.VALIDATOR


def test_prompt_templates_are_role_scoped_and_render_parameters() -> None:
    extraction = PLANNER_EXTRACT_CONSTRAINTS.render(text="上海去杭州")
    assert "Planner Agent" in extraction
    assert "不要擅自补默认值" in extraction
    assert "只填城市/地区级名称，不要填景点、酒店或车站" in extraction
    assert "不要泛化成“景点”" in extraction
    assert "宁可留空" in extraction
    assert "用户请求: 上海去杭州" in extraction

    review = VALIDATOR_SEMANTIC_REVIEW.render(
        itinerary='{"trip_id":"trip-1"}',
        request="无",
        evidence="天气预报: 2026-12-20 晴",
    )
    assert "Validator Agent" in review
    assert "不修改行程、预算或证据" in review
    assert "由确定性校验器最终判定" in review
    assert "第三方攻略网页/文章" in review
    assert "最低价房型起价" in review
    assert "非雨天" in review
    assert "提醒/待确认一致性" in review
    assert "【严重级别校准】" in review
    assert "交通偏好与车站一致性" in review
    assert '行程: {"trip_id":"trip-1"}' in review
    assert "用户请求: 无" in review
    assert "证据摘要: 天气预报: 2026-12-20 晴" in review

    research_prompt = RESEARCH_GAP_REACT.render(
        goal="补齐天气",
        request="{}",
        task="杭州",
        gaps="[]",
        candidates="无",
        evidence="无",
        observations="无",
        tools="[]",
        remaining_steps=2,
        remaining_tool_calls=3,
    )
    assert "受控 ReAct" in research_prompt
    assert "只读工具" in research_prompt
    assert "【任务约束（目的地/日期/人数/兴趣/预算/交通）】{}" in research_prompt
    assert "优先顺序" in research_prompt
    assert "景点与酒店联合检索" in research_prompt
    assert "景点和酒店放在一起考虑" in research_prompt
    assert "搜索结果的信息可以多一点" in research_prompt
    assert "让规划阶段筛选" in research_prompt
    assert "Tavily/网页搜索工具" in research_prompt
    assert "景点介绍/攻略" in research_prompt
    assert "不能作为天气备选" in research_prompt
    assert "优先找景点附近且合适的酒店" in research_prompt
    assert "每轮只选择一个工具" in research_prompt
    assert "最多换一个参数或备用工具重试一次" in research_prompt
    assert "第三方攻略网页/文章不能作为 weather_backups" in research_prompt

    repair_prompt = PLANNER_REPAIR_PROPOSAL.render(
        request="{}",
        itinerary="{}",
        validation="{}",
        feedback="无",
        candidates="amap:P1 | attraction | 博物馆",
        evidence="ev-1 | poi | 博物馆",
    )
    assert "Repair Agent" in repair_prompt
    assert "candidate_ref" in repair_prompt
    assert "【规划阶段注意事项（提出任何操作时都要同时考虑）】" in repair_prompt
    assert "景点与酒店联动" in repair_prompt
    assert "景点和酒店可以放在一起统筹考虑" in repair_prompt
    assert "优先寻找景点附近且合适的酒店" in repair_prompt
    assert "候选列表和证据摘要会提供较多搜索结果字段" in repair_prompt
    assert "不要只看最低价或单一字段" in repair_prompt
    assert "到站后到首个活动" in repair_prompt
    assert "退房与行李寄存" in repair_prompt
    assert "非雨天不要强行添加天气备选" in repair_prompt
    assert "【修复总原则】" in repair_prompt
    assert "【按问题类型的修复规则】" in repair_prompt
    assert "不能与当天或全行程已有主行程项重复" in repair_prompt
    assert "不要写修复过程" in repair_prompt
    assert "第三方攻略网页/文章不是有效天气备选" in repair_prompt
    assert "最低价房型起价" in repair_prompt

    fact_prompt = REPAIR_FACT_REACT.render(
        goal="补齐事实",
        itinerary="{}",
        gaps="[]",
        candidates="无",
        evidence="无",
        observations="无",
        tools="[]",
        remaining_steps=2,
        remaining_tool_calls=3,
    )
    assert "Repair Agent" in fact_prompt
    assert "只读补查" in fact_prompt
    assert "【事实补查决策规则】" in fact_prompt
    assert "景点和酒店可放在一起协同补查" in fact_prompt
    assert "保留多个候选和完整字段" in fact_prompt
    assert "不直接修改行程或预算" in fact_prompt
    assert "第三方攻略网页/文章不能作为 weather_backups" in fact_prompt

    with pytest.raises(ValueError, match="planner.extract_constraints"):
        PLANNER_EXTRACT_CONSTRAINTS.render()
    with pytest.raises(KeyError, match="unknown prompt"):
        get_prompt("missing")


def test_clarification_prompts_cover_expected_fields() -> None:
    assert set(CLARIFICATION_PROMPTS) == {
        "origin",
        "destinations",
        "date_range",
        "travelers",
        "budget_range",
        "intercity_transport",
        "local_transport",
        "trip_days",
        "pace",
        "interests",
    }
    question_ids = [item.question_id for item in CLARIFICATION_PROMPTS.values()]
    assert len(question_ids) == len(set(question_ids))
    for field, definition in CLARIFICATION_PROMPTS.items():
        assert definition.field == field
        assert definition.question_id.startswith("q-")
        assert definition.prompt.strip()
        assert all(option.strip() for option in definition.options)


def test_planner_clarification_uses_central_catalog() -> None:
    planner = PlannerAgent()
    result = planner.clarify(TravelRequest(request_id="req-prompts", raw_input="出行计划"))
    questions = {question.field: question for question in result.clarification_questions}
    assert questions
    for field, question in questions.items():
        definition = CLARIFICATION_PROMPTS[field]
        assert question.prompt == definition.prompt
        assert question.question_id == definition.question_id
        assert question.options == list(definition.options)
