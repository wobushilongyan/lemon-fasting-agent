"""智能计划生成链路（LangGraph 状态机）。

计划生成工作流：

    START → load_profile → build_constraint → retrieve_recipe
         → generate_plan ⇄ validate（条件边，失败回环，≤2 次）
         → (超过 2 次) nutritionist_template → persist → END

三条硬约束（业务上必须满足）：
    1. 每餐热量之和落在方案区间；
    2. 不出现过敏/忌口食材（在过滤层排除，模型根本拿不到）；
    3. 进食时间贴合用户作息（按作息平移进食窗口）。
"""
from __future__ import annotations

import hashlib
import json
import operator
import time
import uuid
from datetime import date, timedelta
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from ..config import get_settings
from ..llm import LLMClient, LLMError, RulePlanner, autoscale_day, extract_json
from ..schemas import PlanDraft, PlanResponse, Profile
from ..services.nutrition import PlanConstraint, build_constraint, format_window, is_vegetarian_safe
from ..store import KbRepo, RecipeRepo, Store

MEAL_LABEL = {1: "早餐", 2: "午餐", 3: "晚餐"}


class PlanState(TypedDict, total=False):
    # 输入
    user_id: str
    scheme: str
    start_date: str
    request_id: str
    profile: Profile

    # 节点间流转
    constraint: PlanConstraint
    candidates: list[dict[str, Any]]   # 已过滤黑名单的候选食谱
    candidate_ids: set[int]            # 校验用：哪些 id 是合法的
    draft: list[dict[str, Any]]        # 当前生成结果（可能未通过校验）
    errors: Annotated[list[str], operator.add]
    last_errors: list[str]             # 上一轮错误，供 Prompt 回填
    retries: int
    degraded: bool
    validation: dict[str, Any]
    llm_source: str                    # api / rule / template

    # 输出
    plan_no: str
    response: PlanResponse
    elapsed_started: float
    elapsed_ms: int


SYSTEM_PROMPT = """你是「柠檬轻断食」的 AI 营养师，负责从"候选食谱"中为 7 天选餐。
硬性规则：
1. 只能使用 candidates 里出现过的 recipe_id，严禁编造不存在的 ID；
2. 每天必须且只能有 早餐(1)/午餐(2)/晚餐(3) 各一餐；
3. 你只负责"选菜"，不要输出任何热量数值，热量由系统按食谱库权威值计算；
4. 候选清单已按过敏与忌口过滤，你不需要再判断，也不能越过清单选别的菜；
5. 只输出 JSON，不要任何解释文字。

输出格式（7 个 day，每天 3 个 meal）：
{"days":[{"day_index":1,"meals":[{"meal_type":1,"recipe_id":3,"portion_ratio":1.0}, ...]}, ...]}
portion_ratio 在 0.8~1.2 之间微调，用来让全天热量贴近目标值。
"""


