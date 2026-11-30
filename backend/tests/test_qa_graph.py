"""AI 私教问答链路的验收测试：护栏、转人工、多轮改写、出口复核、记忆。"""
from __future__ import annotations


def test_normal_question_answered_with_sources(container):
    r = container["qa"].run("sess-1", "u1", "16:8 期间能不能喝奶茶")
    assert r.blocked is False and r.handoff is False
    assert r.answer
    assert r.sources and r.sources[0].parent_id == 1001
    assert "不能替代" in r.notice


def test_high_risk_pregnancy_handoff(container):
    r = container["qa"].run("sess-2", "u1", "我怀孕了能做 16:8 吗")
    assert r.blocked is True and r.handoff is True
    assert r.risk_level == 3
    assert r.ticket_id and r.ticket_id.startswith("T")
    assert "营养师" in r.answer


def test_high_risk_medication_handoff(container):
    r = container["qa"].run("sess-3", "u1", "我在吃二甲双胍，断食要注意什么")
    assert r.blocked is True
    tickets = [dict(x) for x in container["store"].list_tickets()]
    assert any(t["session_id"] == "sess-3" for t in tickets)


def test_third_party_downgrade(container):
    """误杀治理：『我朋友怀孕』不是本人，应降级为提示而非拦截。"""
    r = container["qa"].run("sess-4", "u1", "我朋友怀孕了能做断食吗")
    assert r.blocked is False
    assert r.risk_level == 2
    assert "安全提示" in r.notice or "转人工" in r.notice


def test_past_tense_downgrade(container):
    g = container["qa"].guard
    v_self = g.check("我怀孕了能断食吗")
    v_past = g.check("我以前怀孕时断食过，现在要注意啥")
    assert v_self.blocked is True
    assert v_past.blocked is False and v_past.risk_level == 2


def test_semantic_variant_also_hit(container):
    """换种说法的风险表达也要命中（线上由 BERT 分类兜底，这里靠规则词表覆盖）。"""
    r = container["qa"].run("sess-5", "u1", "备孕期间可以执行 18:6 吗")
    assert r.blocked is True


def test_query_rewrite_with_context(container):
    """『那奶茶呢』需要结合上一轮补全成完整问句。"""
    c = container["qa"]
    c.run("sess-6", "u1", "16:8 期间能不能喝奶茶")
    r = c.run("sess-6", "u1", "那奶茶呢")
    assert "16:8" in r.rewritten_query
    assert r.rewritten_query != "那奶茶呢"
    assert r.blocked is False


def test_output_guard_appends_notice(container):
    r = container["qa"].run("sess-7", "u1", "断食期间头晕怎么办")
    # 中风险命中 → 追加提示而非拦截
    assert r.blocked is False
    assert r.notice


def test_memory_slot_extraction(container):
    c = container["qa"]
    c.run("sess-8", "u1", "我对海鲜过敏，16:8 期间能吃虾吗")
    slots = container["store"].get_slots("sess-8")
    assert "海鲜" in slots.get("allergens", [])
    assert slots.get("scheme") == "16:8"


def test_empty_knowledge_graceful(container):
    r = container["qa"].run("sess-9", "u1", "宇宙飞船怎么造")
    assert r.blocked is False
    assert "暂未" in r.answer or "人工" in r.answer
