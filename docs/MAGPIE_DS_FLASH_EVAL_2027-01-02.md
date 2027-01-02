# 腾讯 Magpie ds-flash 路由组评测（2027-01-02）

## 目的

Ark AgentPlan 订阅失效（HTTP 400 InvalidSubscription）后，验证腾讯 Magpie 的 OpenAI 兼容路由组能否作为替代生产评分模型。

## 模型与路由

- 入口：`http://10.144.144.2:3425/v1`（腾讯 Magpie，仅 ZeroTier 内网；Windows 实测 TCP 可达）
- 模型 ID：`group/cheap-first`，`/v1/models` 显示名 **ds-flash**（Magpie 管理端标签 `ds-flash · Remote magpie`）
- 注意：`group/ds-flash` 是另一个 “ds-Flash少量” 分组，不要混用。
- 鉴权：Magpie API Key（与 Mac 端 `~/.config/magpie/providers.json` 的 remote magpie key 同源；密钥不入库）
- 协议：`/v1/chat/completions`，OpenAI 兼容；支持 reasoning。

## 方法

- 金标：`data/holdout-20261022-labeled.jsonl`（50 条：15 select / 35 reject，frozen）
- Prompt：`domains/elderly-care/scoring.md`（当前生产 v2 标准，与 `scoring_v2.md` 仅差文件头说明）
- 脚本：`scripts/eval_gold.py`，规则预筛 + LLM 评分 + 质量闸门，batch-size=5，sleep=1s。
- 使用环境变量临时覆盖 `INTEL_LLM_BASE_URL/INTEL_LLM_API_KEY/INTEL_LLM_SCORING_MODEL` 运行，不修改评测前生产配置。
- 注意：本次只跑了 holdout，没有重跑 dev 100；样本量 50，分数差异 1 条 FN 就会使 Recall 变动约 6.7 个百分点。

## 结果（5.5 分门槛）

| 方案 | Precision | Recall | F1 | Top20 人工 select |
|---|---:|---:|---:|---:|
| Ark AgentPlan `deepseek-v4.1-flash`（历史评测，基线） | 82.4% | 93.3% | 87.5% | 75% |
| 腾讯 Magpie `group/cheap-first`（本次） | 81.2% | 86.7% | 83.9% | 70% |

本次混淆矩阵：TP 13 / FP 3 / FN 2 / TN 32（n=50）。
与 Ark 相比只增加 1 条 select 被漏判（`elderly-care-0001`，Ark 5.6，本次 4.0），3 条误报与 Ark 一致。

## 结论与生产切换

- 质量略低于 Ark 基线但量级接近；在 Ark 订阅不可用的阻塞状态下，可作为恢复评分的替代路由。
- 2027-01-02 已将 Windows 生产 `.env` 切换到：`INTEL_LLM_BASE_URL=http://10.144.144.2:3425/v1`、`INTEL_LLM_SCORING_MODEL=group/cheap-first`，使用 Magpie Key。
- 切换后生产实测：54 条积压一次评分成功（30 条 ≥5.5、0 条 uncategorized），`scoring_state=ok`。
- 风险：`group/cheap-first` 是路由组，上游 provider 可能切换；建议继续用 `scripts/eval_gold.py` 做定期抽检，并观察 `scoring_state`、精选量/误报。
- 若 Ark 订阅恢复，是否切回需比较两者在更多新样本上的表现，不自动切换。
