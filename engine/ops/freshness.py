"""数据新鲜度检查：采集、评分状态、导出产物与待评分积压。"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from engine.config import settings
from engine.store import Store
from engine.timeutil import business_now, business_today, local_naive_now, parse_local_naive

logger = logging.getLogger(__name__)


def _export_status(max_age_hours: float) -> tuple[str | None, int | None, list[str]]:
    """读取 data/intel-data.json，返回 (generated_at, count, problems)。"""
    problems: list[str] = []
    export_path = settings.project_root / "data" / "intel-data.json"
    if not export_path.exists():
        return None, None, ["导出文件 data/intel-data.json 不存在"]
    try:
        data = json.loads(export_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, None, [f"导出文件不可读或格式无效：{exc}"]
    if not isinstance(data, dict):
        return None, None, ["导出文件格式无效"]
    generated_at = data.get("generated_at")
    count = data.get("count")
    last_count = count if isinstance(count, int) else None
    if not generated_at:
        problems.append("导出文件缺少 generated_at")
        return None, last_count, problems
    try:
        generated = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
    except ValueError:
        problems.append("导出文件 generated_at 无法解析")
        return str(generated_at), last_count, problems
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    age_hours = round((business_now() - generated).total_seconds() / 3600, 1)
    if age_hours > max_age_hours:
        problems.append(f"导出已 {age_hours}h 未更新（阈值 {max_age_hours}h）")
    return str(generated_at), last_count, problems


def check_freshness(
    domain: str,
    max_age_hours: int = 8,
    now: datetime | None = None,
    max_export_age_hours: float | None = None,
) -> dict:
    """返回健康检查结果；healthy=False 表示需要告警。"""
    current_local = local_naive_now()
    if now is not None:
        parsed_now = parse_local_naive(now)
        if parsed_now is not None:
            current_local = parsed_now
    with Store() as store:
        stats = store.get_stats(domain)
        last_pipe = store.get_last_pipe_run(domain)
        scoring_state = store.get_scoring_state(domain)
        unscored_count = store.get_unscored_count(domain, settings.score_window_days)

    last_fetch_raw = stats.get("last_fetch_time")
    last_fetch = parse_local_naive(last_fetch_raw)
    age_hours = None
    if last_fetch is not None:
        age_hours = round((current_local - last_fetch).total_seconds() / 3600, 1)

    fetch_errors = int(stats.get("last_fetch_errors") or 0)
    pipe_error = (last_pipe or {}).get("error") if last_pipe else None
    problems: list[str] = []

    if last_fetch is None:
        problems.append("没有采集记录")
    elif age_hours is not None and age_hours > max_age_hours:
        problems.append(f"最近采集已 {age_hours}h（阈值 {max_age_hours}h）")
    if pipe_error:
        problems.append(f"最近 pipe 失败：{pipe_error}")
    if fetch_errors >= 3:
        problems.append(f"最近一次采集失败 {fetch_errors} 个信源")

    if scoring_state and scoring_state.get("last_status") == "failed":
        failures = scoring_state.get("consecutive_failures", 0) or 0
        detail = scoring_state.get("last_error") or "未知错误"
        problems.append(f"评分任务失败（连续 {failures} 次）：{detail}")
    if unscored_count >= settings.unscored_warn_threshold and unscored_count > 0:
        problems.append(f"待评分积压 {unscored_count} 条（阈值 {settings.unscored_warn_threshold}）")

    export_age_limit = (
        settings.export_max_age_hours if max_export_age_hours is None else max_export_age_hours
    )
    last_export_at, last_export_count, export_problems = _export_status(export_age_limit)
    problems.extend(export_problems)

    return {
        "domain": domain,
        "healthy": not problems,
        "last_fetch_time": last_fetch_raw,
        "age_hours": age_hours,
        "max_age_hours": max_age_hours,
        "last_pipe_at": stats.get("last_pipe_at"),
        "pipe_error": pipe_error,
        "fetch_errors": fetch_errors,
        "problems": problems,
        "unscored_count": unscored_count,
        "last_scoring_status": (scoring_state or {}).get("last_status"),
        "last_scoring_error": (scoring_state or {}).get("last_error"),
        "consecutive_scoring_failures": (scoring_state or {}).get("consecutive_failures", 0) or 0,
        "last_scoring_success_at": (scoring_state or {}).get("last_success_at"),
        "last_export_at": last_export_at,
        "last_export_count": last_export_count,
    }


def run_freshness_check(domain: str, max_age_hours: int = 8, notify: bool = False) -> dict:
    """检查并按天去重发送告警。返回检查结果。"""
    result = check_freshness(domain, max_age_hours=max_age_hours)
    if result["healthy"]:
        logger.info("[%s] 数据新鲜度正常：最近采集 %s", domain, result["last_fetch_time"])
        return result

    logger.warning("[%s] 数据新鲜度异常：%s", domain, "；".join(result["problems"]))
    if not notify:
        return result

    state_path = settings.project_root / "data" / "freshness_state.json"
    today = business_today().isoformat()
    state: dict = {}
    try:
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        state = {}

    if state.get("last_alert_date") == today:
        logger.info("[%s] 今日已告警过，跳过重复发送", domain)
        return result

    from engine.output.notifier import notify_freshness

    if notify_freshness(domain, result):
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps({"last_alert_date": today, "domain": domain, "problems": result["problems"]},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return result
