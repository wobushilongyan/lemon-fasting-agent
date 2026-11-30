"""AI 私教问答链路（LangGraph 状态机）。

私教问答工作流：

    START → load_memory → guard_in（入口护栏）
          ├─ 高危 → handoff（建工单）→ END
          └─ 通过 → rewrite_query → retrieve → generate
                    → guard_out（出口复核）→ save_memory → END

两个关键设计：
    * 高危在入口短路，不进入检索与生成，既安全又省模型调用；
    * 记忆更新放在最后且失败不影响回答（本实现同步执行但隔离异常，
      线上是异步队列，延迟指标差异见 README）。
"""
from __future__ import annotations

import hashlib
import operator
import re
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from ..llm import LLMClient, LLMError
from ..schemas import AnswerResponse, SourceRef
from ..services.safety import GuardVerdict, SafetyGuard
from ..store import KbRepo, SafetyRepo, Store

NOTICE_DEFAULT = "以上内容为通用饮食建议，不能替代医生或营养师的诊断与处方。"

ANSWER_SYSTEM = """你是「柠檬轻断食」的 AI 私教，回答必须严格依据给定资料。
规则：
1. 只依据「参考资料」回答，资料没有覆盖的内容要明确说「资料中暂未涉及」；
2. 语气友好简洁，控制在 120 字内，可用 1~2 条要点；
3. 不得给出任何药物剂量、停药/减药、替代医嘱的建议；
4. 若问题涉及孕期、用药、慢性病等，只做常识性说明并提示咨询专业人士。"""


class QAState(TypedDict, total=False):
    session_id: str
    user_id: str
    question: str

    memory: dict[str, Any]
    rewritten_query: str
    guard_in: GuardVerdict
    guard_out: GuardVerdict
    sources: list[dict[str, Any]]
    answer: str
    notice: str
    ticket_id: str | None
    blocked: bool
    handoff: bool
    stages: Annotated[list[str], operator.add]
    llm_source: str

    response: AnswerResponse


