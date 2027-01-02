# CLAUDE.md

> Intel Pipeline 架构文档 — AI 辅助开发指引

## 变更记录 (Changelog)

- **2027-01-02**：评分 fail-fast（LLM 失败不写占位分）；评分状态/健康检查/导出新鲜度；统一 `job_runner` 与计划任务；业务时区日报；写接口 Token 必填；自动降级默认只记录候选
- **2026-06-11**：init-architect 增量扫描 — 补齐 `full_text_fetcher`、全文提取管道阶段、fetcher/evolution 测试覆盖；修正 china-africa `keywords.yaml`/`freshness_days`、elderly-care 7 分类
- **2026-06-10**：init-architect 自适应初始化 — 新增模块结构图、模块索引表、子模块 CLAUDE.md（engine/*、domains/*）、`.claude/index.json`

---

## 项目愿景

**Intel Pipeline** 是一个多领域可插拔的情报采集、筛选、展示引擎。引擎代码（`engine/`）完全领域无关；业务语义通过 `domains/<name>/` 配置注入。当前生产领域为 **elderly-care**（银发产业）；**china-africa** 已归档为领域模板。

## 架构总览

### 流水线

```
sources.yaml → [Fetcher] → SQLite(raw_items) → [LLM Filter] → SQLite(scored_items)
                                                                    ↓
                                              [Full Text] 高分条目正文提取 → raw_items.full_text
                                                                    ↓
                                              日报 / API / RSS / 推送
                                                                    ↓
                                              [Evolution] lifecycle + 关键词验证 + 评分校准
```

四个 CLI 阶段：`fetch` → `filter` → `report` → `api`；一键执行 `pipe`（含全文提取 + lifecycle + 关键词验证 + 评分校准 + 可选推送）。

### 技术栈

| 层次 | 技术 |
|---|---|
| 语言 | Python 3.11+ |
| 存储 | SQLite（WAL 模式，每领域独立 DB） |
| LLM | OpenAI 兼容 API（当前生产：腾讯 Magpie 路由组 `group/cheap-first` / ds-flash；备用：Ark AgentPlan） |
| Web | FastAPI + Uvicorn |
| CLI | Click + Rich |
| 采集 | httpx, feedparser, BeautifulSoup4 |
| 调度 | Windows 任务计划 + `engine.ops.job_runner`（生产）；APScheduler 仅作本地开发遗留 |
| 测试 | pytest + ruff |

### 关键目录

```
intel-pipeline/
├── engine/           # 领域无关引擎核心 → [engine/CLAUDE.md](./engine/CLAUDE.md)
├── domains/          # 领域配置 → [domains/CLAUDE.md](./domains/CLAUDE.md)
├── tests/            # pytest 测试
├── scripts/          # 调度器与启停脚本
├── skills/           # Agent Skill 文档（API 暴露）
├── data/             # 运行时 DB 与日报（gitignore）
└── docs/             # 产品规划文档
```

## 模块结构图

```mermaid
graph TD
    Root["(根) Intel Pipeline"] --> Engine["engine"];
    Root --> Domains["domains"];
    Root --> Tests["tests"];
    Root --> Scripts["scripts"];

    Engine --> Fetcher["fetcher"];
    Engine --> Filter["filter"];
    Engine --> Output["output"];
    Engine --> Evolution["evolution"];
    Engine --> Core["cli / pipeline / store / domain / models"];

    Domains --> Elderly["elderly-care"];
    Domains --> ChinaAfrica["china-africa"];

    click Engine "./engine/CLAUDE.md" "查看 engine 模块"
    click Fetcher "./engine/fetcher/CLAUDE.md" "查看 fetcher 模块"
    click Filter "./engine/filter/CLAUDE.md" "查看 filter 模块"
    click Output "./engine/output/CLAUDE.md" "查看 output 模块"
    click Evolution "./engine/evolution/CLAUDE.md" "查看 evolution 模块"
    click Domains "./domains/CLAUDE.md" "查看 domains 模块"
    click Elderly "./domains/elderly-care/CLAUDE.md" "查看 elderly-care 领域"
    click ChinaAfrica "./domains/china-africa/CLAUDE.md" "查看 china-africa 领域"
```

## 模块索引

| 模块路径 | 职责 | 入口 | 文档 |
|---|---|---|---|
| `engine/` | 引擎核心：CLI、管道、存储、模型 | `engine/cli.py` | [engine/CLAUDE.md](./engine/CLAUDE.md) |
| `engine/fetcher/` | 多 kind 信源采集 | `runner.py: fetch_all` | [fetcher/CLAUDE.md](./engine/fetcher/CLAUDE.md) |
| `engine/filter/` | LLM 批量评分 | `pipeline.py: score_items` | [filter/CLAUDE.md](./engine/filter/CLAUDE.md) |
| `engine/output/` | API、RSS、日报、推送 | `api.py: start_api` | [output/CLAUDE.md](./engine/output/CLAUDE.md) |
| `engine/evolution/` | 信源/评分/关键词自动进化 | `cli evolve` | [evolution/CLAUDE.md](./engine/evolution/CLAUDE.md) |
| `domains/` | 领域配置层 | `domain.py: load_domain` | [domains/CLAUDE.md](./domains/CLAUDE.md) |
| `domains/elderly-care/` | 银发产业（54 信源，7 分类） | `sources.yaml` | [elderly-care/CLAUDE.md](./domains/elderly-care/CLAUDE.md) |
| `domains/china-africa/` | 中非经贸（21 信源，8 分类） | `sources.yaml` | [china-africa/CLAUDE.md](./domains/china-africa/CLAUDE.md) |
| `tests/` | pytest 单元/集成测试 | `conftest.py` | — |
| `scripts/` | 调度器与启停脚本 | `scheduler.py` | — |

## 运行与开发

```bash
# 环境
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 完整流水线
python -m engine.cli -d elderly-care pipe

# 单步
python -m engine.cli -d elderly-care fetch
python -m engine.cli -d elderly-care filter   # 失败时非零退出且不写占位评分；--window-days N 可覆盖窗口
python -m engine.cli -d elderly-care report
python -m engine.cli -d elderly-care api          # 当前生产 elderly-care 监听 8900

# 进化分析
python -m engine.cli -d elderly-care evolve all

# 测试
pytest tests/ -v
```

Windows 生产（任务计划程序调用 `run.bat <job>`，其内委托 `engine.ops.job_runner`；`run-job.bat <job>` 为等价直接入口。见 `docs/OPERATIONS_SOP.md`）：

```batch
run-job.bat hourly      REM fetch -> filter -> export-intel，失败即停
run-job.bat pipe        REM pipe -> export-intel（含日报）
run-job.bat freshness   REM 采集/评分/导出/积压健康检查 --notify
run-job.bat evolve
run-job.bat backup      REM SQLite 在线备份 + 完整性校验
```

## 环境配置

`.env` 文件（前缀 `INTEL_`）：
- `INTEL_LLM_BASE_URL` / `INTEL_LLM_API_KEY` — LLM API
 - `INTEL_LLM_SCORING_MODEL` — 需与金标评测使用的模型一致；模型/凭证失效时评分失败即停
- `INTEL_DOMAIN` — 默认领域
- `INTEL_DB_PATH` — SQLite 路径（默认 `data/intel-{domain}.db`）
 - `INTEL_SCORE_WINDOW_DAYS` — LLM 筛选窗口（默认 14）
 - `INTEL_NOTIFY_WEBHOOK` — 飞书/企微任务/健康告警
 - `INTEL_API_TOKEN` — 写接口必需；未配置时 POST 返回 503
 - `INTEL_TIMEZONE` — 业务时区（默认 `Asia/Shanghai`）
 - `INTEL_EXPORT_MAX_AGE_HOURS`（默认 2）/ `INTEL_JOB_LOG_RETENTION_DAYS`（默认 30）/ `INTEL_AUTO_DEGRADE_ENABLED`（默认 false）

## 测试策略

| 模块 | 测试文件 | 覆盖 |
|---|---|---|
| store | `test_store.py` | CRUD、去重、查询、`update_full_text` |
| domain | `test_domain.py` | 配置加载 |
| filter | `test_filter.py` | JSON 解析 |
| api | `test_api.py` | REST 端点 |
| fetcher | `test_fetcher.py` | RSS/web 采集、关键词过滤、日期验证、全文提取（mock HTTP） |
| evolution | `test_evolution.py` | keyword_staging、scoring_calibrator/injector、source_lifecycle、source_analyzer、keyword_expander |

## 编码规范

- Python 3.11+，`from __future__ import annotations`
- 类型注解用 `X | None` 而非 `Optional[X]`
- LLM prompt 修改在 `domains/<name>/scoring.md`
- Dashboard 模板在 `engine/output/templates/dashboard.html`

## 关键设计决策

- **采集全量入库**，不做时间过滤；LLM 只筛最近 N 天抓取或发布、且尚未评分的条目；CLI `filter` 一次处理窗口内全部积压
- **分类独立时间窗口**：`categories.yaml` 的 `freshness_days`，API 按此过滤
- **日期验证**：无日期条目通过 `date_verifier.py` 从原文提取；仍无日期则保留但查询时用 `fetched_at` 容错
- **单轮评分**：当前 `filter/pipeline.py` 直接批量评分（预筛 prompt 已加载但未调用）
 - **正文补全**：评分前对短正文条目抓取全文（`enrichment.py`），`RawItem.best_content` 优先返回全文
 - **评分失败即停**：`chat()` 失败抛 `LLMError`，无效/缺失结果抛 `LLMResponseError`；不写 5.0/uncategorized 占位分；最近状态存 `scoring_state`
 - **业务日期**：日报、通知、今日统计按 `INTEL_TIMEZONE`；`published_date` 过滤按业务日 UTC 区间，不再使用 UTC “昨日”与本地文件名混用
 - **运维安全**：写接口必须配置 `INTEL_API_TOKEN`；自动降级默认只记录候选；运行状态写入 DB 而非自动改写 `sources.yaml`
- **调度**：Windows 任务计划调用 `run.bat <job>` → `engine.ops.job_runner`（`run-job.bat` 为等价直接入口），每一步写日志并传播非零退出码；当前 API 端口统一为 8900

## API 端点

```
GET /api/items?domain=elderly-care&mode=selected&days=3
GET /api/categories?domain=elderly-care
GET /api/sources?domain=elderly-care
GET /api/stats?domain=elderly-care
GET /api/trending?domain=elderly-care
GET /api/report/{date}?domain=elderly-care
GET /rss/curated?domain=elderly-care
GET /skill/{skill_name}/SKILL.md
POST /api/sources/{id}/confirm|disable|enable
```
写操作均需 `Authorization: Bearer <INTEL_API_TOKEN>`；未配置 Token 时返回 503。

## AI 使用指引

1. **改采集逻辑** → 读 [engine/fetcher/CLAUDE.md](./engine/fetcher/CLAUDE.md)
2. **改评分标准** → 编辑 `domains/<name>/scoring.md`，必要时看 [engine/filter/CLAUDE.md](./engine/filter/CLAUDE.md)
3. **改 API/前端** → [engine/output/CLAUDE.md](./engine/output/CLAUDE.md)
4. **加信源** → 编辑 `domains/<name>/sources.yaml`
5. **加新领域** → 复制 `domains/elderly-care/` 结构，见 [domains/CLAUDE.md](./domains/CLAUDE.md)
6. **扫描覆盖率** → 查看 `.claude/index.json`

## 添加新信源

在 `domains/<name>/sources.yaml` 追加：
```yaml
- id: new_source
  name: 名称
  kind: rss          # rss / web / ageclub / searxng
  url: https://...
  tier: T1           # T1 / T1.5 / T2
  type: general      # policy / research / media / hotlist / overseas / general
  lang: zh
  keywords_filter: false
  tags: [标签]
```

## 开发工作流

**核心原则：Mac 是开发机，Windows 是部署机，GitHub 是同步中枢。**

```
Mac 修改 → git push → GitHub → git pull → Windows
```

- 所有代码修改在 Mac 上进行
- 改完后 `git add -A && git commit && git push`
- Windows 上只执行 `git pull` 拉取最新代码
- **不要在 Windows 上直接改代码**（除非临时调试，调试完后同步回 GitHub）

```bash
# Mac 上修改并推送
cd ~/Projects/ai-agents/intel-pipeline
git add -A && git commit -m "feat: xxx" && git push

# Windows 上拉取
ssh <USER>@<LAN_IP>  # 真实地址见本地 secrets，勿入库
cd C:\Users\<WIN_USER>\Projects\intel-pipeline
git pull
```

## 常见任务

**测试单个信源采集：**
```bash
python3 -c "
from engine.fetcher.rss_fetcher import fetch_rss
from engine.models import SourceDef, SourceKind
s = SourceDef(id='test', name='test', kind=SourceKind.RSS, url='https://example.com/feed', lang='zh')
items = fetch_rss(s)
print(f'{len(items)} items')
"
```

**查看数据库统计：**
```bash
python3 -c "
from engine.store import Store
s = Store()
rows = s.conn.execute('SELECT source_id, COUNT(*) FROM raw_items GROUP BY source_id').fetchall()
for r in rows: print(f'{r[0]}: {r[1]}')
"
```
