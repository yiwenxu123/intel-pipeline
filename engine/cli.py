"""CLI 入口：用 click 构建命令行工具。"""

from __future__ import annotations

import json
import logging
import sys

import click
from rich.console import Console
from rich.table import Table

# Windows 控制台/调度任务默认编码为 GBK，无法编码 emoji（如 🚀），
# 导致 api 等命令在无 TTY 环境崩溃（UnicodeEncodeError）。
# 强制 stdout/stderr 使用 UTF-8，避免 emoji 编码问题。
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# force_terminal=False + no_color=True：无 TTY（SSH/调度任务/管道）时安全降级，
# 不依赖终端宽度/颜色检测，避免 rich 在非交互环境抛异常。
console = Console(force_terminal=False, no_color=True)


def _setup_logging(verbose: bool):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


@click.group()
@click.option("-v", "--verbose", is_flag=True, help="详细日志")
@click.option("-d", "--domain", default=None, help="领域名称（默认读配置）")
def cli(verbose: bool, domain: str | None):
    """Intel Pipeline — 可配置的行业情报引擎。"""
    _setup_logging(verbose)
    if domain:
        from engine.config import settings
        settings.domain = domain
        # 确保 db_path 与 domain 同步（model_post_init 只在初始化时调用一次）
        settings.db_path = f"data/intel-{domain}.db"


@cli.command()
@click.option("--max-workers", default=4, help="并发采集数")
def fetch(max_workers: int):
    """采集：拉取所有信源，去重后存入数据库（无时间过滤）。"""
    from engine.domain import load_domain
    from engine.fetcher.runner import fetch_all
    from engine.store import Store

    domain = load_domain()
    store = Store()
    result = fetch_all(domain, store, max_workers=max_workers)
    store.close()

    items = result.new_items
    console.print(f"\n✅ 采集完成：新增 [bold green]{len(items)}[/] 条 | "
                  f"信源 [bold]{result.sources_success}/{result.sources_total}[/] 成功 | "
                  f"耗时 {result.duration_seconds}s")

    if result.errors:
        console.print(f"\n⚠️  [bold yellow]{len(result.errors)}[/] 个信源采集失败：")
        err_table = Table(show_header=True)
        err_table.add_column("信源", style="red", width=20)
        err_table.add_column("错误类型", style="dim", width=12)
        err_table.add_column("错误信息")
        for err in result.errors:
            err_table.add_row(err.source_id, err.error_type, err.error[:80])
        console.print(err_table)

    if items:
        table = Table(title="最新采集（前 10 条）")
        table.add_column("来源", style="cyan", width=15)
        table.add_column("日期", style="dim", width=12)
        table.add_column("标题", style="white")
        for item in items[:10]:
            date = item.published.strftime("%m-%d") if item.published else "无日期"
            table.add_row(item.source_id, date, item.title[:55])
        console.print(table)


