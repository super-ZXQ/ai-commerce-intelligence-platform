"""看板的服务端聚合，页面仅接收指标和图表所需数据。"""

from datetime import date

from sqlalchemy import distinct, false, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.database_models import Order
from backend.services.order_service import _read_bi_data_version
from backend.utils.cache import cached, dashboard_cache


@dashboard_cache
@cached(ttl=60, tags=("analytics",), versioned=True)
async def sales_dashboard(
    db: AsyncSession, start_date: date | None, end_date: date | None,
    platforms: tuple[str, ...] | None,
) -> dict:
    base = Order.order_status != "CANCELLED"
    day = func.date(Order.order_time)
    sales = func.coalesce(func.sum(Order.payment_amount), 0)
    total = (await db.execute(select(
        func.count(Order.id), func.min(day), func.max(day),
        func.count(distinct(Order.user_name)), func.avg(Order.payment_amount), sales,
    ).where(base))).one()
    options = await db.scalars(select(Order.platform_type).where(
        base, Order.platform_type.is_not(None),
    ).distinct().order_by(Order.platform_type))
    filters = [base]
    if start_date:
        filters.append(day >= start_date)
    if end_date:
        filters.append(day <= end_date)
    if platforms is not None:
        filters.append(Order.platform_type.in_(platforms) if platforms else false())

    async def series(column, key: str, limit: int | None = None) -> list[dict]:
        stmt = select(column, sales).where(*filters, column.is_not(None)).group_by(column)
        if limit is None:
            stmt = stmt.order_by(column)
        else:
            stmt = stmt.order_by(sales.desc(), column).limit(limit)
        rows = await db.execute(stmt)
        return [{key: label, "sales": float(amount)} for label, amount in rows]

    daily = await series(day, "date")
    if len(filters) == 1:
        # 订单号唯一，默认视图和全局筛选项复用同一次总量查询。
        summary = (total[5], total[0], total[3])
    else:
        summary = (await db.execute(select(
            sales, func.count(Order.id), func.count(distinct(Order.user_name)),
        ).where(*filters))).one()
    return {
        "data_version": await _read_bi_data_version(db),
        "options": {
            "order_count": total[0], "start_date": total[1], "end_date": total[2],
            "user_count": total[3], "average_payment": float(total[4] or 0),
            "platforms": options.all(),
        },
        "totals": {
            "sales": float(summary[0]), "orders": summary[1], "users": summary[2], "days": len(daily),
        },
        "daily": daily,
        "platforms": await series(Order.platform_type, "platform"),
        "products": await series(Order.product_id, "product_id", 10),
        "users": await series(Order.user_name, "user_name", 10),
    }


@dashboard_cache
@cached(ttl=60, tags=("rfm",), versioned=True)
async def rfm_dashboard(
    db: AsyncSession, reference: date, bins: int, thresholds: tuple[int, int, int], segment: str | None,
) -> dict:
    from collections import Counter

    import pandas as pd

    from backend.services.rfm_service import _get_rfm_snapshot
    from backend.utils.rfm_scoring import assign_segment

    version = await _read_bi_data_version(db)
    snapshot = await _get_rfm_snapshot(db, reference.isoformat(), bins)
    frame = pd.DataFrame(snapshot["users"])
    frame["segment"] = [
        assign_segment(r, f, m, *thresholds)
        for r, f, m in zip(frame.r_score, frame.f_score, frame.m_score, strict=True)
    ]
    filters = (
        Order.order_status != "CANCELLED", Order.payment_amount > 0,
        Order.order_date <= reference, Order.user_name.is_not(None),
    )
    platform_count = func.count()
    platforms = await db.execute(select(Order.user_name, Order.platform_type).where(
        *filters, Order.platform_type.is_not(None),
    ).group_by(Order.user_name, Order.platform_type).order_by(
        Order.user_name, platform_count.desc(), Order.platform_type,
    ))
    preferred: dict[str, str] = {}
    for owner, platform in platforms:
        preferred.setdefault(owner, platform)
    frame["platform"] = frame.user_name.map(preferred).fillna("")
    frame["repurchase"] = frame.frequency >= 2
    groups = frame.groupby("segment").agg(
        count=("user_name", "size"), gmv=("monetary", "sum"),
        recency=("recency_days", "mean"), frequency=("frequency", "mean"),
        r_score=("r_score", "mean"), f_score=("f_score", "mean"), m_score=("m_score", "mean"),
        repurchase=("repurchase", "mean"),
    ).reset_index()
    cube = frame.groupby(["platform", "r_score", "f_score", "m_score", "segment"]).agg(
        count=("user_name", "size"), gmv=("monetary", "sum"), recency_sum=("recency_days", "sum"),
    ).reset_index()
    members = frame[frame.segment == segment]
    if not segment:
        # UI 可以在下一次选择时加载指定分群的趋势与明细。
        return {
            "data_version": version, "groups": groups.to_dict("records"), "cube": cube.to_dict("records"),
            "members": [], "monthly": [],
        }
    owners = set(members.user_name)
    month = func.date_format(Order.order_date, "%Y-%m")
    monthly = await db.execute(select(
        Order.user_name, month, func.sum(Order.payment_amount),
    ).where(*filters).group_by(Order.user_name, month).order_by(month))
    volume = Counter()
    customers = Counter()
    for owner, period, amount in monthly:
        if owner in owners:
            volume[period] += amount
            customers[period] += 1
    details = members.nlargest(200, "monetary")[[
        "user_name", "r_score", "f_score", "m_score", "recency_days", "frequency", "monetary",
    ]]
    return {
        "data_version": version, "groups": groups.to_dict("records"), "cube": cube.to_dict("records"),
        "members": details.to_dict("records"),
        "monthly": [{"月份": period, "GMV": float(volume[period]), "活跃人数": customers[period]}
                    for period in sorted(volume)],
    }
