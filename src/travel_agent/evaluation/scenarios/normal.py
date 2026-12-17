"""Normal evaluation scenario definitions."""

from __future__ import annotations

from travel_agent.domain.models import TravelRequest
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import ScenarioData
from travel_agent.evaluation.scenarios.common import _hotel, _poi, _train


def scenario_for(task: EvalTask, request: TravelRequest) -> ScenarioData | None:
    """Return the scripted scenario for a normal-category task, if any."""

    dest = request.constraints.destinations[0] if request.constraints.destinations else "目的地"
    origin = request.constraints.origin or "出发地"
    if task.id == "normal-01":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g2", "G2", f"G2 {origin}→{dest}", 553, dest)]],
            poi_responses=[
                [
                    _poi("bj-gugong", "故宫", 60, dest, lng=116.397, lat=39.918,
                         opening_hours="08:30-17:00"),
                    _poi("bj-hutong", "南锣鼓巷", 0, dest, lng=116.403, lat=39.937),
                    _poi("bj-tiantan", "天坛", 34, dest, lng=116.410, lat=39.882),
                ]
            ],
            hotel_responses=[
                [
                    _hotel("bj-qianmen", "前门酒店", 800, dest),
                    _hotel("bj-wangfujing", "王府井客栈", 900, dest),
                ]
            ],
        )
    if task.id == "normal-02":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g7301", "G7301", f"G7301 {origin}→{dest}", 73, dest)]],
            poi_responses=[
                [
                    _poi("hz-xihu", "西湖", 0, dest, lng=120.15, lat=30.25),
                    _poi("hz-lingyin", "灵隐寺", 45, dest, lng=120.10, lat=30.24),
                ]
            ],
            hotel_responses=[
                [
                    _hotel("hz-hubin", "湖滨酒店", 420, dest),
                    _hotel("hz-xihu", "西湖酒店", 480, dest),
                ]
            ],
        )
    if task.id == "normal-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g8501", "G8501", f"G8501 {origin}→{dest}", 154, dest)]],
            poi_responses=[
                [
                    _poi("cd-kuanzhai", "宽窄巷子", 0, dest, lng=104.05, lat=30.66),
                    _poi("cd-wuhouci", "武侯祠", 50, dest, lng=104.04, lat=30.64),
                    _poi("cd-jinli", "锦里", 0, dest, lng=104.04, lat=30.64),
                ]
            ],
            hotel_responses=[[_hotel("cd-chunxi", "春熙路酒店", 600, dest)]],
        )
    if task.id == "normal-04":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-g1901", "G1901", f"G1901 {origin}→{dest}", 229, dest)]],
            poi_responses=[
                [
                    _poi("xa-bingmayong", "兵马俑", 120, dest, lng=109.27, lat=34.38,
                         opening_hours="08:30-17:00"),
                    _poi("xa-chengqiang", "西安城墙", 54, dest, lng=108.94, lat=34.26),
                    _poi("xa-dayanta", "大雁塔", 40, dest, lng=108.96, lat=34.22),
                ]
            ],
            hotel_responses=[[_hotel("xa-zhonglou", "钟楼酒店", 650, dest)]],
        )
    if task.id == "normal-05":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-d6201", "D6201", f"D6201 {origin}→{dest}", 85, dest)]],
            poi_responses=[
                [
                    _poi("xm-gulangyu", "鼓浪屿", 35, dest, lng=118.07, lat=24.45),
                    _poi("xm-huandao", "环岛路", 0, dest, lng=118.12, lat=24.44),
                ]
            ],
            hotel_responses=[[_hotel("xm-haibian", "海边酒店", 480, dest)]],
        )
    return None
