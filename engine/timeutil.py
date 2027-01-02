"""业务时区与时间边界工具。

口径约定：
- created_at / fetched_at 等本地落库字段使用业务本地时区的 naive ISO 字符串；
- published 保留原始 ISO 字符串，按日期过滤时用业务日的 UTC 起止区间归一化比较；
- 日报、通知、今日统计等业务日期统一取 settings.timezone。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from engine.config import settings


def business_tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def business_now() -> datetime:
    return datetime.now(timezone.utc).astimezone(business_tz())


def local_naive_now() -> datetime:
    return business_now().replace(tzinfo=None)


def _as_date(day: date | datetime | str) -> date:
    if isinstance(day, datetime):
        return day.date()
    if isinstance(day, date):
        return day
    return date.fromisoformat(str(day)[:10])


def business_today(now: datetime | None = None) -> date:
    if now is None:
        return business_now().date()
    if now.tzinfo is None:
        return now.date()
    return now.astimezone(business_tz()).date()


def business_yesterday(now: datetime | None = None) -> date:
    return business_today(now) - timedelta(days=1)


def day_utc_bounds(day: date | datetime | str) -> tuple[datetime, datetime]:
    """返回业务本地日 [00:00, 次日 00:00) 对应的 UTC aware 起止。"""
    d = _as_date(day)
    tz = business_tz()
    start = datetime.combine(d, time.min, tzinfo=tz)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def local_day_bounds_naive(day: date | datetime | str) -> tuple[str, str]:
    """业务本地日的 naive 字符串边界，用于 created_at/fetched_at 等本地字段。"""
    d = _as_date(day)
    start = datetime.combine(d, time.min)
    return start.isoformat(timespec="seconds"), (start + timedelta(days=1)).isoformat(timespec="seconds")


def _format_utc_naive(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def sqlite_utc_bound(dt: datetime) -> str:
    return _format_utc_naive(dt)


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_local_naive(value: Any) -> datetime | None:
    """解析落库的本地 naive 字段；aware 值换算到业务时区后去掉 tzinfo。"""
    dt = _parse_datetime(value)
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(business_tz()).replace(tzinfo=None)
    return dt


def published_to_business_date(value: Any) -> date | None:
    """把 published 的 ISO 值换算为业务日期；无时区的值按 UTC 解释（与 SQLite datetime() 一致）。"""
    dt = _parse_datetime(value)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(business_tz()).date()


def published_date_bounds(day: date | datetime | str) -> tuple[str, str, str, str]:
    """业务日过滤 published 的四元组：UTC 起、UTC 止、本地 fetched 起、本地 fetched 止。"""
    start_utc, end_utc = day_utc_bounds(day)
    fetched_start, fetched_end = local_day_bounds_naive(day)
    return _format_utc_naive(start_utc), _format_utc_naive(end_utc), fetched_start, fetched_end


def published_since_bounds(value: str) -> tuple[str, str]:
    """published_since 参数归一化为 (UTC naive 下界, 本地 naive 下界)。

    仅日期按业务日起点解释；完整 ISO 按其时间点解释（无时区按 UTC）。
    """
    raw = str(value).strip()
    if len(raw) == 10:
        try:
            day = date.fromisoformat(raw)
            start_utc, _ = day_utc_bounds(day)
            return _format_utc_naive(start_utc), datetime.combine(day, time.min).isoformat(timespec="seconds")
        except ValueError:
            pass
    dt = _parse_datetime(raw)
    if dt is None:
        return raw, raw
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(business_tz()).replace(tzinfo=None)
    return _format_utc_naive(dt), local.isoformat(timespec="seconds")


def local_today_str(now: datetime | None = None) -> str:
    return business_today(now).isoformat()
