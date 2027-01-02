"""统一任务执行器测试（不执行真实子进程/通知）。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from types import SimpleNamespace

from engine.ops.job_runner import run_job


def test_hourly_success_runs_steps_in_order_and_writes_log(tmp_path):
    calls = []

    def fake_runner(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0)

    code = run_job(
        "hourly", domain="test-domain", project_root=tmp_path, retention_days=30,
        now=datetime(2027, 1, 2, 3, 4, 5), runner=fake_runner, notify_fn=lambda **_: False,
    )
    assert code == 0
    assert len(calls) == 3
    assert calls[0][0][-4:] == ["-d", "test-domain", "fetch", "--max-workers"] or "fetch" in calls[0][0]
    assert [c[0][-1] for c in calls] == ["4", "filter", "export-intel"]
    assert all(c[1]["cwd"] == str(tmp_path) for c in calls)
    log_dir = tmp_path / "data" / "logs" / "jobs"
    log_path = log_dir / "hourly-20270102-030405.log"
    assert log_path.exists()
    assert "step 3/3" in log_path.read_text(encoding="utf-8")
    summary = json.loads((log_dir / "hourly-latest.json").read_text(encoding="utf-8"))
    assert summary["status"] == "ok"
    assert summary["exit_code"] == 0
    assert [s["step"] for s in summary["steps"]] == ["fetch --max-workers 4", "filter", "export-intel"]


def test_failure_stops_following_steps_and_notifies(tmp_path):
    calls = []
    notifications = []
    codes = iter([0, 2, 0])

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=next(codes))

    code = run_job(
        "hourly", domain="test-domain", project_root=tmp_path, retention_days=30,
        now=datetime(2027, 1, 2, 4, 5, 6), runner=fake_runner,
        notify_fn=lambda **kwargs: notifications.append(kwargs) or True,
    )
    assert code == 2
    assert len(calls) == 2  # filter 失败后不再 export
    assert len(notifications) == 1
    assert notifications[0]["step"] == "filter"
    assert notifications[0]["exit_code"] == 2
    summary = json.loads(
        (tmp_path / "data" / "logs" / "jobs" / "hourly-latest.json").read_text(encoding="utf-8")
    )
    assert summary["status"] == "failed"
    assert len(summary["steps"]) == 2
    assert ("/" in notifications[0]["log_path"]) or ("\\" in notifications[0]["log_path"])


def test_old_logs_are_cleaned(tmp_path):
    log_dir = tmp_path / "data" / "logs" / "jobs"
    log_dir.mkdir(parents=True)
    old_log = log_dir / "old.log"
    old_log.write_text("old", encoding="utf-8")
    old_ts = time.time() - 40 * 86400
    os.utime(old_log, (old_ts, old_ts))

    def fake_runner(cmd, **kwargs):
        return SimpleNamespace(returncode=0)

    code = run_job(
        "backup", domain="test-domain", project_root=tmp_path, retention_days=30,
        now=datetime(2027, 1, 2, 4, 5, 6), runner=fake_runner, notify_fn=lambda **_: False,
    )
    assert code == 0
    assert not old_log.exists()
