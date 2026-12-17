"""Back-edge evaluation scenario definitions."""

from __future__ import annotations

from travel_agent.domain.models import TravelRequest
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import ScenarioData
from travel_agent.evaluation.scenarios.common import _fail_302, _hotel, _poi, _train


def scenario_for(task: EvalTask, request: TravelRequest) -> ScenarioData | None:
    """Return the scripted scenario for a back-edge task, if any."""

    dest = request.constraints.destinations[0] if request.constraints.destinations else "目的地"
    origin = request.constraints.origin or "出发地"
    if task.id == "backedge-01":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7301", "G7301", f"G7301 {origin}→{dest}", 73, dest)]],
            poi_responses=[
                [
                    _poi("hz-xihu", "西湖", 0, dest, lng=120.15, lat=30.25),
                    _poi("hz-lingyin", "灵隐寺", 45, dest, lng=120.10, lat=30.24),
                    _poi("hz-songcheng", "宋城", 300, dest, lng=120.09, lat=30.17),
                ]
            ],
            hotel_responses=[
                [_hotel("hz-lux", "西湖奢华酒店", 1200, dest)],
                [_hotel("hz-eco", "经济型酒店", 500, dest)],
            ],
        )
    if task.id == "backedge-02":
        good = [_train("train-g7001", "G7001", f"G7001 {origin}→{dest}", 134, dest)]
        return ScenarioData(
            destination=dest,
            train_responses=[_fail_302, _fail_302, _fail_302, _fail_302, good, good],
            train_max_retries=1,
            poi_responses=[
                [
                    _poi("nj-zhongshan", "中山陵", 0, dest, lng=118.85, lat=32.06),
                    _poi("nj-fuzimiao", "夫子庙", 0, dest, lng=118.79, lat=32.02),
                    _poi("nj-zongtongfu", "总统府", 35, dest, lng=118.80, lat=32.04),
                ]
            ],
            hotel_responses=[[_hotel("nj-xinjiekou", "新街口酒店", 500, dest)]],
        )
    if task.id == "backedge-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7002", "G7002", f"G7002 {origin}→{dest}", 140, dest)]],
            poi_responses=[
                [
                    _poi("nj-museum", "南京博物院", 0, dest, lng=118.82, lat=32.04,
                         opening_hours="09:00-11:00"),
                    _poi("nj-zongtongfu", "总统府", 35, dest, lng=118.80, lat=32.04,
                         opening_hours="08:30-17:00"),
                    _poi("nj-fuzimiao", "夫子庙", 0, dest, lng=118.79, lat=32.02,
                         opening_hours="09:00-22:00"),
                ],
                [
                    _poi("nj-zhongshanling", "中山陵", 0, dest, lng=118.85, lat=32.06,
                         opening_hours="08:30-17:00"),
                    _poi("nj-liuchao", "六朝博物馆", 0, dest, lng=118.81, lat=32.04,
                         opening_hours="09:00-17:00"),
                ],
            ],
            hotel_responses=[[_hotel("nj-jinling", "金陵酒店", 450, dest)]],
        )
    if task.id == "backedge-04":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g2", "G2", f"G2 {origin}→{dest}", 553, dest)]],
            poi_responses=[
                [
                    _poi("bj-gugong", "故宫", 60, dest, lng=116.397, lat=39.918,
                         opening_hours="08:30-17:00"),
                    _poi("bj-hutong", "胡同", 0, dest, lng=116.403, lat=39.937),
                    _poi("bj-tiantan", "天坛", 34, dest, lng=116.410, lat=39.882),
                ]
            ],
            hotel_responses=[
                [_hotel("bj-lux", "王府井豪华酒店", 5000, dest)],
                [_hotel("bj-budget", "前门经济酒店", 500, dest)],
            ],
        )
    return None
