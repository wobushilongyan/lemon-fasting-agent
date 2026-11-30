"""断食方案参数与营养学计算（不属于 LLM 的部分，全部确定性实现）。

核心思路：把能确定性计算的从模型手里拿回来。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..schemas import Profile

# 断食方案：进食窗口小时数 / 每日餐次 / 热量系数（相对 TDEE）
SCHEMES: dict[str, dict] = {
    "16:8": {"window_hours": 8, "meals": 3, "kcal_factor": 0.80, "label": "16:8 轻断食"},
    "18:6": {"window_hours": 6, "meals": 3, "kcal_factor": 0.75, "label": "18:6 进阶断食"},
    "5:2": {"window_hours": 8, "meals": 3, "kcal_factor": 0.72, "label": "5:2 间歇断食"},
    "starter": {"window_hours": 10, "meals": 3, "kcal_factor": 0.85, "label": "轻断食入门"},
}

# 作息 → 早餐/午餐/晚餐起始时间（夜班整体平移 8 小时）
WORK_SHIFT_HOURS: dict[str, int] = {"day_shift": 0, "night_shift": 8, "rotating": 2, "free": 1}

# 过敏/忌口 → 需要排除的食谱标签
ALLERGEN_TAG_MAP: dict[str, list[str]] = {
    "海鲜": ["海鲜"],
    "虾": ["海鲜"],
    "螃蟹": ["海鲜"],
    "鱼": ["海鲜"],
    "花生": ["花生"],
    "蛋": ["蛋"],
    "鸡蛋": ["蛋"],
    "牛奶": ["乳制品"],
    "乳制品": ["乳制品"],
    "大豆": ["大豆"],
    "豆制品": ["大豆"],
    "麸质": ["麸质"],
    "小麦": ["麸质"],
    "辣": ["辣"],
    "内脏": ["内脏"],
}

# 慢性病 → 额外饮食限制（真实项目由营养师维护在库中）
DISEASE_TAG_MAP: dict[str, list[str]] = {
    "高血压": ["辣"],      # 减少重口
    "痛风": ["海鲜", "内脏"],
    "高血脂": ["内脏"],
    "肾病": ["大豆"],
}


@dataclass
class PlanConstraint:
    kcal_target: int
    kcal_min: int
    kcal_max: int
    # blacklist 是给前端/日志看的完整说明；真正过滤用 exclude_tags
    blacklist: set[str] = field(default_factory=set)
    exclude_tags: set[str] = field(default_factory=set)
    vegetarian: bool = False
    meal_windows: dict[int, tuple[int, int]] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


def _bmr(p: Profile) -> float:
    """Mifflin-St Jeor 公式。"""
    s = 5 if p.gender == "male" else -161
    return 10 * p.weight + 6.25 * p.height - 5 * p.age + s


def build_constraint(profile: Profile, scheme: str) -> PlanConstraint:
    cfg = SCHEMES.get(scheme, SCHEMES["16:8"])

    # 1) 热量：TDEE × 方案系数，再按安全下限兜底
    activity = 1.5 if profile.work_type in ("day_shift", "rotating") else 1.4
    tdee = _bmr(profile) * activity
    target = tdee * cfg["kcal_factor"]
    # 减重速度保护：每日热量不低于 BMR 的 1.1 倍，防止过低
    target = max(target, _bmr(profile) * 1.1)
    # 已有慢性病/孕期等人群本身走转人工，这里只做上下限保护
    target = max(1200 if profile.gender == "female" else 1500, min(target, tdee))
    kcal_target = int(round(target / 10) * 10)

    reasons: list[str] = []
    blacklist: set[str] = set()
    exclude: set[str] = set()  # 按食谱标签排除

    # 2) 过敏原 → 排除标签
    for allergen in profile.allergens:
        tags = ALLERGEN_TAG_MAP.get(allergen.strip())
        if tags:
            blacklist.update(tags)
            exclude.update(tags)
            reasons.append(f"过敏原「{allergen}」→ 排除标签 {tags}")
        else:
            reasons.append(f"过敏原「{allergen}」未在标签映射中，记录待人工补充")

    # 3) 忌口偏好 → 排除标签（如『不吃辣』『不吃内脏』）
    for pref in profile.diet_pref:
        key = pref.replace("不吃", "").strip()
        tags = ALLERGEN_TAG_MAP.get(key)
        if tags:
            blacklist.update(tags)
            exclude.update(tags)
            reasons.append(f"忌口「{pref}」→ 排除标签 {tags}")

    # 4) 慢性病 → 额外限制
    for disease in profile.disease_tags:
        tags = DISEASE_TAG_MAP.get(disease.strip())
        if tags:
            blacklist.update(tags)
            exclude.update(tags)
            reasons.append(f"慢性病「{disease}」→ 额外排除 {tags}")

    # 5) 素食 → 排除所有含肉/海鲜/内脏的食谱
    vegetarian = profile.vegetarian or any("素" in p for p in profile.diet_pref)
    if vegetarian:
        meat_tags = {"肉", "海鲜", "内脏"}
        blacklist.update(meat_tags)
        exclude.update(meat_tags)
        reasons.append("素食 → 排除 肉/海鲜/内脏 类食谱")

    # 5) 进食窗口：按作息平移
    shift = WORK_SHIFT_HOURS.get(profile.work_type, 0)
    start = (8 + shift) % 24
    window_hours = cfg["window_hours"]
    # 三餐在进食窗口内均分（1 小时用餐时长），按窗口而非固定 3 小时间隔
    span = max(3.0, window_hours - 1.0)
    step = span / 2
    windows: dict[int, tuple[int, int]] = {}
    for i, meal_type in enumerate((1, 2, 3)):
        h = int(round(start + step * i)) % 24
        windows[meal_type] = (h, (h + 1) % 24)

    # 热量区间允许 ±8% 浮动（天然的分量取整误差）
    return PlanConstraint(
        kcal_target=kcal_target,
        kcal_min=int(kcal_target * 0.92),
        kcal_max=int(kcal_target * 1.08),
        blacklist=set(blacklist),
        exclude_tags=set(exclude),
        vegetarian=vegetarian,
        meal_windows=windows,
        reasons=reasons,
    )


def is_vegetarian_safe(tags: list[str]) -> bool:
    """素食判定：不含任何肉/海鲜/内脏标签。"""
    forbidden = {"肉", "海鲜", "内脏"}
    return not (set(tags) & forbidden)


def format_window(h: int) -> str:
    return f"{h:02d}:00-{(h + 1) % 24:02d}:00"