@cli.command()
@click.option("--window-days", default=None, type=click.IntRange(1, 365), help="覆盖本次未评分条目的窗口天数")
def filter(window_days: int | None):
    """筛选：对窗口期内未评分条目做 LLM 筛选，失败时不写占位评分并返回非零。"""
    import time
    from engine.config import settings
    from engine.domain import load_domain
    from engine.filter.llm_client import get_usage, reset_usage
    from engine.filter.runner import filter_and_score
    from engine.store import Store

    domain = load_domain()
    window = window_days or settings.score_window_days
    filter_start = time.time()

    reset_usage()

    with Store() as store:
        unscored_total = store.get_unscored_count(domain.name, window)
        items = store.get_unscored_items(domain.name, window, limit=max(unscored_total, 1))

        if not items:
            store.record_scoring_result(domain.name, "empty")
            console.print(f"✅ 最近 {window} 天内没有待筛选的条目")
            return

        total_input = len(items)
        console.print(f"最近 {window} 天待筛选：{total_input} 条")

        try:
            scored_batch, _ = filter_and_score(items, domain, store)
            for si in scored_batch:
                raw_id = store.save_raw(si.raw)
                store.save_scored(raw_id, domain.name, si)
            total_saved = len(scored_batch)
            console.print(f"  评分完成：{total_saved} 条已写入")

            selected = store.get_selected(domain.name, take=20, min_score=5.5)
            filter_duration = time.time() - filter_start
            usage = get_usage()
            try:
                store.save_llm_usage(
                    domain.name, usage["calls"], usage["input_tokens"],
                    usage["output_tokens"], filter_duration, total_saved,
                    failed_calls=usage.get("failed_calls", 0),
                )
            except Exception as usage_err:
                console.print(f"⚠️  LLM 用量持久化失败：{usage_err}")
            store.record_scoring_result(domain.name, "ok")
        except Exception as e:
            filter_duration = time.time() - filter_start
            usage = get_usage()
            try:
                store.record_scoring_result(domain.name, "failed", str(e))
            except Exception:
                pass
            try:
                store.save_llm_usage(
                    domain.name, usage["calls"], usage["input_tokens"],
                    usage["output_tokens"], filter_duration, 0,
                    failed_calls=usage.get("failed_calls", 0),
                )
            except Exception:
                pass
            console.print(f"[red]❌ 筛选失败：{e}[/]")
            console.print("未写入任何占位评分；修复 LLM 配置/凭证后重试。")
            sys.exit(1)

    console.print(f"\n✅ 筛选完成：{total_saved} 条评分并入库，精选 {len(selected)} 条")
    console.print(f"   📊 统计：耗时 {filter_duration:.1f}s | LLM 调用 {usage['calls']} 次 | "
                  f"输入 {usage['input_tokens']} tokens | 输出 {usage['output_tokens']} tokens | "
                  f"精选率 {len(selected)/max(total_saved,1)*100:.0f}%")

    if selected:
        table = Table(title="精选条目（≥6.0 分）")
        table.add_column("分数", style="bold", width=6)
        table.add_column("分类", style="cyan", width=10)
        table.add_column("标题", style="white")
        table.add_column("理由", style="dim", max_width=40)
        for item in selected[:15]:
            table.add_row(
                f"{item['score']:.1f}",
                item.get('category', ''),
                item['title'][:50],
                (item.get('takeaway') or item.get('reason') or '')[:40],
            )
        console.print(table)


@cli.command()
@click.option("--date", default=None, help="日期 YYYY-MM-DD（默认昨日）")
def report(date: str | None):
    """日报：生成情报简报（Markdown + JSON），默认昨日。"""
    from engine.domain import load_domain
    from engine.models import ScoredItem
    from engine.output.report import generate_report, save_report, compute_trend_text
    from engine.store import Store
    from engine.timeutil import business_yesterday

    domain = load_domain()

    report_date = date or business_yesterday().isoformat()

    with Store() as store:
        rows = store.get_selected(domain.name, take=100, min_score=5.5, published_date=report_date)
        if not rows:
            console.print(f"⚠️  {report_date} 没有精选条目，请先运行 [bold]intel filter[/]")
            return

        items = []
        for r in rows:
            from engine.models import RawItem
            raw = RawItem(
                source_id=r["source_id"],
                title=r["title"],
                url=r["url"],
                content=r.get("content", ""),
                published=r.get("published"),
            )
            tags_val = json.loads(r.get("tags", "[]")) if isinstance(r.get("tags"), str) else (r.get("tags") or [])
            entities_val = json.loads(r.get("entities", "[]")) if isinstance(r.get("entities"), str) else (r.get("entities") or [])
            key_points_val = json.loads(r.get("key_points", "[]")) if isinstance(r.get("key_points"), str) else (r.get("key_points") or [])
            items.append(ScoredItem(
                raw=raw,
                score=r["score"],
                category=r.get("category", ""),
                tags=tags_val,
                summary=r.get("summary", ""),
                key_points=key_points_val,
                reason=r.get("reason", ""),
                entities=entities_val,
                title_display=r.get("title_display", "") or "",
                headline=r.get("headline", "") or "",
                lead=r.get("lead", "") or "",
                takeaway=r.get("takeaway", "") or "",
                insight_type=r.get("insight_type", "fact") or "fact",
                content_type=r.get("content_type", "news") or "news",
            ))

        stats = store.get_stats(domain.name)
        trend_text = compute_trend_text(store, domain.name)
        report = generate_report(
            items, domain, total_fetched=stats.get("total_fetched", 0),
            trend_text=trend_text, date=report_date,
        )
        md_path, json_path = save_report(report)

    console.print("\n✅ 日报已生成：")
    console.print(f"   📄 {md_path}")
    console.print(f"   📊 {json_path}")


