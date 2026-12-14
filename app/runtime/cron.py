"""Cron 表达式契约：校验、匹配、计算下一次触发时间。

语义逐条对齐 legacy ``agent/orchestration/cron.py``：5 字段、字段内支持
``*``/``a-b``/``a-b/n``/``*/n``/``a/b``/逗号列表；日与星期同时受限时取"或"
（标准 cron 行为），星期 0 与 7 都表示周日。

差异只在"怎么算下一次触发"：legacy 靠调度线程每分钟轮询 ``cron_matches``，
这里提供纯函数 ``next_fire``，供 DBOS/APScheduler 之类的时间源调用。两者用
同一套匹配语义，测试用 legacy 函数做逐分钟对拍。
"""

from __future__ import annotations

from datetime import datetime, timedelta


_FIELD_RANGES = {
    "minute": (0, 59),
    "hour": (0, 23),
    "day": (1, 31),
    "month": (1, 12),
    "weekday": (0, 7),
}


def _field_matches(field: str, value: int) -> bool:
    if field == "*":
        return True
    for part in field.split(","):
        step = 1
        if "*/" in part:
            step = int(part.split("*/")[1])
            return value % step == 0
        if "/" in part:
            range_part, step_str = part.split("/")
            step = int(step_str)
            if "-" in range_part:
                start, end = map(int, range_part.split("-"))
                if start <= value <= end and (value - start) % step == 0:
                    return True
            else:
                start = int(range_part)
                if value >= start and (value - start) % step == 0:
                    return True
        elif "-" in part:
            start, end = map(int, part.split("-"))
            if start <= value <= end:
                return True
        else:
            if int(part) == value:
                return True
    return False


def matches(expression: str, moment: datetime) -> bool:
    """该时刻是否命中表达式（与 legacy ``cron_matches`` 逐位一致）。"""
    parts = expression.strip().split()
    if len(parts) != 5:
        return False
    minute, hour, day, month, weekday = parts
    if not _field_matches(minute, moment.minute):
        return False
    if not _field_matches(hour, moment.hour):
        return False
    if not _field_matches(month, moment.month):
        return False
    day_matches = _field_matches(day, moment.day)
    cron_weekday = (moment.weekday() + 1) % 7
    weekday_matches = _field_matches(weekday, cron_weekday)
    if cron_weekday == 0:
        weekday_matches = weekday_matches or _field_matches(weekday, 7)
    if day == "*" or weekday == "*":
        return day_matches and weekday_matches
    return day_matches or weekday_matches


def _validate_field(field: str, min_value: int, max_value: int) -> bool:
    if field == "*":
        return True
    for part in field.split(","):
        try:
            if "*/" in part:
                step = int(part.split("*/")[1])
                if step < 1:
                    return False
            elif "/" in part:
                range_part, step_str = part.split("/")
                step = int(step_str)
                if step < 1:
                    return False
                if "-" in range_part:
                    start, end = map(int, range_part.split("-"))
                    if start < min_value or end > max_value or start > end:
                        return False
                else:
                    start = int(range_part)
                    if start < min_value or start > max_value:
                        return False
            elif "-" in part:
                start, end = map(int, part.split("-"))
                if start < min_value or end > max_value or start > end:
                    return False
            else:
                val = int(part)
                if val < min_value or val > max_value:
                    return False
        except ValueError:
            return False
    return True


def validate(expression: str) -> bool:
    parts = expression.strip().split()
    if len(parts) != 5:
        return False
    return all(
        _validate_field(part, *_FIELD_RANGES[name])
        for name, part in zip(_FIELD_RANGES, parts)
    )


def next_fire(expression: str, after: datetime, *, max_days: int = 366) -> datetime | None:
    """返回严格晚于 ``after`` 的第一个命中时刻（分钟粒度，时区取 ``after`` 的）。

    ``max_days`` 内没有命中则返回 ``None``（例如 2 月 30 日这类永不成立的表达式）。
    """
    if not validate(expression):
        return None
    moment = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = moment + timedelta(days=max_days)
    while moment <= limit:
        if matches(expression, moment):
            return moment
        moment += timedelta(minutes=1)
    return None
