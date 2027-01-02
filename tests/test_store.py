"""Store 层单元测试。"""

from __future__ import annotations

from datetime import datetime

from engine.models import RawItem, ScoredItem


def _make_raw(source_id="src1", title="标题", url="https://example.com/1", **kwargs):
    defaults = dict(
        source_id=source_id,
        title=title,
        url=url,
        content="内容摘要",
        published=datetime.now(),
        fetched_at=datetime.now(),
        lang="zh",
    )
    defaults.update(kwargs)
    return RawItem(**defaults)


def _make_scored(raw, score=7.5, category="industry", summary="摘要"):
    return ScoredItem(
        raw=raw, score=score, category=category,
        summary=summary, reason="推荐理由",
    )


# ── save_raw ──

def test_save_raw_returns_id(store):
    item = _make_raw()
    rid = store.save_raw(item)
    assert rid > 0


def test_save_raw_dedup(store):
    item = _make_raw()
    rid1 = store.save_raw(item)
    rid2 = store.save_raw(item)
    assert rid1 == rid2


def test_save_raw_multiple(store):
    ids = []
    for i in range(3):
        item = _make_raw(url=f"https://example.com/{i}", title=f"标题{i}")
        ids.append(store.save_raw(item))
    assert len(set(ids)) == 3


# ── exists ──

def test_exists_true(store):
    item = _make_raw()
    store.save_raw(item)
    assert store.exists(item.url) is True


def test_exists_false(store):
    assert store.exists("https://nonexistent.com") is False


# ── save_scored ──

def test_save_scored(store):
    raw = _make_raw()
    rid = store.save_raw(raw)
    scored = _make_scored(raw)
    sid = store.save_scored(rid, "test-domain", scored)
    assert sid > 0


# ── get_selected ──

def test_get_selected_basic(store):
    raw = _make_raw()
    rid = store.save_raw(raw)
    scored = _make_scored(raw, score=7.5)
    store.save_scored(rid, "test-domain", scored)

    results = store.get_selected("test-domain", min_score=6.0)
    assert len(results) == 1
    assert results[0]["score"] == 7.5
    assert results[0]["source_id"] == "src1"


def test_get_selected_filters_low_score(store):
    raw1 = _make_raw(url="https://example.com/high")
    raw2 = _make_raw(url="https://example.com/low", title="低分")
    rid1 = store.save_raw(raw1)
    rid2 = store.save_raw(raw2)
    store.save_scored(rid1, "test-domain", _make_scored(raw1, score=8.0))
    store.save_scored(rid2, "test-domain", _make_scored(raw2, score=4.0))

    results = store.get_selected("test-domain", min_score=6.0)
    assert len(results) == 1
    assert results[0]["score"] == 8.0


def test_get_selected_by_category(store):
    raw = _make_raw()
    rid = store.save_raw(raw)
    store.save_scored(rid, "test-domain", _make_scored(raw, category="policy"))

    results = store.get_selected("test-domain", min_score=6.0, category="policy")
    assert len(results) == 1

    results = store.get_selected("test-domain", min_score=6.0, category="industry")
    assert len(results) == 0


def test_get_selected_by_query(store):
    raw = _make_raw(title="养老政策更新", content="民政部发布新规")
    rid = store.save_raw(raw)
    store.save_scored(rid, "test-domain", _make_scored(raw, summary="民政部发布养老新规"))

    results = store.get_selected("test-domain", min_score=6.0, q="养老")
    assert len(results) == 1

    results = store.get_selected("test-domain", min_score=6.0, q="不存在的词")
    assert len(results) == 0


# ── get_stats ──

def test_get_stats(store):
    from engine.timeutil import business_today
    raw = _make_raw()
    rid = store.save_raw(raw)
    store.save_scored(rid, "test-domain", _make_scored(raw, score=7.0))

    today = business_today().isoformat()
    stats = store.get_stats("test-domain", date=today)
    assert stats["total_fetched"] >= 1
    assert stats["selected"] >= 1


