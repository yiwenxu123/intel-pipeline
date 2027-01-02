"""业务时区与日期边界工具测试。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

from engine.timeutil import (
    day_utc_bounds,
    published_date_bounds,
    published_since_bounds,
    published_to_business_date,
)
from engine.output.report import generate_report


def test_day_utc_bounds_shanghai():
    start, end = day_utc_bounds("2027-01-01")
    assert start == datetime(2026, 12, 31, 16, 0, tzinfo=timezone.utc)
    assert end == datetime(2027, 1, 1, 16, 0, tzinfo=timezone.utc)


def test_published_date_bounds_fetched_bounds():
    utc_start, utc_end, fetched_start, fetched_end = published_date_bounds("2027-01-01")
    assert utc_start == "2026-12-31 16:00:00"
    assert utc_end == "2027-01-01 16:00:00"
    assert fetched_start == "2027-01-01T00:00:00"
    assert fetched_end == "2027-01-02T00:00:00"


def test_published_since_bounds_date_only_is_business_day_start():
    utc_bound, local_bound = published_since_bounds("2027-01-01")
    assert utc_bound == "2026-12-31 16:00:00"
    assert local_bound == "2027-01-01T00:00:00"


def test_published_to_business_date_crosses_utc_midnight():
    assert published_to_business_date("2026-12-31T16:30:00+00:00") == date(2027, 1, 1)
    assert published_to_business_date("2027-01-01T15:59:59+00:00") == date(2027, 1, 1)
    assert published_to_business_date("2027-01-01T16:00:00+00:00") == date(2027, 1, 2)


def test_generate_report_defaults_to_business_today():
    from engine.timeutil import business_today

    report = generate_report([], SimpleNamespace(name="test-domain"))
    assert report.date == business_today().isoformat()
