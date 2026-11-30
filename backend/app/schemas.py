"""Pydantic v2 schema：入参校验 + 模型输出结构化校验（对应约束校验节点）。

关键设计：大模型只负责「选菜」，热量由食谱库权威值确定性计算，
因此模型输出的 kcal 一律不可信，schema 里不允许出现。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

WorkType = Literal["day_shift", "night_shift", "rotating", "free"]
MealPlan = Literal["16:8", "18:6", "5:2", "starter"]


# ---------------- 请求侧 ----------------
class Profile(BaseModel):
    """用户健康档案，对应 lemon_user_profile。"""

    age: int = Field(default=30, ge=14, le=80)
    gender: Literal["female", "male"] = "female"
    height: float = Field(..., gt=100, lt=250, description="身高 cm")
    weight: float = Field(..., gt=30, lt=250, description="体重 kg")
    target_weight: float = Field(..., gt=30, lt=250, description="目标体重 kg")
    work_type: WorkType = "day_shift"
    allergens: list[str] = Field(default_factory=list)
    disease_tags: list[str] = Field(default_factory=list)
    diet_pref: list[str] = Field(default_factory=list)
    # 有些用户只吃某一餐或素食，纳入约束避免生成后才发现
    vegetarian: bool = False

    @model_validator(mode="after")
    def _check_target(self) -> "Profile":
        if self.target_weight >= self.weight:
            raise ValueError("目标体重应小于当前体重")
        return self


class GeneratePlanRequest(BaseModel):
    user_id: str
    scheme: MealPlan = "16:8"
    start_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    request_id: str = Field(..., min_length=4, description="幂等号")
    profile: Profile


class AskRequest(BaseModel):
    session_id: str
    user_id: str
    question: str = Field(..., min_length=1, max_length=300)
    stream: bool = False


# ---------------- 模型输出侧（结构化约束） ----------------
class MealItem(BaseModel):
    """模型返回的单餐：只有 recipe_id 与分量，无热量。"""

    meal_type: int = Field(..., ge=1, le=3, description="1早 2午 3晚")
    recipe_id: int
    portion_ratio: float = Field(default=1.0, gt=0.2, le=2.0, description="相对食谱标准分量的倍数")

    @field_validator("meal_type")
    @classmethod
    def _meal_type_known(cls, v: int) -> int:
        if v not in (1, 2, 3):
            raise ValueError("meal_type 只能是 1/2/3")
        return v


class DayPlan(BaseModel):
    day_index: int = Field(..., ge=1, le=7)
    meals: list[MealItem]

    @model_validator(mode="after")
    def _meals_complete(self) -> "DayPlan":
        if len(self.meals) != 3:
            raise ValueError(f"第 {self.day_index} 天餐次数量应为 3，实际 {len(self.meals)}")
        types = sorted(m.meal_type for m in self.meals)
        if types != [1, 2, 3]:
            raise ValueError(f"第 {self.day_index} 天餐次不完整，实际 {types}")
        return self


class PlanDraft(BaseModel):
    """计划骨架 + 七天填充结果，用于 Pydantic 校验节点。"""

    days: list[DayPlan]

    @model_validator(mode="after")
    def _seven_days(self) -> "PlanDraft":
        if len(self.days) != 7:
            raise ValueError(f"天数应为 7，实际 {len(self.days)}")
        if sorted(d.day_index for d in self.days) != list(range(1, 8)):
            raise ValueError("day_index 必须覆盖 1~7 且不重复")
        return self


# ---------------- 返回侧 ----------------
class MealOut(BaseModel):
    meal_type: int
    recipe_name: str
    portion: str
    kcal: int
    eat_window: str
    replacement: bool = False


class DayOut(BaseModel):
    day_index: int
    date: str
    meals: list[MealOut]
    total_kcal: int


class ValidationReport(BaseModel):
    """校验节点的结构化报告：热量区间/黑名单/时间三项检查。"""

    passed: bool
    kcal_target: int
    kcal_actual: int
    errors: list[str] = Field(default_factory=list)
    retries: int = 0
    degraded: bool = False


class PlanResponse(BaseModel):
    code: int = 200
    msg: str = "success"
    plan_no: str
    scheme: str
    total_kcal: int
    days: list[DayOut]
    validation: ValidationReport
    elapsed_ms: int
    # api = 真实模型；rule = 规则兜底；template = 营养师模板降级；cached = 幂等命中
    llm_source: str = "none"


class SourceRef(BaseModel):
    title: str
    parent_id: int


class AnswerResponse(BaseModel):
    code: int = 200
    msg: str = "success"
    blocked: bool = False
    handoff: bool = False
    answer: str = ""
    notice: str = ""
    sources: list[SourceRef] = Field(default_factory=list)
    ticket_id: str | None = None
    rewritten_query: str = ""
    risk_level: int = 0
    stages: list[str] = Field(default_factory=list)
