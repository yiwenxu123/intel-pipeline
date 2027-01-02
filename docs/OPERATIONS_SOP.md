# Intel Pipeline 运营 SOP（Windows 生产）

> 2027-01-02 起：**Windows 是唯一自动调度生产机**，Mac 仅用于开发、测试与评测。健康检查以数据库评分状态、导出新鲜度和任务日志为准。

## 1. 当前拓扑

| 项 | 值 |
|---|---|
| 项目目录 | `C:/Users/<WIN_USER>/Projects/intel-pipeline`（以实际部署为准） |
| 领域 / API | `elderly-care`，`0.0.0.0:8900`（写接口需要 `INTEL_API_TOKEN`） |
| 入口 | Windows 任务计划程序 → `run.bat <job>` → `python -m engine.ops.job_runner <job>`（`run-job.bat` 为等价直接入口，可手工调用） |
| 数据库 | `data/intel-elderly-care.db`（SQLite WAL） |
| 导出 | `data/intel-data.json`（仅成功链路更新） |
| 日志 | `data/logs/jobs/<job>-<时间>.log` 与 `<job>-latest.json`；API：`data/api.log` |
| 备份 | `data/backups/intel-elderly-care-<时间>.db` |

## 2. 任务表

| 任务 | 时间 | job | 动作 |
|---|---|---|---|
| IntelPipeline-Hourly | 每小时 :20 | `hourly` | fetch → filter → export-intel；filter 失败不会继续 export |
| IntelPipeline-Daily | 每天 01:00 | `pipe` | 完整 pipe（含日报）→ export-intel |
| IntelPipeline-Freshness | 每天 08:00 | `freshness` | 检查采集/评分/导出/积压；异常推送 Webhook 并返回非 0 |
| IntelPipeline-Backup | 每天 02:30 | `backup` | 在线备份 + `integrity_check` + 保留期清理 |
| IntelPipeline-Evolve | 周一 02:00 | `evolve` | 只读进化分析（不会自动改关键词/评分） |
| IntelPipeline-API-Boot | 开机延迟 15s | — | SYSTEM 启动 `scripts/win-api.bat`，日志写 `data/api.log` |

4 个旧任务（Fetch-00 / Filter / NoonFetch / NoonFilter）已废弃，部署时删除。

## 3. 每日检查（5 分钟）

1. 打开看板或本机请求 `http://127.0.0.1:8900/health`、`/api/stats?domain=elderly-care`；外部访问建议走 SSH 隧道。
2. 看 `/api/stats`：`last_scoring_status` 必须为 `ok`（无新条目时可为 `empty`），`consecutive_scoring_failures` 为 0，`unscored_count` 不应长期增长，`sources_zero_selected` 不应扩大。
3. 看最新任务摘要：`data/logs/jobs/*-latest.json`；失败或缺失时查同名 `.log`。
4. 看导出：`data/intel-data.json` 的 `generated_at` 应新鲜、`count` 大于 0（安静日可能为 0，但需结合评分状态）。
5. 告警：任务失败由 job runner 调用 `INTEL_NOTIFY_WEBHOOK` 推送；10 分钟无响应可在 Windows 查看任务 `LastTaskResult`。

## 4. 手动执行与排障

```batch
run-job.bat hourly
run-job.bat pipe
run-job.bat freshness
run-job.bat backup
run-job.bat evolve
```

也可在已激活 `.venv` 的项目根目录运行对应 `python -m engine.cli -d elderly-care ...`。批处理返回码直接反映失败，不要再手工顺序忽略错误。

| 症状 | 处理 |
|---|---|
| 评分失败（`scoring_state.last_status=failed`） | 查看 `data/logs/jobs/hourly-*.log` 的安全错误摘要（如 `HTTP 400 InvalidSubscription`）；修复 LLM 订阅/Key/模型配置；在未恢复前不要手工绕过 filter 写评分 |
| `intel-data.json` 过期或缺失 | 运行 `run-job.bat pipe` 或 `hourly`，确认 filter 退出码为 0；查看是否在 filter 阶段失败 |
| 日报为空 | 需要所选业务日有 ≥5.5 分精选；检查 `scoring_state` 与导出；必要时补评：`filter --window-days N` |
| Hourly/Daily 被终止或结果异常 | 启用并查看 `Microsoft-Windows-TaskScheduler/Operational`；核对 `run-job.bat` 路径、`.venv`、任务运行账户与执行时限 |
| Evolve 返回 0x800710E0（拒绝请求） | 检查任务运行账户/权限/登录方式，手动执行 `run-job.bat evolve` 排查；不要跳过直接重试 |
| 待评分积压 | 设置 `INTEL_SCORE_WINDOW_DAYS` 或在 LLM 正常时执行 `filter --window-days N` 补评；`freshness-check` 会在达到阈值时报错 |

## 5. 评分口径与故障隔离

