"""统一任务执行器：按 job 顺序执行 CLI 步骤，写运行日志并返回真实退出码。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from engine.config import settings
from engine.timeutil import local_naive_now

JOBS: dict[str, list[list[str]]] = {
    "hourly": [["fetch", "--max-workers", "4"], ["filter"], ["export-intel"]],
    "pipe": [["pipe"], ["export-intel"]],
    "freshness": [["ops", "freshness-check", "--max-age-hours", "8", "--notify"]],
    "evolve": [["evolve", "all"]],
    "backup": [["ops", "backup-db", "--retention-days", "14"]],
}


def _cleanup_old_logs(log_dir: Path, retention_days: int, now_ts: float) -> None:
    cutoff = now_ts - retention_days * 86400
    for path in log_dir.glob("*.log"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def run_job(
    job: str,
    *,
    domain: str | None = None,
    project_root: Path | str | None = None,
    log_dir: Path | str | None = None,
    retention_days: int | None = None,
    now: datetime | None = None,
    runner: Callable[..., object] | None = None,
    notify_fn: Callable[..., bool] | None = None,
) -> int:
    """执行 job 并返回真实退出码；失败即停，后续步骤不执行。"""
    if job not in JOBS:
        raise ValueError(f"未知 job: {job}")
    domain = domain or settings.domain
    root = Path(project_root) if project_root else settings.project_root
    jobs_log_dir = Path(log_dir) if log_dir else root / "data" / "logs" / "jobs"
    jobs_log_dir.mkdir(parents=True, exist_ok=True)
    retention = settings.job_log_retention_days if retention_days is None else retention_days
    moment = now or local_naive_now()
    now_ts = time.time()
    _cleanup_old_logs(jobs_log_dir, retention, now_ts)
    stamp = moment.strftime("%Y%m%d-%H%M%S")
    log_path = jobs_log_dir / f"{job}-{stamp}.log"
    if log_path.exists():
        log_path = jobs_log_dir / f"{job}-{stamp}-{os.getpid()}.log"
    run = runner or subprocess.run
    steps: list[dict] = []
    overall = 0
    started_iso = moment.isoformat(timespec="seconds")
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")

    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"[job_runner] job={job} domain={domain} started={started_iso}\n")
        log.flush()
        for index, step in enumerate(JOBS[job], 1):
            cmd = [sys.executable, "-m", "engine.cli", "-d", domain, *step]
            log.write(f"\n===== step {index}/{len(JOBS[job])}: {' '.join(step)} =====\n")
            log.flush()
            step_start = time.time()
            try:
                proc = run(
                    cmd,
                    cwd=str(root),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    check=False,
                )
                exit_code = int(getattr(proc, "returncode", 1))
            except Exception as exc:  # runner 自身异常也必须让 job 失败
                exit_code = 1
                log.write(f"[job_runner] runner exception: {exc!r}\n")
            duration = round(time.time() - step_start, 2)
            steps.append({
                "step": " ".join(step),
                "exit_code": exit_code,
                "duration_seconds": duration,
            })
            log.write(f"\n[job_runner] step {' '.join(step)} exit_code={exit_code} duration={duration}s\n")
            log.flush()
            if exit_code != 0:
                overall = exit_code
                break
        finished = local_naive_now()
        log.write(f"\n[job_runner] job={job} result={'ok' if overall == 0 else 'failed'} exit_code={overall} finished={finished.isoformat(timespec='seconds')}\n")

    summary = {
        "job": job,
        "domain": domain,
        "status": "ok" if overall == 0 else "failed",
        "exit_code": overall,
        "started_at": started_iso,
        "finished_at": finished.isoformat(timespec="seconds"),
        "steps": steps,
        "log_path": str(log_path),
    }
    latest_path = jobs_log_dir / f"{job}-latest.json"
    tmp_path = latest_path.with_name(latest_path.name + ".tmp")
    tmp_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, latest_path)

    if overall != 0:
        failed_step = steps[-1]["step"] if steps else "unknown"
        try:
            if notify_fn is None:
                from engine.output.notifier import notify_job_failure
                notify_fn = notify_job_failure
            notify_fn(
                job=job,
                step=failed_step,
                exit_code=overall,
                log_path=str(log_path),
                domain=domain,
            )
        except Exception as exc:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"\n[job_runner] failure notification error: {exc!r}\n")
        try:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"[job_runner] failure notification attempted for step={failed_step}\n")
        except OSError:
            pass
    return overall


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Intel Pipeline 统一任务执行器")
    parser.add_argument("job", choices=sorted(JOBS))
    parser.add_argument("--domain", default=None, help="领域名（默认取 INTEL_DOMAIN）")
    args = parser.parse_args(argv)
    return run_job(args.job, domain=args.domain)


if __name__ == "__main__":
    raise SystemExit(main())
