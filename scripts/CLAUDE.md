# scripts/ — 运维脚本

> 启停、调度、备份与运维入口。引擎逻辑在 `engine/`，领域配置在 `domains/`。Windows 是当前唯一自动调度生产机。

## 当前脚本

| 脚本 | 用途 |
|---|---|
| `run-job.bat`（根目录） | 等价直接入口：激活 `.venv` 后调用 `python -m engine.ops.job_runner <job>`，传回真实退出码（计划任务实际经 `run.bat` 委托同一 runner） |
| `install-scheduler.bat` | 重建 Windows 计划任务（需管理员；先备份旧任务 XML，执行后核对 S4U/运行账户） |
| `win-api.bat` | 开机任务启动 API，输出重定向到 `data/api.log` |
| `run.bat`（根目录） | 手工入口；`hourly`/`pipe`/`freshness`/`evolve`/`backup` 委托 job runner |
| `scheduler.py` | 本地开发遗留 APScheduler，不用于 Windows 生产 |
| `start.sh` / `stop.sh` / `status.sh` | Mac/Linux 本地开发启停，端口映射已过时；生产不再使用 |
| `backup.sh` | 旧本地备份脚本；Windows 用 `ops backup-db` / `run-job.bat backup` |
| `werss-checkup.command` / `werss-qr-refresh.command` | WeRSS 采集健康巡检/二维码刷新（Mac 工具，按需公网登录） |

## 任务与端口

- API：`elderly-care` → `0.0.0.0:8900`（写接口需要 `INTEL_API_TOKEN`）。
- 任务：Hourly(:20) `hourly`、Daily(01:00) `pipe`、Freshness(08:00) `freshness`、Backup(02:30) `backup`、Evolve(周一 02:00) `evolve`、API-Boot（开机 SYSTEM）。
- job 顺序：`hourly` = fetch → filter → export-intel；`pipe` = pipe → export-intel；任一非零即停并写失败告警。
- 日志：`data/logs/jobs/<job>-<时间>.log`、`<job>-latest.json`；保留由 `INTEL_JOB_LOG_RETENTION_DAYS` 控制。
- API 日志：`data/api.log`；任务计划历史需在 Windows 启用 `Microsoft-Windows-TaskScheduler/Operational`。

## 常用命令

```batch
run.bat pipe
run.bat hourly
call run-job.bat freshness
python -m engine.cli -d elderly-care ops backup-db --retention-days 14
python -m engine.cli -d elderly-care filter --window-days 45
python -m engine.cli -d elderly-care ops clear-placeholder-scores --since "2026-12-03T00:00:00" --until "2027-01-03T00:00:00"
```

## 调度参数

- 采集窗口与评分窗口：`INTEL_SCORE_WINDOW_DAYS`（生产曾设为 3；补评时用 `filter --window-days N` 显式扩大）。
- 健康检查：`freshness-check --max-age-hours 8 --notify`；检查采集年龄、上次 pipe 错误、采集失败数、评分失败、导出过期/缺失、待评分积压。阈值：`INTEL_UNSCORED_WARN_THRESHOLD`（默认 100）、`INTEL_EXPORT_MAX_AGE_HOURS`（默认 2）。
- 自动降级：`INTEL_AUTO_DEGRADE_ENABLED=false` 时只记录候选，不改 `sources.yaml`。
- 领域暂停：`INTEL_PAUSED_DOMAINS` 仅影响旧 `start.sh` 与 `scheduler.py`；当前生产只运行 elderly-care。

## 数据恢复

见 [docs/OPERATIONS_SOP.md](../docs/OPERATIONS_SOP.md) 的“备份与数据恢复”。