def test_get_stats_extended_fields(store):
    raw = _make_raw()
    rid = store.save_raw(raw)
    store.save_scored(rid, "test-domain", _make_scored(raw, score=7.0))
    store.save_pipe_run("test-domain", duration_seconds=12.5, fetch_new=3, fetch_errors=1,
                        fetch_error_sources=["bad_src"], scored=1)

    stats = store.get_stats("test-domain")
    assert stats["last_fetch_time"] is not None
    assert stats["unscored_count"] >= 0
    assert stats["db_size_mb"] >= 0
    assert stats["last_pipe_duration"] == 12.5
    assert stats["last_fetch_errors"] == 1
    assert stats["last_scoring_status"] is None
    assert stats["consecutive_scoring_failures"] == 0


def test_get_selected_includes_full_text(store):
    raw = _make_raw()
    rid = store.save_raw(raw)
    store.update_full_text(raw.url, "这是完整正文内容，超过两百字。" * 10)
    store.save_scored(rid, "test-domain", _make_scored(raw, score=8.0))

    results = store.get_selected("test-domain", min_score=6.0)
    assert len(results) == 1
    assert "完整正文" in results[0]["full_text"]


def test_save_pipe_run(store):
    run_id = store.save_pipe_run("test-domain", duration_seconds=5.0, fetch_new=10, scored=2)
    assert run_id > 0
    last = store.get_last_pipe_run("test-domain")
    assert last is not None
    assert last["duration_seconds"] == 5.0
    assert last["fetch_new"] == 10


def test_scoring_state_lifecycle(store):
    assert store.get_scoring_state("test-domain") is None
    store.record_scoring_result("test-domain", "failed", "LLM 400 InvalidSubscription")
    state = store.get_scoring_state("test-domain")
    assert state is not None
    assert state["last_status"] == "failed"
    assert state["consecutive_failures"] == 1
    assert state["last_success_at"] is None
    store.record_scoring_result("test-domain", "failed", "again")
    assert store.get_scoring_state("test-domain")["consecutive_failures"] == 2
    store.record_scoring_result("test-domain", "ok")
    state = store.get_scoring_state("test-domain")
    assert state["last_status"] == "ok"
    assert state["consecutive_failures"] == 0
    assert state["last_error"] == ""
    assert state["last_success_at"] is not None
    store.record_scoring_result("test-domain", "empty")
    state = store.get_scoring_state("test-domain")
    assert state["last_status"] == "empty"
    assert state["last_success_at"] is not None


def test_business_day_filter_and_available_dates(store):
    from datetime import datetime, timezone

    raw = _make_raw(
        url="https://example.com/business-day",
        published=datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc),
    )
    rid = store.save_raw(raw)
    store.save_scored(rid, "test-domain", _make_scored(raw, score=8.0))
    assert len(store.get_selected("test-domain", published_date="2027-01-01")) == 1
    assert len(store.get_selected("test-domain", published_date="2026-12-31")) == 0
    dates = store.get_available_dates("test-domain")
    assert dates[0]["date"] == "2027-01-01"


def test_unscored_includes_recently_fetched_old_published_item(store):
    from datetime import datetime, timezone
    from engine.timeutil import local_naive_now

    raw = _make_raw(
        url="https://example.com/old-published-new-fetch",
        published=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        fetched_at=local_naive_now(),
    )
    store.save_raw(raw)
    assert store.get_unscored_count("test-domain", window_days=3) == 1
    items = store.get_unscored_items("test-domain", window_days=3, limit=10)
    assert [i.url for i in items] == [raw.url]


# ── 上下文管理器 ──

def test_context_manager(tmp_path):
    db_path = tmp_path / "ctx_test.db"
    from engine.config import settings
    from engine.store import Store
    original = settings.db_path
    settings.db_path = str(db_path)
    try:
        with Store(db_path) as s:
            assert s.conn is not None
        # 连接已关闭，后续操作应失败
        try:
            s.conn.execute("SELECT 1")
            assert False, "连接应该已关闭"
        except Exception:
            pass
    finally:
        settings.db_path = original
