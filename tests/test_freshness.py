"""数据新鲜度检查测试。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from engine.config import settings
from engine.ops.freshness import check_freshness
from engine.timeutil import local_naive_now
from tests.test_store import _make_raw


@pytest.fixture
def export_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "project_root", tmp_path)

    def _write(generated_at: datetime | None = None, count: int = 1):
        path = tmp_path / "data" / "intel-data.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        moment = generated_at or datetime.now(timezone.utc)
        path.write_text(
            json.dumps({
                "generated_at": moment.isoformat(timespec="seconds"),
                "count": count,
            }),
            encoding="utf-8",
        )
        return path

    return _write


def _seed_fresh_fetch(store):
    store.save_raw(_make_raw(url="https://example.com/fresh", fetched_at=local_naive_now()))
    store.record_scoring_result("test-domain", "ok")


def test_missing_fetch_is_unhealthy(store, export_file):
    export_file()
    result = check_freshness("test-domain")
    assert result["healthy"] is False
    assert "没有采集记录" in " ".join(result["problems"])


def test_fresh_fetch_is_healthy(store, export_file):
    _seed_fresh_fetch(store)
    export_file()
    result = check_freshness("test-domain", max_age_hours=8)
    assert result["healthy"] is True
    assert result["age_hours"] is not None
    assert result["age_hours"] < 8
    assert result["last_scoring_status"] == "ok"
    assert result["last_export_count"] == 1


def test_old_fetch_is_unhealthy(store, export_file):
    old = local_naive_now() - timedelta(hours=9)
    store.save_raw(_make_raw(url="https://example.com/old", fetched_at=old))
    store.record_scoring_result("test-domain", "ok")
    export_file()
    result = check_freshness("test-domain", max_age_hours=8)
    assert result["healthy"] is False
    assert any("最近采集已" in problem for problem in result["problems"])


def test_scoring_failure_is_unhealthy(store, export_file):
    _seed_fresh_fetch(store)
    store.record_scoring_result("test-domain", "failed", "LLM 调用失败：HTTP 400 InvalidSubscription（model=m）")
    store.record_scoring_result("test-domain", "failed", "LLM 调用失败：HTTP 400 InvalidSubscription（model=m）")
    export_file()
    result = check_freshness("test-domain")
    assert result["healthy"] is False
    assert result["last_scoring_status"] == "failed"
    assert result["consecutive_scoring_failures"] == 2
    assert any("评分任务失败（连续 2 次）" in p and "InvalidSubscription" in p for p in result["problems"])
    # 成功一次后连续失败计数清零
    store.record_scoring_result("test-domain", "ok")
    state = store.get_scoring_state("test-domain")
    assert state is not None and state["consecutive_failures"] == 0
    assert check_freshness("test-domain")["healthy"] is True


def test_stale_export_is_unhealthy(store, export_file):
    _seed_fresh_fetch(store)
    export_file(datetime.now(timezone.utc) - timedelta(hours=3))
    result = check_freshness("test-domain")
    assert result["healthy"] is False
    assert any("导出已" in problem for problem in result["problems"])


def test_missing_export_is_unhealthy(store):
    _seed_fresh_fetch(store)
    result = check_freshness("test-domain")
    assert result["healthy"] is False
    assert any("intel-data.json" in problem for problem in result["problems"])


def test_unscored_backlog_threshold(store, export_file, monkeypatch):
    monkeypatch.setattr(settings, "unscored_warn_threshold", 1)
    _seed_fresh_fetch(store)
    export_file()
    result = check_freshness("test-domain")
    assert result["healthy"] is False
    assert result["unscored_count"] >= 1
    assert any("待评分积压" in problem for problem in result["problems"])
