"""FastAPI 入口。

启动：
    uvicorn app.main:app --reload --port 8000

前端静态资源：若存在 ../frontend/dist，则挂在根路径，实现单进程部署。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .routers import admin, main

app = FastAPI(
    title="柠檬轻断食 · AI 营养师智能体服务",
    description="计划生成（LangGraph）+ AI 私教问答（安全护栏 + 混合检索 + 多轮记忆）",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(main.router)
app.include_router(admin.router)


@app.get("/api/health", tags=["运维"])
def health() -> dict:
    s = get_settings()
    return {"status": "ok", "llm_mode": s.resolved_mode, "model": s.llm_model}


# 打包后前端由后端托管：构建产物不存在时静默跳过，不影响开发
_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=str(_dist), html=True), name="frontend")
