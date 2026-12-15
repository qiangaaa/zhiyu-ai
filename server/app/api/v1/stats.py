"""首页与用户中心统计端点。

P3 W1：把 P0 的恒 0 占位换成真实聚合。
口径见 docs/12-P3方案.md §3.1——直接查业务表聚合，不新建 usage_logs。

时区约定（P3 S1）：库里 `messages.created_at` / `conversations.created_at` 存的是
**UTC-naive**（写入方用 `datetime.now(UTC).replace(tzinfo=None)`）。因此统计边界
必须先按展示时区算出本地时间点，再换算成 UTC-naive 去比；分组时把 UTC 转回展示
时区再取日期。否则本地 00:00–08:00 的消息会被算到前一天。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import ok
from app.models import Assistant, Conversation, Document, KnowledgeBase, Message, User
from app.schemas.user import StatsOverviewOut, TrendPointOut


router = APIRouter(prefix="/stats", tags=["stats"])

MAX_TREND_DAYS = 30


def _tz() -> ZoneInfo:
    """返回展示与统计口径时区。"""
    return ZoneInfo(settings.timezone)


def _to_local(naive_utc: datetime) -> datetime:
    """把库里的 UTC-naive 时间转成展示时区。"""
    return naive_utc.replace(tzinfo=UTC).astimezone(_tz())


def _utc_naive(local_dt: datetime) -> datetime:
    """把带时区的本地时间点转成与库里一致的 UTC-naive。"""
    return local_dt.astimezone(UTC).replace(tzinfo=None)


def _count(db: Session, stmt) -> int:
    """执行 count 聚合并兜底 None。"""
    return int(db.execute(stmt).scalar_one() or 0)


@router.get("/overview")
def overview(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回首页统计卡数据：五个数字全部按当前用户过滤。"""
    # 本地月初 → 换算成库里的 UTC-naive 边界。
    month_start = _utc_naive(
        datetime.now(_tz()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    )
    data = StatsOverviewOut(
        assistants=_count(
            db, select(func.count(Assistant.id)).where(Assistant.owner_id == user.id)
        ),
        knowledge_bases=_count(
            db, select(func.count(KnowledgeBase.id)).where(KnowledgeBase.owner_id == user.id)
        ),
        # 口径：只算已建好索引的可用文档，与 knowledge_bases.doc_count 一致；
        # 解析中/失败的文档不计入（docs/12 §3.1）。
        documents=_count(
            db,
            select(func.count(Document.id))
            .join(KnowledgeBase, Document.kb_id == KnowledgeBase.id)
            .where(KnowledgeBase.owner_id == user.id, Document.status == "ready"),
        ),
        monthly_conversations=_count(
            db,
            select(func.count(Conversation.id)).where(
                Conversation.user_id == user.id,
                Conversation.created_at >= month_start,
            ),
        ),
        # 本月调用口径：assistant 消息数（一次回答算一次模型调用）。
        local_model_calls=_count(
            db,
            select(func.count(Message.id))
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.user_id == user.id,
                Message.role == "assistant",
                Message.created_at >= month_start,
            ),
        ),
    )
    return ok(data.model_dump())


@router.get("/trend")
def trend(
    days: int = Query(default=7, ge=1, le=MAX_TREND_DAYS),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """返回最近 N 天的消息数趋势，无数据的天补 0。

    边界按展示时区的"今天"往前推；分组按展示时区日期，
    这样本地 00:00–08:00 的消息不会被算到前一天。
    """
    today = datetime.now(_tz()).date()
    start_date = today - timedelta(days=days - 1)
    start_dt = _utc_naive(datetime.combine(start_date, time.min, tzinfo=_tz()))

    rows = db.execute(
        select(Message.created_at)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.id, Message.created_at >= start_dt)
    ).scalars().all()

    buckets: dict[str, int] = {}
    for created_at in rows:
        if created_at is None:
            continue
        key = _to_local(created_at).date().isoformat()
        buckets[key] = buckets.get(key, 0) + 1

    points = [
        TrendPointOut(
            date=(start_date + timedelta(days=offset)).isoformat(),
            messages=buckets.get((start_date + timedelta(days=offset)).isoformat(), 0),
        )
        for offset in range(days)
    ]
    return ok([point.model_dump() for point in points])
