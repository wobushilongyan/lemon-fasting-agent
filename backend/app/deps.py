"""依赖装配：单例资源集中在这里，方便路由层注入与测试替换。"""
from __future__ import annotations

from functools import lru_cache

from .config import get_settings
from .graphs.plan_graph import PlanGraph
from .graphs.qa_graph import QAGraph
from .store import KbRepo, RecipeRepo, SafetyRepo, Store, build_store


class Container:
    def __init__(self) -> None:
        self.settings = get_settings()
        # 数据服务：MySQL 8.0
        self.store = build_store(self.settings)
        # 字典数据统一从库里读取，与线上一致（库空时自动用 JSON 种子灌入）
        self.recipes = RecipeRepo(self.store)
        self.kb = KbRepo(self.store)
        self.safety = SafetyRepo(self.store)
        self.plan_graph = PlanGraph(self.recipes, self.kb, self.store)
        self.qa_graph = QAGraph(self.kb, self.store)


@lru_cache
def get_container() -> Container:
    return Container()
