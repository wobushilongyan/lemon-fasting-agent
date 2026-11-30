"""HTTP 层：参数校验 + 调用 Graph + 统一错误出口。

路由只做「协议转换」，不写业务逻辑；业务全在 graphs/ 下的状态机里，
即「Agent 服务与业务服务拆分」的边界约定。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..deps import get_container
from ..schemas import AnswerResponse, AskRequest, GeneratePlanRequest, PlanResponse

router = APIRouter(prefix="/api/v1")


@router.post("/plan/generate", response_model=PlanResponse, summary="生成七天计划")
def generate_plan(req: GeneratePlanRequest) -> PlanResponse:
    c = get_container()
    try:
        return c.plan_graph.run(
            user_id=req.user_id,
            scheme=req.scheme,
            start_date=req.start_date,
            profile=req.profile,
            request_id=req.request_id,
        )
    except KeyError as e:
        # 幂等命中时计划主表缺失等数据问题
        raise HTTPException(status_code=404, detail=f"计划数据不存在: {e}") from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"参数错误: {e}") from e


@router.post("/chat/ask", response_model=AnswerResponse, summary="AI 私教提问")
def chat_ask(req: AskRequest) -> AnswerResponse:
    c = get_container()
    try:
        return c.qa_graph.run(session_id=req.session_id, user_id=req.user_id, question=req.question)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"参数错误: {e}") from e
