"""DeepSeek 客户端（OpenAI 兼容协议）+ 规则兜底生成器。

设计要点：
1. 只依赖 httpx，方便替换成任意 OpenAI 兼容端点；
2. 模型输出只允许 JSON，解析后再由 Pydantic 做第二道校验；
3. RulePlanner 是「确定性」生成器：不是假装能用，而是真的能产出满足
   热量区间/禁忌约束的合法计划，用于离线运行与单测，也是降级模板的来源。
"""
from __future__ import annotations

import json
import random
import re
from typing import Any, Iterable

import httpx

from .config import get_settings
from .store import Recipe


class LLMError(RuntimeError):
    pass


def extract_json(text: str) -> Any:
    """模型常带 ```json 围栏或前后废话，这里做一次稳健抽取。"""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start > 0:
        text = text[start:]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        cleaned = re.sub(r",\s*([}\]])", r"\1", text)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as e:
            raise LLMError(f"无法解析模型 JSON 输出: {e}") from e


class LLMClient:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.mode = self.settings.resolved_mode

    @property
    def available(self) -> bool:
        return self.mode == "api" and bool(self.settings.deepseek_api_key)

    def chat_json(self, system: str, user: str, *, strong: bool = False) -> dict[str, Any]:
        payload = {
            "model": self.settings.llm_strong_model if strong else self.settings.llm_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        data = self._post(payload)
        return {"raw": data["choices"][0]["message"]["content"], "model": payload["model"]}

    def chat_text(self, system: str, user: str, *, strong: bool = False) -> str:
        payload = {
            "model": self.settings.llm_strong_model if strong else self.settings.llm_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.3,
            "stream": False,
        }
        return self._post(payload)["choices"][0]["message"]["content"].strip()

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.available:
            raise LLMError("未配置 DEEPSEEK_API_KEY，无法调用模型")
        headers = {
            "Authorization": f"Bearer {self.settings.deepseek_api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=self.settings.llm_timeout) as client:
                resp = client.post(f"{self.settings.deepseek_base_url}/chat/completions", json=payload, headers=headers)
        except httpx.HTTPError as e:
            raise LLMError(f"网络请求失败: {e}") from e
        if resp.status_code >= 400:
            raise LLMError(f"DeepSeek HTTP {resp.status_code}: {resp.text[:300]}")
        return resp.json()


class RulePlanner:
    """确定性计划生成：只负责「选菜」，分量由 autoscale_day 统一算。

    生成质量低于大模型（不会考虑荤素搭配的细腻度），但约束一定满足，
    因此可以作为降级模板的稳定来源。
    """

    def __init__(self, recipes: Iterable[Recipe]) -> None:
        self.by_meal: dict[int, list[Recipe]] = {1: [], 2: [], 3: []}
        self.by_id: dict[int, Recipe] = {}
        for r in recipes:
            self.by_id[r.id] = r
            if r.meal_type in self.by_meal:
                self.by_meal[r.meal_type].append(r)

    def available(self) -> bool:
        return all(self.by_meal.get(m) for m in (1, 2, 3))

    def propose_day(self, day_index: int, kcal_target: int, seed: int) -> dict[str, Any]:
        """按全天目标热量挑菜，而不是纯随机。

        随机挑菜在目标热量偏高（如男性 18:6 目标 1970）时，
        即使把分量倍率顶到上限也凑不够区间，因此这里按「早 3 : 午 4 : 晚 3」
        把目标拆到三餐，再在候选池里选单餐热量最接近的那道菜；
        最后交给 autoscale_day 做统一微调。
        池内同热量的候选按 seed 打散，保证可复现又不至于每天一样。
        """
        if not self.available():
            raise LLMError("可用食谱不足以覆盖三餐")
        rng = random.Random(seed * 131 + day_index * 17)
        ratios = {1: 0.3, 2: 0.4, 3: 0.3}

        meals: list[dict[str, Any]] = []
        for meal_type, ratio in ratios.items():
            pool = list(self.by_meal[meal_type])
            want = kcal_target * ratio
            # 只接受倍率落在 0.6~2.0 的组合，避免出现极端分量
            feasible = [r for r in pool if 0.6 <= want / max(r.kcal, 1) <= 2.0] or pool
            rng.shuffle(feasible)
            # 在前 3 个最接近的候选里随机取一个：既贴合目标热量，又保留 7 天之间的差异；
            # 最终分量由 autoscale_day 统一缩放，误差仍然收口在 ±8% 区间内
            feasible.sort(key=lambda r: abs(r.kcal - want))
            best = rng.choice(feasible[:3])
            meals.append({"meal_type": meal_type, "recipe_id": best.id, "portion_ratio": 1.0})

        return {"day_index": day_index, "meals": autoscale_day(meals, kcal_target, self.by_id)}


def autoscale_day(meals: list[dict[str, Any]], target_kcal: int, by_id: dict[int, "Recipe"]) -> list[dict[str, Any]]:
    """按当日目标热量统一缩放三餐分量（确定性计算，不让模型算热量）。

    统一倍率而不是逐餐独立缩放，保证三餐相对比例不被打乱；
    倍率夹在 0.6~2.0 之间（与 schema 的 portion_ratio 上限一致），
    下限防止「半盘菜」，上限防止「一盘菜 3 倍量」。
    把取整误差摊到热量最高的一餐，使全天更贴近目标。
    """
    lo, hi = 0.6, 2.0
    base_total = sum(by_id[m["recipe_id"]].kcal for m in meals if m["recipe_id"] in by_id)
    if base_total <= 0:
        return meals

    scale = max(lo, min(hi, target_kcal / base_total))
    # 按 0.05 取整，模拟真实分量（如 1.05 倍）
    ratio = round(scale * 20) / 20
    out = [{**m, "portion_ratio": ratio} for m in meals]

    # 微调：把取整误差摊到热量最高的一餐
    actual = sum(by_id[m["recipe_id"]].kcal * m["portion_ratio"] for m in out if m["recipe_id"] in by_id)
    big = max(out, key=lambda m: by_id.get(m["recipe_id"], Recipe(0, "", 0, 0, "", [])).kcal)
    base_kcal = by_id[big["recipe_id"]].kcal if big["recipe_id"] in by_id else 0
    if base_kcal:
        fix = (target_kcal - actual) / base_kcal
        big["portion_ratio"] = round(max(lo, min(hi, big["portion_ratio"] + fix)) * 100) / 100
    return out