@cli.command("export-intel")
@click.option("--days", default=2, help="导出最近 N 天发布的精选条目")
@click.option("--min-score", default=5.5, help="最低分数")
@click.option("--take", default=200, help="最多导出条数")
@click.option("--project", "project_id", default="", help="内容项目 ID（多项目路由用）")
@click.option("--account", "account_id", default="", help="账号 ID（多账号路由用）")
@click.option("--output", default=None, help="输出路径（默认 data/intel-data.json）")
def export_intel(days: int, min_score: float, take: int, project_id: str, account_id: str,
                 output: str | None):
    """导出精选条目为 intel-data.json（供内容运营agent IntelPipelineSource 摄入）。"""
    from pathlib import Path

    from engine.domain import load_domain
    from engine.ops.export_intel import export_intel_data

    domain = load_domain()
    payload, out_path = export_intel_data(
        domain.name,
        days=days,
        min_score=min_score,
        take=take,
        output=Path(output) if output else None,
        project_id=project_id,
        account_id=account_id,
    )
    console.print(f"✅ 已导出 {payload['count']} 条精选（≥{min_score} 分，近 {days} 天）→ {out_path}")
    if payload["count"] == 0:
        console.print("⚠️  导出为空：请确认 filter 已产出达标条目，或降低 --min-score")