class PlanGraph:
    def __init__(self, recipes: RecipeRepo, kb: KbRepo, store: Store) -> None:
        self.recipes = recipes
        self.kb = kb
        self.store = store
        self.llm = LLMClient()
        self.settings = get_settings()
        self.by_id = {r.id: r for r in recipes.all()}
        self.graph = self._build()

    # ---------------- 构图 ----------------
    def _build(self):
        g = StateGraph(PlanState)
        g.add_node("load_profile", self.load_profile)
        g.add_node("build_constraint", self.build_constraint)
        g.add_node("retrieve_recipe", self.retrieve_recipe)
        g.add_node("generate_plan", self.generate_plan)
        g.add_node("validate", self.validate)
        g.add_node("nutritionist_template", self.nutritionist_template)
        g.add_node("persist", self.persist)

        g.add_edge(START, "load_profile")
        g.add_edge("load_profile", "build_constraint")
        g.add_edge("build_constraint", "retrieve_recipe")
        g.add_edge("retrieve_recipe", "generate_plan")
        g.add_edge("generate_plan", "validate")
        g.add_conditional_edges(
            "validate",
            self._route_after_validate,
            {"retry": "generate_plan", "degrade": "nutritionist_template", "pass": "persist"},
        )
        g.add_edge("nutritionist_template", "persist")
        g.add_edge("persist", END)
        return g.compile()

    # ---------------- 节点 ----------------
    def load_profile(self, state: PlanState) -> dict[str, Any]:
        errors: list[str] = []
        p = state["profile"]
        if p.height <= 0 or p.weight <= 0 or p.target_weight <= 0:
            errors.append("档案不完整：身高/体重/目标体重不能为空")
        return {"errors": errors, "last_errors": [], "retries": 0, "degraded": False, "llm_source": "none"}

    def build_constraint(self, state: PlanState) -> dict[str, Any]:
        # 档案错误已由 load_profile 记录，这里只做参数展开
        return {"constraint": build_constraint(state["profile"], state["scheme"])}

    def retrieve_recipe(self, state: PlanState) -> dict[str, Any]:
        """候选食谱召回 + 黑名单硬过滤。

        线上是 bge-m3 双向量 → Milvus + ES → RRF → reranker；
        本实现把召回换成「按禁忌标签硬过滤 + 按餐次分桶」，
        但过滤发生在模型之前这一点保持一致：模型看不到禁忌菜品。
        """
        c: PlanConstraint = state["constraint"]
        pool = [r for r in self.recipes.all() if not (set(r.tags) & c.exclude_tags)]
        if c.vegetarian:
            # 标签缺失兜底，再补一层语义判定
            pool = [r for r in pool if is_vegetarian_safe(r.tags)]

        candidates = [
            {"id": r.id, "name": r.name, "meal_type": r.meal_type, "portion": r.portion}
            for r in sorted(pool, key=lambda x: (x.meal_type, x.id))
        ]
        errors: list[str] = []
        for mt, label in MEAL_LABEL.items():
            if not any(cd["meal_type"] == mt for cd in candidates):
                errors.append(f"{label}无可用食谱：禁忌条件过严，请调整档案或在食谱库补充")

        return {"candidates": candidates, "candidate_ids": {r.id for r in pool}, "errors": errors}

    def generate_plan(self, state: PlanState) -> dict[str, Any]:
        """生成七天计划。复杂档案升级到强模型；API 失败则降级规则生成。"""
        c: PlanConstraint = state["constraint"]
        if not state.get("candidates") or state.get("errors"):
            return {"draft": [], "llm_source": "none"}

        p = state["profile"]
        complex_profile = (
            len(p.allergens) + len(p.diet_pref) >= 2 or p.work_type == "night_shift" or bool(p.disease_tags)
        )

        if self.llm.available:
            try:
                draft, errors = self._generate_with_llm(state, c, strong=complex_profile)
                return {"draft": draft, "errors": errors, "last_errors": errors, "llm_source": "api"}
            except (LLMError, ValueError, KeyError, IndexError) as e:
                # 模型不可用不阻断链路，记录原因后走规则生成
                msg = f"模型调用/解析失败：{e}"
                draft = self._generate_with_rules(state, c)
                return {"draft": draft, "errors": [msg], "last_errors": [], "llm_source": "rule"}

        return {"draft": self._generate_with_rules(state, c), "llm_source": "rule"}

    def _generate_with_llm(self, state: PlanState, c: PlanConstraint, *, strong: bool) -> tuple[list[dict], list[str]]:
        p = state["profile"]
        # 候选太多会撑爆 prompt：每个餐次只给 7 个（够模型选，又不至于失控）
        trimmed: dict[int, list[dict]] = {1: [], 2: [], 3: []}
        for cd in state["candidates"]:
            if len(trimmed[cd["meal_type"]]) < 7:
                trimmed[cd["meal_type"]].append(cd)

        window_desc = "，".join(
            f"{MEAL_LABEL[mt]} {format_window(c.meal_windows[mt][0])}" for mt in (1, 2, 3)
        )
        errors_block = ""
        if state.get("last_errors"):
            errors_block = (
                "\n上一轮校验失败原因（这次必须避免）：\n- "
                + "\n- ".join(state["last_errors"])
                + "\n"
            )

        user_prompt = f"""用户档案：
- 性别/年龄：{p.gender} / {p.age} 岁
- 身高体重：{p.height}cm / {p.weight}kg，目标 {p.target_weight}kg
- 作息：{p.work_type}；过敏：{p.allergens or "无"}；忌口：{p.diet_pref or "无"}；慢性病：{p.disease_tags or "无"}
- 目标每日热量：{c.kcal_target} kcal（允许区间 {c.kcal_min}~{c.kcal_max}）
- 就餐时间：{window_desc}

候选食谱：
{json.dumps(trimmed, ensure_ascii=False, indent=1)}
{errors_block}
请输出 7 天三餐 JSON。"""

        resp = self.llm.chat_json(SYSTEM_PROMPT, user_prompt, strong=strong)
        draft_model = PlanDraft.model_validate(extract_json(resp["raw"]))  # 第一道 schema 校验
        draft = [d.model_dump() for d in draft_model.days]
        # 模型只选菜；分量由系统按权威热量确定性缩放，保证全天热量贴住目标
        for day in draft:
            day["meals"] = autoscale_day(day["meals"], c.kcal_target, self.by_id)
        return draft, self._check_draft(draft, c)

    def _generate_with_rules(self, state: PlanState, c: PlanConstraint) -> list[dict]:
        by_id = self.by_id
        pool = [by_id[cd["id"]] for cd in state["candidates"]]
        planner = RulePlanner(pool)
        seed = self._stable_seed(state)
        return [planner.propose_day(d, c.kcal_target, seed) for d in range(1, self.settings.plan_days + 1)]

    @staticmethod
    def _stable_seed(state: PlanState) -> int:
        """用 md5 代替 hash()：Python 的 str hash 每个进程都变，会导致结果不可复现。"""
        raw = f"{state['user_id']}-{state['scheme']}-{state['start_date']}"
        return int(hashlib.md5(raw.encode()).hexdigest()[:8], 16)

    def _check_draft(self, draft: list[dict], c: PlanConstraint) -> list[str]:
        """确定性复算：热量、禁忌、餐次错配。返回错误列表（空 = 通过）。"""
        errors: list[str] = []
        try:
            draft_model = PlanDraft.model_validate({"days": draft})
        except Exception as e:  # pydantic.ValidationError
            return [f"结构校验失败：{e}"]

        for day in draft_model.days:
            total = 0
            for meal in day.meals:
                recipe = self.by_id.get(meal.recipe_id)
                if recipe is None:
                    errors.append(f"第 {day.day_index} 天出现不存在的 recipe_id={meal.recipe_id}")
                    continue
                if recipe.meal_type != meal.meal_type:
                    errors.append(
                        f"第 {day.day_index} 天{MEAL_LABEL[meal.meal_type]}误用了"
                        f"{MEAL_LABEL.get(recipe.meal_type, '?')}菜品「{recipe.name}」"
                    )
                if set(recipe.tags) & c.exclude_tags:
                    errors.append(f"第 {day.day_index} 天出现禁忌菜品「{recipe.name}」（标签 {recipe.tags}）")
                total += int(round(recipe.kcal * meal.portion_ratio))
            if not (c.kcal_min <= total <= c.kcal_max):
                errors.append(f"第 {day.day_index} 天总热量 {total} kcal 不在 {c.kcal_min}~{c.kcal_max} 区间内")
        return errors

    def validate(self, state: PlanState) -> dict[str, Any]:
        c: PlanConstraint = state["constraint"]
        draft = state.get("draft") or []
        errors = list(state.get("errors") or [])

        if not draft:
            report = {
                "passed": False,
                "kcal_target": c.kcal_target,
                "kcal_actual": 0,
                "errors": errors or ["没有可用的计划草稿"],
                "retries": state.get("retries", 0),
                "degraded": False,
            }
            return {"validation": report, "retries": state.get("retries", 0) + 1}

        struct_errors = self._check_draft(draft, c)
        day_avg = 0
        if not struct_errors:
            day_avg = int(round(sum(
                sum(int(round(self.by_id[m["recipe_id"]].kcal * m["portion_ratio"])) for m in day["meals"])
                for day in draft
            ) / len(draft)))

        # 只有「本轮结构性错误」才影响结论；模型调用失败但结果合法时不判失败
        passed = not struct_errors
        all_errors = struct_errors if struct_errors else []
        report = {
            "passed": passed,
            "kcal_target": c.kcal_target,
            "kcal_actual": day_avg,
            "errors": all_errors,
            "retries": state.get("retries", 0),
            "degraded": False,
        }
        return {
            "validation": report,
            "errors": all_errors,
            "last_errors": all_errors,
            "retries": state.get("retries", 0) + 1,
        }

    def _route_after_validate(self, state: PlanState) -> str:
        report = state.get("validation") or {}
        if report.get("passed"):
            return "pass"
        # validate 已把 retries +1；这里判断「还剩多少重试机会」
        if state.get("retries", 0) <= self.settings.max_retry:
            return "retry"
        return "degrade"

    def nutritionist_template(self, state: PlanState) -> dict[str, Any]:
        """两次仍不通过 → 降级为营养师预设模板，保证用户一定拿得到结果。"""
        c: PlanConstraint = state["constraint"]
        by_id = self.by_id
        pool = [by_id[cd["id"]] for cd in state["candidates"]]
        planner = RulePlanner(pool)
        # 模板用固定种子：稳定、可复现、便于营养师复核
        draft = [planner.propose_day(d, c.kcal_target, 7777) for d in range(1, self.settings.plan_days + 1)]
        report = dict(state.get("validation") or {})
        report.update({"passed": True, "degraded": True})
        errors = list(state.get("errors") or [])
        if not report.get("errors"):
            report["errors"] = errors or ["自动生成多次未通过校验，已降级为营养师模板"]
        return {"draft": draft, "degraded": True, "llm_source": "template", "validation": report}

    def persist(self, state: PlanState) -> dict[str, Any]:
        started = state.get("elapsed_started") or time.time()
        c: PlanConstraint = state["constraint"]
        start_date = state["start_date"]
        plan_no = "PL" + uuid.uuid4().hex[:12].upper()

        days_out: list[dict[str, Any]] = []
        days_db: list[dict[str, Any]] = []
        for d in state["draft"]:
            d_date = (date.fromisoformat(start_date) + timedelta(days=int(d["day_index"]) - 1)).isoformat()
            meals_out: list[dict[str, Any]] = []
            total = 0
            for meal in d["meals"]:
                recipe = self.by_id[meal["recipe_id"]]
                kcal = int(round(recipe.kcal * meal["portion_ratio"]))
                portion = recipe.portion
                if abs(meal["portion_ratio"] - 1.0) > 0.05:
                    portion = f"{recipe.portion}（约 {meal['portion_ratio']:.2f} 倍）"
                window_start = c.meal_windows[meal["meal_type"]][0]
                eat_window = format_window(window_start)
                meals_out.append(
                    {
                        "meal_type": meal["meal_type"],
                        "recipe_name": recipe.name,
                        "portion": portion,
                        "kcal": kcal,
                        "eat_window": eat_window,
                    }
                )
                days_db.append(
                    {
                        "day_index": d["day_index"],
                        "meal_type": meal["meal_type"],
                        "recipe_id": recipe.id,
                        "portion": portion,
                        "kcal": kcal,
                        "eat_window": eat_window,
                    }
                )
                total += kcal
            meals_out.sort(key=lambda m: m["meal_type"])
            days_out.append({"day_index": d["day_index"], "date": d_date, "meals": meals_out, "total_kcal": total})

        response = PlanResponse(
            plan_no=plan_no,
            scheme=state["scheme"],
            total_kcal=sum(x["total_kcal"] for x in days_out),
            days=days_out,
            validation=state.get("validation") or {},
            elapsed_ms=int((time.time() - started) * 1000),
            llm_source=state.get("llm_source", "none"),
        )
        self.store.save_plan(
            plan_no=plan_no,
            user_id=state["user_id"],
            scheme=state["scheme"],
            start_date=start_date,
            details=days_db,
            degraded=bool(state.get("degraded")),
            request_id=state["request_id"],
        )
        return {"plan_no": plan_no, "response": response}

    # ---------------- 对外 ----------------
    def run(self, user_id: str, scheme: str, start_date: str, profile: Profile, request_id: str) -> PlanResponse:
        # 幂等：同一 request_id 直接返回已有计划，不重复生成
        existing = self.store.find_plan_by_request(request_id)
        if existing:
            return self._load_existing(existing)

        started = time.time()
        result = self.graph.invoke(
            {
                "user_id": user_id,
                "scheme": scheme,
                "start_date": start_date,
                "request_id": request_id,
                "profile": profile,
                "elapsed_started": started,
            }
        )
        return result["response"]

    def _load_existing(self, plan_no: str) -> PlanResponse:
        rows = self.store.load_plan(plan_no)
        days: dict[int, dict[str, Any]] = {}
        main = self.store.get_plan_main(plan_no)
        for r in rows:
            day = days.setdefault(r["day_index"], {"day_index": r["day_index"], "meals": [], "total_kcal": 0})
            day["meals"].append(
                {
                    "meal_type": r["meal_type"],
                    "recipe_name": self.by_id[r["recipe_id"]].name if r["recipe_id"] in self.by_id else "已下架菜品",
                    "portion": r["portion"],
                    "kcal": r["kcal"],
                    "eat_window": r["eat_window"],
                }
            )
            day["total_kcal"] += r["kcal"]
            day["date"] = (
                date.fromisoformat(main["start_date"]) + timedelta(days=r["day_index"] - 1)
            ).isoformat()
        return PlanResponse(
            plan_no=plan_no,
            scheme=main["scheme"],
            total_kcal=main["total_kcal"],
            days=[days[k] for k in sorted(days)],
            validation={
                "passed": True,
                "kcal_target": 0,
                "kcal_actual": 0,
                "errors": [],
                "retries": 0,
                "degraded": bool(main["degraded"]),
            },
            elapsed_ms=0,
            llm_source="cached",
        )