- `chat()` 只重试超时/连接错误/408/409/429/5xx，4xx 立即失败；失败抛 `LLMError`，不会返回空串。
- 批量响应缺失或无效时逐条重试；仍不完整则抛 `LLMResponseError`，**整次筛选不写任何占位评分**，命令非 0 退出。
- 每次评分尝试把状态写入 `scoring_state`（`ok` / `empty` / `failed`）；`llm_usage` 记录成功与 `failed_calls`。
- 简报字段失败按条降级并记录 `briefing_failures`，不阻断已成功评分。
- 生产模型需与金标评测模型一致。2027-01-02 起，Ark AgentPlan 订阅失效（400 InvalidSubscription），生产改用腾讯 Magpie 的 OpenAI 兼容路由组 `group/cheap-first`（显示名 ds-flash；`INTEL_LLM_BASE_URL=http://10.144.144.2:3425/v1`）。holdout 50 条：P81.2% / R86.7% / F1 83.9% / Top20 70%（Ark 基线 82.4/93.3/87.5/75），详见 [评测记录](./MAGPIE_DS_FLASH_EVAL_2027-01-02.md)。若更换 provider/model，先用 `scripts/eval_gold.py` 复跑 holdout 再切换。
- 注意 Magpie 上 `group/ds-flash` 是另一个 “ds-Flash少量” 分组，生产使用的是 `group/cheap-first`。
- 自动降级 `INTEL_AUTO_DEGRADE_ENABLED` 默认 `false`：只记录 `source_metrics` 与候选警告，不改写 `sources.yaml`；如需降级必须人工确认。

## 6. 备份与数据恢复

```powershell
# 在线备份（不触发 schema 迁移），默认保留 14 天
.venv\Scripts\python.exe -m engine.cli -d elderly-care ops backup-db --retention-days 14
```

- 备份与 DB 分开存放，建议每天复制到另一台机器/云盘；每月做一次恢复演练（验证 `PRAGMA integrity_check`）。
- 恢复前先停止写入任务（Hourly/Daily/Evolve），用备份替换 DB 后再启动。

### 故障后补评（仅在 LLM 已恢复、评分 smoke 通过后执行）

```powershell
# 1) 先备份；2) dry-run 查看候选，人工确认时间窗与样例
.venv\Scripts\python.exe -m engine.cli -d elderly-care ops clear-placeholder-scores --since "2026-12-03T00:00:00" --until "2027-01-03T00:00:00"
# 3) 确认后删除（写 data/repairs/ 审计文件；不删 raw_items）
.venv\Scripts\python.exe -m engine.cli -d elderly-care ops clear-placeholder-scores --since "2026-12-03T00:00:00" --until "2027-01-03T00:00:00" --apply
# 4) 扩大窗口补评，再导出
.venv\Scripts\python.exe -m engine.cli -d elderly-care filter --window-days 45
.venv\Scripts\python.exe -m engine.cli -d elderly-care export-intel
```

占位清理只删除 `score=5.0 AND category='uncategorized'` 且在指定时间窗内的 `scored_items`，规则拒绝（`category='rejected'`）和原始条目不受影响。

## 7. 安全与配置

- `.env` 不进 Git；`.gitignore` 忽略 `.env*`（保留 `.env.example`）。`.env.bak-*` 等包含旧密钥的文件移出仓库并轮换密钥。
- 写接口需要 `Authorization: Bearer <INTEL_API_TOKEN>`；未配置 Token 时任何写 POST 返回 503，错误/缺失 Token 返回 401。看板反馈需在浏览器执行 `localStorage.setItem('intel_api_token', '...')`。
- 防火墙规则 `IntelPipeline-API-8900` 只允许约定的局域网/ZeroTier 网段（Domain/Private），不要对 Public 全放行；外部访问优先 SSH 隧道。
- 新增环境变量：`INTEL_TIMEZONE=Asia/Shanghai`、`INTEL_EXPORT_MAX_AGE_HOURS=2`、`INTEL_JOB_LOG_RETENTION_DAYS=30`、`INTEL_AUTO_DEGRADE_ENABLED=false`；旧 `.env` 需补齐。

## 8. 开发、发布与回滚

1. Mac 仓库修改 → `pytest tests/ -q` 与 `ruff check engine/ tests/` 全绿 → commit/push。
2. Windows 先备份 DB、`.env`、任务 XML 与 `sources.yaml`；确认工作区无未提交改动后 `git pull --ff-only`。
3. 更新 `.env` 新变量与 Token；重启 API（任务/进程）加载新代码；确认任务动作指向 `run-job.bat`。
4. 触发一次 `run-job.bat freshness` 与 `run-job.bat hourly` 做 smoke；观察日志与 `scoring_state`。
5. 回滚：恢复 DB 备份与旧任务 XML / `.env`，`git checkout` 到部署前提交；新增表/列是增量迁移，旧代码可打开新库。

## 9. 关联文档

- [CI 工作流](../.github/workflows/ci.yml)
- [2026 Q4 优化执行计划](./EXECUTION_PLAN_2026Q4.md)（产品/评测路线）
- [engine/CLAUDE.md](../engine/CLAUDE.md)（模块开发指引，更新中）
