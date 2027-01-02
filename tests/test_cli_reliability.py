"""CLI 失败退出、状态记录与 --window-days 回归测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from click.testing import CliRunner

from engine.cli import cli
from engine.config import settings
from engine.filter.llm_client import LLMError, usage_tracker
from engine.models import RawItem
from engine.pipeline import PipelineResult
from engine.store import Store
from engine.timeutil import local_naive_now


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "project_root", tmp_path)
    monkeypatch.setattr(settings, "domain", "test-domain")
    monkeypatch.setattr(settings, "db_path", "data/intel-test-domain.db")
    monkeypatch.setattr(settings, "paused_domains", "")
    monkeypatch.setattr(settings, "score_window_days", 7)
    monkeypatch.setattr(settings, "auto_degrade_enabled", False)
    monkeypatch.setattr(settings, "notify_webhook", "")
    domain_dir = tmp_path / "domains" / "test-domain"
    domain_dir.mkdir(parents=True)
    (domain_dir / "sources.yaml").write_text(
        "sources:\n  - id: s1\n    name: 测试源\n    kind: rss\n"
        "    url: https://example.com/feed\n    tier: T1\n    lang: zh\n",
        encoding="utf-8",
    )
    (domain_dir / "categories.yaml").write_text(
        '{"categories": [{"id": "cat1", "name": "分类一", "freshness_days": 7}]}',
        encoding="utf-8",
    )
    (domain_dir / "keywords.yaml").write_text("keywords: []\n", encoding="utf-8")
    (domain_dir / "scoring.md").write_text("prompt", encoding="utf-8")
    (domain_dir / "pre_filter.md").write_text("prompt", encoding="utf-8")
    return tmp_path


def test_filter_no_items_records_empty_and_window_override(cli_env):
    result = CliRunner().invoke(cli, ["-d", "test-domain", "filter", "--window-days", "30"])
    assert result.exit_code == 0
    assert "最近 30 天" in result.output
    with Store() as store:
        state = store.get_scoring_state("test-domain")
        assert state is not None and state["last_status"] == "empty"


def test_filter_llm_failure_exits_nonzero_and_writes_no_placeholders(cli_env, monkeypatch):
    raw = RawItem(
        source_id="s1", title="测试条目", url="https://example.com/fail-filter",
        content="这是一段足够长的正文，用于确保通过规则预筛。" * 8,
        published=datetime.now(timezone.utc), fetched_at=local_naive_now(),
    )
    with Store() as store:
        store.save_raw(raw)

    def fail_filter(items, domain, store):
        usage_tracker.record_failure()
        raise LLMError(
            "LLM 调用失败：HTTP 400 InvalidSubscription（model=test-model）",
            model="test-model", status_code=400, error_code="InvalidSubscription",
        )

    monkeypatch.setattr("engine.filter.runner.filter_and_score", fail_filter)
    result = CliRunner().invoke(cli, ["-d", "test-domain", "filter"])
    assert result.exit_code == 1
    assert "筛选失败" in result.output
    with Store() as store:
        assert store.conn.execute("SELECT COUNT(*) c FROM scored_items").fetchone()["c"] == 0
        state = store.get_scoring_state("test-domain")
        assert state is not None and state["last_status"] == "failed"
        assert state["consecutive_failures"] == 1
        usage_row = store.conn.execute(
            "SELECT * FROM llm_usage ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert usage_row["failed_calls"] == 1
        assert usage_row["items_scored"] == 0


def test_pipe_returns_nonzero_on_pipeline_error(cli_env, monkeypatch):
    monkeypatch.setattr("engine.ops.preflight.run_preflight", lambda: (True, []))

    def fake_pipeline(domain, **kwargs):
        result = PipelineResult()
        result.error = "筛选失败: boom"
        return result

    monkeypatch.setattr("engine.pipeline.run_full_pipeline", fake_pipeline)
    result = CliRunner().invoke(cli, ["-d", "test-domain", "pipe"])
    assert result.exit_code == 1
    assert "管道失败" in result.output
    assert "筛选失败: boom" in result.output


def test_pipe_returns_zero_on_success(cli_env, monkeypatch):
    monkeypatch.setattr("engine.ops.preflight.run_preflight", lambda: (True, []))

    def fake_pipeline(domain, **kwargs):
        return PipelineResult()

    monkeypatch.setattr("engine.pipeline.run_full_pipeline", fake_pipeline)
    result = CliRunner().invoke(cli, ["-d", "test-domain", "pipe"])
    assert result.exit_code == 0
    assert "流水线执行完毕" in result.output


def test_clear_placeholder_cli_dry_run_does_not_mutate(cli_env):
    from engine.models import ScoredItem

    raw = RawItem(source_id="s1", title="占位条目", url="https://example.com/placeholder")
    with Store() as store:
        rid = store.save_raw(raw)
        sid = store.save_scored(rid, "test-domain", ScoredItem(raw=raw, score=5.0, category="uncategorized"))
        store.conn.execute("UPDATE scored_items SET created_at = ? WHERE id = ?", ("2026-12-10T10:00:00", sid))
        store.conn.commit()

    result = CliRunner().invoke(
        cli, ["-d", "test-domain", "ops", "clear-placeholder-scores",
              "--since", "2026-12-03T00:00:00", "--until", "2027-01-03T00:00:00"],
    )
    assert result.exit_code == 0
    assert "匹配占位评分 1 条" in result.output
    assert "dry-run" in result.output
    with Store() as store:
        assert store.conn.execute("SELECT COUNT(*) c FROM scored_items").fetchone()["c"] == 1


def test_backup_db_cli(cli_env):
    with Store() as store:
        store.save_raw(RawItem(source_id="s1", title="备份条目", url="https://example.com/backup"))
    result = CliRunner().invoke(cli, ["-d", "test-domain", "ops", "backup-db"])
    assert result.exit_code == 0
    assert "integrity=ok" in result.output
    backups = list((cli_env / "data" / "backups").glob("intel-test-domain-*.db"))
    assert len(backups) == 1
