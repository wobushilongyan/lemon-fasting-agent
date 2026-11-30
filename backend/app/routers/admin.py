"""管理端与运维只读接口：供前端展示「数据看板 / 工单 / 规则命中」使用。"""
from __future__ import annotations

from fastapi import APIRouter

from ..deps import get_container

router = APIRouter(prefix="/api/v1/admin")


@router.get("/stats", summary="运营数据看板")
def stats() -> dict:
    c = get_container()
    data = c.store.stats()
    data["llm_mode"] = c.settings.resolved_mode
    data["llm_model"] = c.settings.llm_model
    return data


@router.get("/tickets", summary="转人工工单列表")
def tickets() -> list[dict]:
    return [dict(r) for r in get_container().store.list_tickets()]


@router.get("/recipes", summary="食谱库")
def recipes() -> list[dict]:
    return [
        {"id": r.id, "name": r.name, "meal_type": r.meal_type, "kcal": r.kcal, "portion": r.portion, "tags": r.tags}
        for r in get_container().recipes.all()
    ]


@router.get("/safety-rules", summary="安全规则库")
def safety_rules() -> list[dict]:
    return get_container().safety.rules


@router.get("/kb", summary="知识库目录")
def kb() -> list[dict]:
    repo = get_container().kb
    return [
        {"parent_id": p.parent_id, "title": p.title, "category": p.category, "content": p.content}
        for p in repo.parents.values()
    ]
