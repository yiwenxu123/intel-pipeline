"""数据恢复维护工具测试：在线备份与占位评分清理。"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from engine.models import RawItem, ScoredItem
from engine.ops.backup import backup_database
from engine.ops.repair import clear_placeholder_scores


def test_backup_database_online_copy_integrity_and_retention(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(str(source))
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES ('hello')")
    conn.commit()
    conn.close()
    out = tmp_path / "backups"
    now = datetime.now(timezone.utc)
    first, integrity, removed = backup_database(
        domain="test-domain", db_path=source, output_dir=out, retention_days=14, now=now,
    )
    assert integrity == "ok"
    assert first.exists()
    with sqlite3.connect(str(first)) as copy:
        assert copy.execute("SELECT v FROM t").fetchone()[0] == "hello"
    old = out / "intel-test-domain-20000101-000000.db"
    old.write_text("old", encoding="utf-8")
    old_ts = time.time() - 30 * 86400
    os.utime(old, (old_ts, old_ts))
    second, integrity, removed = backup_database(
        domain="test-domain", db_path=source, output_dir=out, retention_days=14,
        now=now + timedelta(seconds=1),
    )
    assert integrity == "ok" and second.exists()
    assert old in removed and not old.exists()


def _seed_scored(store, domain, url, score, category, created_at):
    raw = RawItem(source_id="s1", title=url, url=url, content="正文")
    rid = store.save_raw(raw)
    scored = ScoredItem(raw=raw, score=score, category=category, summary="摘要")
    sid = store.save_scored(rid, domain, scored)
    store.conn.execute("UPDATE scored_items SET created_at = ? WHERE id = ?", (created_at, sid))
    store.conn.commit()
    return rid, sid


def test_clear_placeholder_scores_dry_run_then_apply(store, tmp_path):
    a_rid, a_id = _seed_scored(store, "test-domain", "https://e.com/a", 5.0, "uncategorized", "2026-12-10T10:00:00")
    b_rid, b_id = _seed_scored(store, "test-domain", "https://e.com/b", 5.0, "uncategorized", "2026-12-01T10:00:00")
    _seed_scored(store, "test-domain", "https://e.com/c", 0.0, "rejected", "2026-12-10T10:00:00")
    d_rid, d_id = _seed_scored(store, "test-domain", "https://e.com/d", 5.0, "uncategorized", "2026-12-11T10:00:00")

    dry = clear_placeholder_scores(
        store, "test-domain", "2026-12-03T00:00:00", "2027-01-03T00:00:00",
        apply=False, audit_root=tmp_path / "repairs",
    )
    assert dry["matched"] == 2
    assert dry["deleted"] == 0
    assert dry["audit_path"] is None
    assert len(dry["samples"]) == 2
    assert store.conn.execute("SELECT COUNT(*) c FROM scored_items").fetchone()["c"] == 4

    applied = clear_placeholder_scores(
        store, "test-domain", "2026-12-03T00:00:00", "2027-01-03T00:00:00",
        apply=True, audit_root=tmp_path / "repairs",
    )
    assert applied["deleted"] == 2
    remaining = {r["id"] for r in store.conn.execute("SELECT id FROM scored_items").fetchall()}
    assert remaining == {b_id, 3}
    assert a_id not in remaining and d_id not in remaining
    assert a_rid and b_rid and d_rid
    assert store.conn.execute("SELECT COUNT(*) c FROM raw_items").fetchone()["c"] == 4
    audit = json.loads(open(applied["audit_path"], encoding="utf-8").read())
    assert audit["deleted_count"] == 2
    assert sorted(audit["deleted_ids"]) == sorted([a_id, d_id])
    assert audit["action"] == "clear-placeholder-scores"
