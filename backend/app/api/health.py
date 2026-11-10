"""健康检查（计划书 §31）。

GET /api/health 只暴露白名单字段（status/app/version/time），
不返回环境变量、路径等内部信息。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.core.time import utc_now_iso

router = APIRouter()


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": settings.app_version,
        "time": utc_now_iso(),
    }