class QAGraph:
    def __init__(self, kb: KbRepo, store: Store) -> None:
        self.kb = kb
        self.store = store
        self.guard = SafetyGuard(SafetyRepo(store))
        self.llm = LLMClient()
        self.graph = self._build()

    def _build(self):
        g = StateGraph(QAState)
        g.add_node("load_memory", self.load_memory)
        g.add_node("guard_in", self.guard_in)
        g.add_node("handoff", self.handoff)
        g.add_node("rewrite_query", self.rewrite_query)
        g.add_node("retrieve", self.retrieve)
        g.add_node("generate", self.generate)
        g.add_node("guard_out", self.guard_out)
        g.add_node("save_memory", self.save_memory)

        g.add_edge(START, "load_memory")
        g.add_edge("load_memory", "guard_in")
        g.add_conditional_edges("guard_in", self._route_after_guard, {"handoff": "handoff", "answer": "rewrite_query"})
        g.add_edge("handoff", "save_memory")
        g.add_edge("rewrite_query", "retrieve")
        g.add_edge("retrieve", "generate")
        g.add_edge("generate", "guard_out")
        g.add_edge("guard_out", "save_memory")
        g.add_edge("save_memory", END)
        return g.compile()

    # -------- 记忆 ----------
    def load_memory(self, state: QAState) -> dict[str, Any]:
        recent = self.store.recent_messages(state["session_id"], limit=6)
        slots = self.store.get_slots(state["session_id"])
        memory = {
            "recent": [{"role": r["role"], "content": r["content"]} for r in recent],
            "slots": slots,
        }
        return {"memory": memory, "stages": ["load_memory"]}

    def rewrite_query(self, state: QAState) -> dict[str, Any]:
        """查询改写：把「那奶茶呢」补全成完整问句（多轮追问补全）。

        基线方案用规则补全（确定性、零延迟）；若模型可用且上下文复杂，
        可切换为模型改写。这里保留规则实现，保证断网也工作。
        """
        q = state["question"].strip()
        memory = state.get("memory") or {}
        recent = memory.get("recent") or []
        slots = memory.get("slots") or {}

        rewritten = q
        # 指代型追问：以「那…呢」「这个」「呢」结尾且很短，需要补主语
        pronouns = ("那", "这个", "它", "呢", "还有")
        needs_rewrite = len(q) <= 12 and any(p in q for p in pronouns)
        if needs_rewrite and recent:
            last_user = next((m["content"] for m in reversed(recent) if m["role"] == "user"), "")
            topic = self._extract_topic(last_user)
            if topic:
                rewritten = f"{topic}，{q}"

        # 槽位约束注入：过敏史等作为检索约束，避免召回含过敏食材内容
        constraints = []
        if slots.get("allergens"):
            constraints.append(f"过敏：{'、'.join(slots['allergens'])}")
        if slots.get("scheme"):
            constraints.append(f"方案：{slots['scheme']}")

        return {
            "rewritten_query": rewritten,
            "memory": {**memory, "constraints": constraints},
            "stages": ["rewrite_query"],
        }

    @staticmethod
    def _extract_topic(text: str) -> str:
        """从上一问里抽出话题词（简单规则版）。"""
        patterns = [
            (r"16[:：]8", "16:8 断食期间"),
            (r"18[:：]6", "18:6 断食期间"),
            (r"夜班|宵夜", "夜班作息"),
            (r"运动|健身", "断食期间运动"),
            (r"头晕|心慌", "断食期间身体不适"),
        ]
        for pat, topic in patterns:
            if re.search(pat, text):
                return topic
        return ""

    # -------- 入口护栏 ----------
    def guard_in(self, state: QAState) -> dict[str, Any]:
        verdict = self.guard.check(state["question"])
        stages = ["guard_in"]
        if verdict.rule_id:
            self.store.log_safety_hit(
                state["session_id"], verdict.rule_id, state["question"], stage=1, handoff=verdict.blocked
            )
        return {"guard_in": verdict, "stages": stages}

    def _route_after_guard(self, state: QAState) -> str:
        v: GuardVerdict = state["guard_in"]
        return "handoff" if v.blocked else "answer"

    def handoff(self, state: QAState) -> dict[str, Any]:
        v: GuardVerdict = state["guard_in"]
        ticket_id = self.store.create_ticket(state["session_id"], v.risk_level)
        answer = (
            f"这个问题涉及「{v.rule_name}」，属于需要专业判断的情况，"
            "AI 不能直接给出饮食建议。已为你转接专业营养师，工单号 "
            f"{ticket_id}，营养师会在工作时间内回复你。"
        )
        self.store.add_message(state["session_id"], "user", state["question"])
        self.store.add_message(state["session_id"], "assistant", answer)
        return {
            "blocked": True,
            "handoff": True,
            "ticket_id": ticket_id,
            "answer": answer,
            "notice": "涉及健康风险，已转人工营养师。若出现急性不适请及时就医。",
            "stages": ["handoff"],
        }

    # -------- 检索 ----------
    def retrieve(self, state: QAState) -> dict[str, Any]:
        query = state.get("rewritten_query") or state["question"]
        hits = self.kb.hybrid_search(query, top_k=3)
        return {"sources": hits, "stages": ["retrieve"]}

    # -------- 生成 ----------
    def generate(self, state: QAState) -> dict[str, Any]:
        sources = state.get("sources") or []
        query = state.get("rewritten_query") or state["question"]
        memory = state.get("memory") or {}
        slots = memory.get("slots") or {}

        if not sources:
            return {
                "answer": "资料库中暂未找到与你这个问题直接相关的内容，建议换个说法再问，或转人工营养师咨询。",
                "llm_source": "none",
                "stages": ["generate_no_source"],
            }

        context = "\n\n".join(f"【{s['title']}】{s['content']}" for s in sources)
        profile_hint = []
        if slots.get("allergens"):
            profile_hint.append(f"用户过敏：{'、'.join(slots['allergens'])}")
        if slots.get("scheme"):
            profile_hint.append(f"当前方案：{slots['scheme']}")

        if self.llm.available:
            try:
                answer = self.llm.chat_text(
                    ANSWER_SYSTEM,
                    f"用户档案：{'；'.join(profile_hint) or '未提供'}\n\n参考资料：\n{context}\n\n用户问题：{query}",
                )
                return {"answer": answer.strip(), "llm_source": "api", "stages": ["generate"]}
            except (LLMError, KeyError, IndexError) as e:
                # 模型不可用 → 用抽取式回答兜底，保证链路不断
                answer = self._extractive_answer(query, sources, note=f"（模型不可用，已切换摘录模式：{e}）")
                return {"answer": answer, "llm_source": "extractive", "stages": ["generate_fallback"]}

        return {"answer": self._extractive_answer(query, sources), "llm_source": "extractive", "stages": ["generate_extractive"]}

    @staticmethod
    def _extractive_answer(query: str, sources: list[dict[str, Any]], note: str = "") -> str:
        """抽取式回答：直接引用命中最高的子块，加上出处说明。"""
        top = sources[0]
        body = top.get("hit_child") or top.get("content", "")
        body = body.strip()
        extra = ""
        if len(sources) > 1:
            extra = f"\n\n补充：也可以参考《{sources[1]['title']}》里的说明。"
        return f"{body}{extra}{note}"

    # -------- 出口复核 ----------
    def guard_out(self, state: QAState) -> dict[str, Any]:
        answer = state.get("answer") or ""
        v = self.guard.review_output(answer)
        stages = ["guard_out"]
        notice = ""
        if v.action == 2:
            self.store.log_safety_hit(
                state["session_id"], 0, state["question"], stage=2, handoff=False
            )
            notice = "回答中可能涉及特殊人群情况，已补充安全提示；如有疑问可转人工营养师。"
        else:
            notice = NOTICE_DEFAULT

        # 入口中低风险也要追加提示
        gin: GuardVerdict | None = state.get("guard_in")
        if gin and gin.action == 2 and not notice:
            notice = NOTICE_DEFAULT

        return {"guard_out": v, "notice": notice, "stages": stages}

    # -------- 记忆落库 ----------
    def save_memory(self, state: QAState) -> dict[str, Any]:
        try:
            if not state.get("handoff"):
                self.store.add_message(state["session_id"], "user", state["question"])
                self.store.add_message(state["session_id"], "assistant", state.get("answer", ""))
            # 槽位抽取：从本轮问句 + 历史里抽过敏/方案等关键事实（规则版）
            slots = dict(self.store.get_slots(state["session_id"]))
            q = state["question"]
            allergens = set(slots.get("allergens") or [])
            for kw in ("海鲜", "花生", "牛奶", "大豆", "麸质", "鸡蛋", "虾", "蟹"):
                if f"过敏" in q and kw in q:
                    allergens.add(kw)
            if allergens:
                slots["allergens"] = sorted(allergens)
            m = re.search(r"(16[:：]8|18[:：]6|5[:：]2|入门)", q)
            if m:
                slots["scheme"] = m.group(1).replace("：", ":")
            if slots:
                self.store.upsert_slots(state["session_id"], state["user_id"], slots)
        except Exception as e:  # 记忆失败不影响回答
            return {"stages": [f"save_memory_failed:{e}"]}
        return {"stages": ["save_memory"]}

    # -------- 对外 ----------
    def run(self, session_id: str, user_id: str, question: str) -> AnswerResponse:
        # 先写一条 user 消息占位不必要；handoff 分支会成对写入
        result = self.graph.invoke({"session_id": session_id, "user_id": user_id, "question": question})
        sources = [
            SourceRef(title=s["title"], parent_id=s["parent_id"]) for s in (result.get("sources") or [])
        ]
        return AnswerResponse(
            blocked=bool(result.get("blocked")),
            handoff=bool(result.get("handoff")),
            answer=result.get("answer", ""),
            notice=result.get("notice", ""),
            sources=sources,
            ticket_id=result.get("ticket_id"),
            rewritten_query=result.get("rewritten_query", ""),
            risk_level=(result.get("guard_in").risk_level if result.get("guard_in") else 0),
            stages=result.get("stages") or [],
        )
