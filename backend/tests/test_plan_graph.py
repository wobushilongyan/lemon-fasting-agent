"""计划生成链路的验收测试：三条硬约束 + 幂等 + 降级 + 结构。"""
from __future__ import annotations

from app.schemas import Profile
from app.services.nutrition import build_constraint


def _run(container, profile, scheme="16:8", start="2026-12-01", req="req-t1"):
    return container["plan"].run("u-1001", scheme, start, profile, req)


def test_plan_structure(container, complex_profile):
    res = _run(container, complex_profile)
    assert res.code == 200
    assert len(res.days) == 7
    assert [d.day_index for d in res.days] == list(range(1, 8))
    for d in res.days:
        assert [m.meal_type for m in d.meals] == [1, 2, 3]
        assert all(m.kcal > 0 and m.eat_window for m in d.meals)
        assert d.total_kcal == sum(m.kcal for m in d.meals)
    assert res.total_kcal == sum(d.total_kcal for d in res.days)


def test_kcal_within_range(container, complex_profile):
    """约束 1：每日热量落在方案区间内，且不是靠降级蒙对。"""
    res = _run(container, complex_profile)
    c = build_constraint(complex_profile, "16:8")
    for d in res.days:
        assert c.kcal_min <= d.total_kcal <= c.kcal_max, f"第 {d.day_index} 天热量越界: {d.total_kcal}"
    assert res.validation.passed is True
    assert res.validation.degraded is False


def test_allergen_never_appears(container, complex_profile):
    """约束 2：过敏与忌口食材必须一个都不出现（这是可用率治理的核心）。"""
    res = _run(container, complex_profile)
    forbidden_keywords = ["虾", "蟹", "鱼", "海鲜", "花生", "猪肝", "辣"]
    for d in res.days:
        for m in d.meals:
            for kw in forbidden_keywords:
                assert kw not in m.recipe_name, f"出现禁忌菜品：{m.recipe_name}"


def test_time_window_follows_work_type(container):
    """约束 3：夜班用户的早餐不应出现在清晨。"""
    night = Profile(
        age=30, gender="male", height=175, weight=80, target_weight=72, work_type="night_shift"
    )
    day = Profile(age=30, gender="male", height=175, weight=80, target_weight=72, work_type="day_shift")
    night_res = _run(container, night, req="req-night")
    day_res = _run(container, day, req="req-day")
    night_start = int(night_res.days[0].meals[0].eat_window.split(":")[0])
    day_start = int(day_res.days[0].meals[0].eat_window.split(":")[0])
    assert night_start == (day_start + 8) % 24
    assert night_start >= 12, "夜班早餐不应落在上午"


def test_idempotent_by_request_id(container, complex_profile):
    a = _run(container, complex_profile, req="same-req")
    b = _run(container, complex_profile, req="same-req")
    assert a.plan_no == b.plan_no
    assert b.llm_source == "cached"


def test_starter_and_5_2_schemes(container, complex_profile):
    for scheme in ("starter", "5:2", "18:6"):
        res = _run(container, complex_profile, scheme=scheme, req=f"req-{scheme}")
        assert res.scheme == scheme
        assert len(res.days) == 7


def test_vegetarian_has_no_meat(container):
    veg = Profile(
        age=26, gender="female", height=162, weight=60, target_weight=54, vegetarian=True
    )
    res = _run(container, veg, req="req-veg")
    meat = ["鸡胸", "鸡腿", "鸡丁", "鸡丝", "牛肉", "牛腩", "猪肝", "排骨", "肉末", "虾", "鱼"]
    for d in res.days:
        for m in d.meals:
            for kw in meat:
                assert kw not in m.recipe_name, f"素食用户出现荤菜：{m.recipe_name}"


def test_persisted_to_db(container, complex_profile):
    res = _run(container, complex_profile, req="req-db")
    rows = container["store"].load_plan(res.plan_no)
    assert len(rows) == 21  # 7 天 × 3 餐


def test_constraint_blacklist_reason(complex_profile):
    c = build_constraint(complex_profile, "16:8")
    assert {"海鲜", "花生", "辣", "内脏"} <= c.exclude_tags
    assert any("过敏原「海鲜」" in r for r in c.reasons)
