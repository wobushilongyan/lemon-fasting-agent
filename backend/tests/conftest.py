"""共享 fixture。

测试同样跑 MySQL，但使用独立库 ``lemon_fasting_test``：
建表 DDL 幂等，每个用例开始前清空业务表（字典数据每次幂等灌入）；
LLM 强制 stub，避免依赖网络与 API 额度。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("LLM_MODE", "stub")
os.environ.setdefault("MYSQL_DB", "lemon_fasting_test")

BUSINESS_TABLES = (
    "lemon_plan_day_detail",
    "lemon_plan_main",
    "lemon_chat_message",
    "lemon_chat_slot",
    "lemon_safety_hit_log",
    "lemon_handoff_ticket",
    "lemon_agent_task",
)


@pytest.fixture(scope="session", autouse=True)
def _force_stub():
    os.environ["LLM_MODE"] = "stub"


@pytest.fixture()
def store():
    """每个用例一份干净的测试库：清业务表，字典表保持幂等。"""
    from app.config import get_settings
    from app.store import build_store

    get_settings.cache_clear()
    s = build_store(get_settings())
    with s._conn() as conn:
        for name in BUSINESS_TABLES:
            conn.execute(f"TRUNCATE TABLE {name}")
    yield s


@pytest.fixture()
def container(store):
    from app.graphs.plan_graph import PlanGraph
    from app.graphs.qa_graph import QAGraph
    from app.store import KbRepo, RecipeRepo, SafetyRepo

    recipes = RecipeRepo(store)
    kb = KbRepo(store)
    return {
        "store": store,
        "recipes": recipes,
        "kb": kb,
        "safety": SafetyRepo(store),
        "plan": PlanGraph(recipes, kb, store),
        "qa": QAGraph(kb, store),
    }


@pytest.fixture()
def complex_profile():
    from app.schemas import Profile

    return Profile(
        age=28,
        gender="female",
        height=168.5,
        weight=72.0,
        target_weight=63.0,
        work_type="night_shift",
        allergens=["海鲜", "花生"],
        disease_tags=[],
        diet_pref=["不吃辣", "不吃内脏"],
    )
