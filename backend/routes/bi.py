"""BI 看板的运行期数据入口。

Streamlit 不再持有数据库凭据或直接查询 orders；页面每次加载都携带当前账号
的 HttpOnly Cookie 调用本路由，由后端重新校验账号状态与 data:read 权限。
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.database import get_db
from backend.models.schemas import BIOrderPage
from backend.services import bi_dashboard, order_service
from backend.utils.auth import SCOPE_DATA_READ, Principal, require_scope
from backend.utils.pii import has_pii_access, mask_user_name

router = APIRouter(prefix="/api/bi", tags=["BI 看板"])
settings = get_settings()


@router.get("/orders", response_model=BIOrderPage, summary="BI 订单快照（非取消订单）")
async def bi_orders(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(5000, ge=1, le=20000, description="每页数量"),
    data_version: int | None = Query(
        None,
        ge=0,
        description="首屏返回的数据版本；后续页必须携带，版本变化时返回 409",
    ),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_scope(SCOPE_DATA_READ)),
):
    """与销售总览使用同一非取消口径；整次分页读取绑定同一数据版本。"""
    if page > 1 and data_version is None:
        # 没有首屏版本就无法保证跨页处于同一快照，宁可拒绝也不返回可能漏行的页。
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "BI_DATA_VERSION_REQUIRED",
                "message": "翻页必须携带首屏返回的 data_version",
            },
        )
    try:
        result = await order_service.get_bi_orders(
            db,
            page,
            page_size,
            expected_version=data_version,
        )
    except order_service.BIDataVersionChanged as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "BI_DATA_VERSION_CHANGED",
                "message": "BI 数据在分页读取期间发生变化，请重新加载",
                "data_version": exc.actual,
            },
        ) from exc
    if not has_pii_access(principal.scopes):
        for item in result.items:
            item.user_name = mask_user_name(item.user_name)
    if result.total > settings.export_max_rows:
        raise HTTPException(
            status_code=413,
            detail={
                "error_code": "BI_SNAPSHOT_TOO_LARGE",
                "message": (
                    f"非取消订单 {result.total:,} 行超过页面加载上限 "
                    f"{settings.export_max_rows:,} 行，请联系管理员调整 EXPORT_MAX_ROWS"
                ),
            },
        )
    return result

@router.get("/sales-dashboard", summary="销售看板汇总")
async def sales_dashboard(
    start_date: date | None = None,
    end_date: date | None = None,
    platform: list[str] | None = Query(None),
    filter_platforms: bool = False,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_scope(SCOPE_DATA_READ)),
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="起始日期不能晚于结束日期")
    if platform and (len(platform) > 50 or any(len(name) > 50 for name in platform)):
        raise HTTPException(status_code=422, detail="平台筛选超出上限")
    selected = tuple(sorted(set(platform or []))) if filter_platforms or platform else None
    result = await bi_dashboard.sales_dashboard(db, start_date, end_date, selected)
    if not has_pii_access(principal.scopes):
        result = {
            **result,
            "users": [{**row, "user_name": mask_user_name(row["user_name"])} for row in result["users"]],
        }
    return result


@router.get("/rfm-dashboard", summary="RFM 看板汇总")
async def rfm_dashboard(
    reference_date: date,
    n_bins: int = Query(5, ge=3, le=10),
    r_threshold: int = Query(3, ge=2, le=10),
    f_threshold: int = Query(3, ge=2, le=10),
    m_threshold: int = Query(3, ge=2, le=10),
    segment: str | None = Query(None, max_length=32),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_scope(SCOPE_DATA_READ)),
):
    thresholds = (r_threshold, f_threshold, m_threshold)
    if max(thresholds) > n_bins:
        raise HTTPException(status_code=422, detail="评分阈值不能超过分组数")
    result = await bi_dashboard.rfm_dashboard(db, reference_date, n_bins, thresholds, segment)
    if not has_pii_access(principal.scopes):
        result = {
            **result,
            "members": [{**row, "user_name": mask_user_name(row["user_name"])} for row in result["members"]],
        }
    return result