@cli.command("quality-review")
@click.option("--take", default=20, help="抽样条数")
@click.option("--days", default=7, help="最近 N 天")
@click.option("--min-score", default=6.0, help="最低分数（无精选时可降到 4.0 审分布）")
@click.option("--output", default=None, help="输出 Markdown 路径（默认 data/reports/）")
def quality_review(take: int, days: int, min_score: float, output: str | None):
    """质量验收：导出近期精选条目供人工审阅（新领域上线 / 调 prompt 后用）。"""
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from engine.config import settings
    from engine.domain import load_domain
    from engine.store import Store

    domain = load_domain()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    with Store() as store:
        rows = store.get_scored_for_review(
            domain.name, since=cutoff, take=take, min_score=min_score,
        )

    if not rows:
        console.print(f"⚠️  最近 {days} 天无 ≥{min_score} 分条目，请先运行 pipe 或降低 --min-score")
        return

    lines = [
        f"# {domain.name} 质量验收抽样",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 抽样范围：最近 {days} 天，Top {len(rows)} 条（≥{min_score} 分）",
        "- 验收标准：误报率 < 20%（与中非/领域主题无关、无具体事实视为误报）",
        "",
        "## 条目清单",
        "",
    ]
    for i, row in enumerate(rows, 1):
        lines.extend([
            f"### {i}. [{row.get('score', 0):.1f}] {row.get('title_display') or row.get('title', '')}",
            "",
            f"- **分类**：{row.get('category', '')}",
            f"- **信源**：{row.get('source_id', '')}",
            f"- **摘要**：{row.get('summary', '')}",
            f"- **理由**：{row.get('reason', '')}",
            f"- **链接**：{row.get('url', '')}",
            "- **验收**：[ ] 通过  [ ] 误报  [ ] 待观察",
            "",
        ])

    lines.extend([
        "## 验收结论",
        "",
        "- 误报数：__ / " + str(len(rows)),
        "- 是否调整 scoring.md：[ ] 是  [ ] 否",
        "- 备注：",
        "",
    ])

    content = "\n".join(lines)
    out_path = Path(output) if output else (
        settings.project_root / settings.report_dir / f"quality-{domain.name}-{datetime.now().strftime('%Y-%m-%d')}.md"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")

    table = Table(title=f"质量验收抽样（{len(rows)} 条）")
    table.add_column("#", width=3)
    table.add_column("分", width=5)
    table.add_column("分类", width=12)
    table.add_column("标题")
    for i, row in enumerate(rows, 1):
        table.add_row(
            str(i),
            f"{row.get('score', 0):.1f}",
            row.get("category", ""),
            (row.get("title_display") or row.get("title", ""))[:50],
        )
    console.print(table)
    console.print(f"\n✅ 验收报告已保存：{out_path}")


@cli.command("quality-metrics")
def quality_metrics():
    """输出内部产品级 DoD 质量指标。"""
    from engine.domain import load_domain
    from engine.ops.quality_metrics import compute_quality_metrics, DOD_TARGETS
    from engine.store import Store

    domain = load_domain()
    with Store() as store:
        m = compute_quality_metrics(domain.name, store)

    metrics = m["metrics"]
    dod = m["dod"]
    table = Table(title=f"{domain.name} 质量指标（DoD）")
    table.add_column("指标", style="cyan")
    table.add_column("当前", justify="right")
    table.add_column("目标", justify="right")
    table.add_column("状态", justify="center")

    def _status(ok: bool | None) -> str:
        if ok is None:
            return "—"
        return "[green]✅[/]" if ok else "[red]❌[/]"

    table.add_row("待评分积压", str(metrics["unscored_count"]), f"< {DOD_TARGETS['unscored_count']}", _status(dod["D1_unscored_ok"]))
    table.add_row("简报覆盖率", f"{metrics['briefing_coverage_pct']}%", f"≥ {DOD_TARGETS['briefing_coverage_pct']}%", _status(dod["D2_briefing_ok"]))
    pipe = metrics["pipe_7d"]
    table.add_row("7日pipe成功率", f"{pipe['success_rate_pct']}% ({pipe['success_runs']}/{pipe['total_runs']})", f"≥ {DOD_TARGETS['pipe_success_rate_pct']}%", _status(dod["D4_pipe_ok"]))
    table.add_row("最近采集失败", str(metrics["last_fetch_errors"]), f"< {DOD_TARGETS['fetch_errors_per_run']}", _status(dod["D5_last_fetch_errors_ok"]))
    table.add_row("API Token", "已配置" if dod["D8_api_token"] else "未配置", "建议配置", _status(dod["D8_api_token"]))
    console.print(table)
    fb = metrics["feedback_7d"]
    console.print(f"\n精选 {metrics['selected_count']} | 简报 {metrics['briefing_with_headline']} | 规则拒绝 {metrics['rule_rejected_count']}")
    console.print(f"反馈 7天：{fb['total']} 次（👍 {fb['upvotes']} / 👎 {fb['downvotes']}）")


@cli.command("refetch-fulltext")
@click.option("--source", "source_id", default=None, help="信源 ID（如 ageclub_web）")
@click.option("--url-pattern", default=None, help="URL 包含的子串（如 ageclub.net）")
@click.option("--limit", default=200, help="最多处理条数")
@click.option("--workers", default=3, help="并发数")
def refetch_fulltext(source_id: str | None, url_pattern: str | None, limit: int, workers: int):
    """批量重抓原文全文（修复脏数据或站点适配更新后刷新）。"""
    from engine.ops.refetch_full_text import refetch_full_text

    stats = refetch_full_text(
        source_id=source_id,
        url_pattern=url_pattern,
        limit=limit,
        max_workers=workers,
    )
    cleared = stats.get("cleared", 0)
    console.print(
        f"✅ 全文重抓完成：{stats['ok']} 成功 / {cleared} 清除脏数据 / "
        f"{stats['skipped']} 跳过 / {stats['failed']} 失败（共 {stats['total']} 条）"
    )


@cli.command("briefing-backfill")
@click.option("--days", default=30, help="回溯天数")
@click.option("--limit", default=50, help="每批最多处理条数")
@click.option("--dry-run", is_flag=True, help="仅统计待补全条数")
def briefing_backfill(days: int, limit: int, dry_run: bool):
    """为历史精选条目补全简报字段（headline/lead/takeaway）。"""
    from engine.domain import load_domain
    from engine.ops.briefing_backfill import backfill_briefings, count_needing_briefing
    from engine.store import Store

    domain = load_domain()
    with Store() as store:
        pending = count_needing_briefing(store, domain.name, days=days)
        if dry_run:
            console.print(f"待补全简报：{pending} 条（最近 {days} 天精选）")
            return
        result = backfill_briefings(domain, store, days=days, limit=limit, dry_run=False)
    console.print(f"✅ 简报补全：更新 {result['updated']}/{result['pending']} 条")
    if pending > result["updated"]:
        console.print(f"   仍有 {pending - result['updated']} 条待处理，可再次运行或提高 --limit")


@cli.command()
def preflight():
    """启动前检查：LLM 等必要配置。"""
    from engine.ops.preflight import run_preflight

    ok, errors = run_preflight()
    if ok:
        console.print("[green]✅ 配置检查通过[/]")
        return
    console.print("[red]❌ 配置检查失败：[/]")
    for e in errors:
        console.print(f"  • {e}")
    sys.exit(1)


@cli.group()
def ops():
    """运营工具：周报、积压消化等。"""


@ops.command("weekly-report")
@click.option("--notify", is_flag=True, help="推送飞书周报")
def ops_weekly_report(notify: bool):
    """生成运营周报（Markdown）。"""
    from engine.config import settings
    from engine.ops.weekly_report import notify_weekly_report, save_weekly_report

    path, _ = save_weekly_report(settings.domain)
    console.print(f"✅ 周报已保存：{path}")
    if notify:
        if notify_weekly_report(settings.domain):
            console.print("✅ 已推送飞书")
        else:
            console.print("⚠️  未配置 INTEL_NOTIFY_WEBHOOK，跳过推送")


@ops.command("freshness-check")
@click.option("--max-age-hours", default=8, type=int, help="允许的最大采集间隔（小时）")
@click.option("--notify/--no-notify", default=False, help="异常时推送飞书")
def ops_freshness_check(max_age_hours: int, notify: bool):
    """检查数据新鲜度；异常时返回非零退出码。"""
    from engine.config import settings
    from engine.ops.freshness import run_freshness_check

    result = run_freshness_check(settings.domain, max_age_hours=max_age_hours, notify=notify)
    if result["healthy"]:
        console.print(
            f"✅ 数据新鲜度正常：最近采集 {result.get('last_fetch_time')}"
            f"（{result.get('age_hours')}h 前）"
        )
        return
    console.print("[red]❌ 数据新鲜度异常：[/]")
    for problem in result.get("problems", []):
        console.print(f"  • {problem}")
    sys.exit(1)


@ops.command("digest-backlog")
@click.option("--target", default=50, help="目标待评分数")
@click.option("--max-runs", default=10, help="最多运行 pipe 次数")
def ops_digest_backlog(target: int, max_runs: int):
    """循环运行 pipe 直至待评分低于目标。"""
    from engine.domain import load_domain
    from engine.pipeline import run_full_pipeline
    from engine.store import Store

    domain = load_domain()
    for i in range(max_runs):
        with Store() as store:
            n = store.get_unscored_count(domain.name)
        console.print(f"[{i + 1}/{max_runs}] 待评分 {n} 条")
        if n < target:
            console.print(f"✅ 积压已低于 {target}")
            return
        result = run_full_pipeline(domain, notify=False)
        if result.error:
            console.print(f"[red]pipe 失败：{result.error}[/]")
            sys.exit(1)
    console.print(f"[yellow]已达最大运行次数 {max_runs}，请稍后继续[/]")


@ops.command("backup-db")
@click.option("--retention-days", default=14, type=click.IntRange(1, 3650), help="备份保留天数")
@click.option("--output-dir", default=None, type=click.Path(file_okay=False), help="备份输出目录（默认 data/backups）")
def ops_backup_db(retention_days: int, output_dir: str | None):
    """在线备份当前领域 SQLite 数据库并校验完整性。"""
    from pathlib import Path
    from engine.ops.backup import backup_database

    try:
        target, integrity, removed = backup_database(
            output_dir=Path(output_dir) if output_dir else None,
            retention_days=retention_days,
        )
    except Exception as e:
        raise click.ClickException(f"备份失败：{e}") from e
    console.print(f"✅ 数据库备份完成：{target}（integrity={integrity}，清理旧备份 {len(removed)} 个）")


@ops.command("clear-placeholder-scores")
@click.option("--since", required=True, help="起始时间（ISO，如 2026-12-03T00:00:00）")
@click.option("--until", default=None, help="结束时间（ISO，不含；默认当前时刻）")
@click.option("--apply", "do_apply", is_flag=True, help="确认删除匹配的占位评分（默认 dry-run）")
def ops_clear_placeholder_scores(since: str, until: str | None, do_apply: bool):
    """清理故障期间的占位评分（score=5.0 且 category=uncategorized）。"""
    from engine.domain import load_domain
    from engine.ops.repair import clear_placeholder_scores
    from engine.store import Store

    domain = load_domain()
    try:
        with Store() as store:
            result = clear_placeholder_scores(store, domain.name, since, until, apply=do_apply)
    except Exception as e:
        raise click.ClickException(f"占位评分清理失败：{e}") from e
    console.print(
        f"匹配占位评分 {result['matched']} 条（{result['since']} ~ {result['until']}）；"
        f"已删除 {result['deleted']} 条"
    )
    for sample in result["samples"]:
        console.print(f"  - id={sample['id']} raw_id={sample['raw_id']} {sample['created_at']} {sample['title']}")
    if not do_apply:
        console.print("当前为 dry-run，未修改数据库；确认后加 --apply。")
    elif result["audit_path"]:
        console.print(f"审计文件：{result['audit_path']}")


@cli.command()
def api():
    """API：启动 REST API 服务。"""
    from engine.output.api import start_api
    console.print("🚀 启动 API 服务...")
    start_api()


@cli.command()
@click.option("--max-time", default=600, help="管道最大执行时间（秒），超时自动终止（默认 600s）")
def pipe(max_time: int):
    """完整流水线：fetch → filter → report → notify 一键执行。"""
    import threading
    from engine.domain import load_domain
    from engine.ops.preflight import run_preflight
    from engine.pipeline import run_full_pipeline

    ok, errors = run_preflight()
    if not ok:
        console.print("[red]❌ 配置检查失败，请先修复：[/]")
        for e in errors:
            console.print(f"  • {e}")
        sys.exit(1)

    domain = load_domain()
    console.print(f"🔄 执行 [{domain.name}] 完整流水线（超时限制 {max_time}s）...\n")

    # 超时看门狗
    timeout_occurred = threading.Event()

    def _timeout_killer():
        timeout_occurred.set()
        console.print(f"[red]❌ 管道执行超时（{max_time}s），已强制终止[/]")
        import os
        os._exit(1)

    timer = threading.Timer(max_time, _timeout_killer)
    timer.daemon = True
    timer.start()

    try:
        result = run_full_pipeline(domain)
    finally:
        timer.cancel()

    if result.error:
        console.print(f"❌ 管道失败: {result.error}")

    # 采集结果
    if result.fetch:
        fr = result.fetch
        console.print(f"✅ 采集: 新增 {len(fr.new_items)} 条 | "
                      f"信源 {fr.sources_success}/{fr.sources_total} | "
                      f"耗时 {fr.duration_seconds}s")
        if fr.errors:
            for err in fr.errors:
                console.print(f"   ⚠️  {err.source_id}: {err.error}")

    # 筛选结果
    if result.filter:
        flt = result.filter
        pre_info = ""
        if flt.pre_filter_skipped:
            pre_info = f" | 规则过滤 {flt.pre_filter_skipped} 条"
        parse_info = ""
        if flt.json_parse_failures or flt.retry_success:
            parse_info = (
                f" | 解析失败 {flt.json_parse_failures} 条"
                f" | 重试成功 {flt.retry_success} 条"
            )
        console.print(
            f"✅ 筛选: {flt.scored_total} 条评分"
            f"{pre_info}{parse_info} | 耗时 {result.duration_seconds:.1f}s"
        )

    # 日报
    if result.report_path:
        console.print(f"✅ 日报: {result.report_path}")

    # 推送
    if result.notified:
        console.print("✅ 推送: 已发送")

    if result.error:
        console.print(f"\n❌ 流水线执行失败，总耗时 {result.duration_seconds}s")
        sys.exit(1)
    console.print(f"\n🎉 流水线执行完毕！总耗时 {result.duration_seconds}s")


# ── 自动进化命令组 ──

@cli.group()
def evolve():
    """自动进化：信源质量分析、评分校准、关键词扩展。"""
    pass


@evolve.command()
@click.option("--days", default=7, help="分析天数")
def sources(days: int):
    """信源质量分析。"""
    from engine.config import settings
    from engine.evolution.source_analyzer import save_source_report, analyze_source_quality
    domain = settings.domain
    path = save_source_report(domain, days)
    console.print(f"✅ 信源质量报告已生成: {path}")

    data = analyze_source_quality(domain, days)
    unhealthy = [s for s in data["sources"] if s["status"] in ("ineffective", "dormant")]
    if unhealthy:
        console.print(f"\n⚠️  {len(unhealthy)} 个信源连续 {days} 天无有效产出，建议检查：")
        for s in unhealthy:
            console.print(f"  - [bold]{s['source_id']}[/] ({s['status']}): 采集 {s['total']} 条，精选 0 条")


@evolve.command(name="scoring")
@click.option("--days", default=7, help="分析天数")
def evolve_scoring(days: int):
    """评分分析。"""
    from engine.config import settings
    from engine.evolution.scoring_calibrator import save_scoring_report, suggest_adjustments
    domain = settings.domain
    path = save_scoring_report(domain, days)
    console.print(f"✅ 评分分析报告已生成: {path}")

    suggestions = suggest_adjustments(domain, days)
    if suggestions:
        console.print("\n📋 调整建议：")
        for s in suggestions:
            console.print(f"  • {s}")


@evolve.command()
@click.option("--days", default=7, help="分析天数")
@click.option("--apply", "do_apply", is_flag=True, help="直接追加到 keywords.yaml（跳过验证，需人工确认）")
@click.option("--stage", is_flag=True, default=False, help="暂存建议供人工审核（默认只报告）")
def keywords(days: int, do_apply: bool, stage: bool):
    """关键词扩展分析。默认只报告；应用/暂存需显式指定。"""
    from engine.config import settings
    from engine.evolution.keyword_expander import save_keyword_report, suggest_new_keywords, suggest_keywords_yaml
    domain = settings.domain
    path = save_keyword_report(domain, days)
    console.print(f"✅ 关键词分析报告已生成: {path}")

    suggestions = suggest_new_keywords(domain, days)
    if suggestions:
        console.print(f"\n📋 建议新增 {len(suggestions)} 个关键词：")
        for kw in suggestions:
            console.print(f"  - {kw}")

        if do_apply:
            # 直接应用模式
            yaml_text = suggest_keywords_yaml(domain, days)
            if yaml_text:
                kw_path = settings.project_root / "domains" / domain / "keywords.yaml"
                console.print(f"\n将追加到 {kw_path}：")
                console.print(yaml_text)
                if click.confirm("确认追加？"):
                    with open(kw_path, "a", encoding="utf-8") as f:
                        f.write("\n" + yaml_text + "\n")
                    console.print(f"✅ 已追加到 {kw_path}")
                else:
                    console.print("已取消")
        elif stage:
            # 暂存验证模式（默认）
            from engine.evolution.keyword_staging import stage_suggestions
            stage_suggestions(domain, suggestions)
            console.print(f"\n📦 {len(suggestions)} 个关键词已暂存，下次管道执行时自动验证效果")
            console.print("   验证逻辑：暂存关键词参与采集过滤 → 对比通过率 → 自动合并或回滚")
    else:
        console.print("✅ 未发现新的关键词建议")


@evolve.command(name="all")
@click.option("--days", default=7, help="分析天数")
def evolve_all(days: int):
    """运行所有进化分析。"""
    from engine.config import settings
    from engine.evolution.source_analyzer import save_source_report
    from engine.evolution.scoring_calibrator import save_scoring_report
    from engine.evolution.keyword_expander import save_keyword_report

    domain = settings.domain
    console.print(f"🔄 运行 {domain} 领域的进化分析...")

    path1 = save_source_report(domain, days)
    console.print(f"  ✅ 信源质量: {path1}")

    path2 = save_scoring_report(domain, days)
    console.print(f"  ✅ 评分分析: {path2}")

    path3 = save_keyword_report(domain, days)
    console.print(f"  ✅ 关键词分析: {path3}")

    # 只生成报告，不自动写入 keywords.yaml。应用需显式 evolve keywords --apply 并人工确认。
    console.print("  ℹ️ 进化分析只生成报告；如需应用关键词，请运行 evolve keywords --apply")

    try:
        from engine.evolution.source_analyzer import analyze_source_quality
        dormant = [s for s in analyze_source_quality(domain, days)["sources"] if s["status"] == "dormant"]
        if dormant:
            for s in dormant:
                console.print(f"  \u26a0\ufe0f 休眠信源: {s['source_id']}（{s['total']}条采集，0精选）")
    except Exception as e:
        console.print(f"  \u26a0\ufe0f 信源检测失败: {e}")

    console.print("\n🎉 进化分析完成！")


@evolve.command()
def lifecycle():
    """查看信源生命周期状态（产出率追踪 + 降级记录）。"""
    from engine.config import settings
    from engine.evolution.source_lifecycle import get_lifecycle_status
    domain = settings.domain

    statuses = get_lifecycle_status(domain)
    if not statuses:
        console.print(f"暂无 {domain} 的信源度量数据。运行 pipe 后自动生成。")
        return

    table = Table(title=f"{domain} 信源生命周期")
    table.add_column("信源", style="cyan", width=20)
    table.add_column("状态", width=10)
    table.add_column("跟踪天数", justify="right", width=8)
    table.add_column("总采集", justify="right", width=8)
    table.add_column("总精选", justify="right", width=8)
    table.add_column("平均产出率", justify="right", width=10)
    table.add_column("最近日期", width=12)

    status_style = {
        "excellent": "[bold green]优秀[/]",
        "healthy": "[green]健康[/]",
        "low": "[yellow]低效[/]",
        "critical": "[red]危险[/]",
    }

    for s in statuses:
        table.add_row(
            s["source_id"],
            status_style.get(s["status"], s["status"]),
            str(s["days_tracked"]),
            str(s["total_fetched"]),
            str(s["total_selected"]),
            f"{s['avg_yield']*100:.1f}%",
            s["last_date"] or "",
        )
    console.print(table)


@evolve.command()
@click.argument("source_id")
def restore(source_id):
    """恢复被自动降级的信源。"""
    from engine.config import settings
    from engine.evolution.source_lifecycle import restore_source
    domain = settings.domain

    if restore_source(domain, source_id):
        console.print(f"✅ 信源 {source_id} 已恢复，下次采集将重新启用")
    else:
        console.print(f"⚠️  信源 {source_id} 未找到或不是自动降级的")


if __name__ == "__main__":
    cli()
