"""采集 Hub（拾穗 hub-core）主动出站 worker 客户端（Agent 无关、零新增 pip 依赖）。

设计要点：
- 主动出站 HTTPS：心跳 → 拉取任务（pull）→ 本地执行 intel-pipeline → 回传结果（result），无需反向 SSH / 暴露 Windows 端口；
- 传输层只使用 Python 标准库（urllib.request / json / subprocess），本模块顶层不 import 第三方包；
  真正执行 intel-pipeline 时才在函数内部懒加载 engine.store 并调用 engine.cli 子进程，因此可在任意机器单测；
- 支持 --once 单轮模式（最适合 Windows 任务计划程序定时触发，退出码清晰）与默认常驻循环；
- 任务 stage：
  - fetch        ：只跑 fetch（并发抓取入库，不做 LLM 评分）；
  - fetch_filter ：fetch + filter（采集并 LLM 评分，默认）；
  - pipe         ：在 worker 中映射为 fetch + filter，不跑 `engine.cli pipe` 的 report/notify 步骤，
                  避免与 Hub 投递到项目信号池形成重复飞书通知与重复信号来源。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

WORKER_VERSION = "1.0.0"
CONTRACT_VERSION = "glean.hub/v1"


@dataclass
class WorkerConfig:
    base_url: str
    token: str = ""
    worker_id: str = ""
    capabilities: list[str] = field(default_factory=lambda: ["intel_pipeline"])
    poll_interval: float = 15.0
    lease_seconds: int = 1800
    http_timeout: float = 30.0
    task_timeout: int = 1800
    max_retries: int = 3
    executor_cmd: str = ""  # 可选自定义执行命令：stdin 收 JSON 任务 params，stdout 输出标准 result JSON

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or "").rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url 必须是 http:// 或 https:// 开头的地址")
        if not self.worker_id:
            self.worker_id = f"{socket.gethostname()}-intel"


class HubRequestError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _http_json(
    cfg: WorkerConfig,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    max_retries: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    url = f"{cfg.base_url}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    attempts = max(1, max_retries if max_retries is not None else cfg.max_retries)
    last_err: Exception | None = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, method=method.upper())
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if cfg.token:
            req.add_header("Authorization", f"Bearer {cfg.token}")
        try:
            with urllib.request.urlopen(req, timeout=cfg.http_timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw else {}
            if isinstance(parsed, dict) and parsed.get("success") is False:
                raise HubRequestError(str(parsed.get("error") or "Hub 返回 success=false"), status_code=200)
            if isinstance(parsed, dict) and "data" in parsed and parsed.get("success") is True:
                inner = parsed["data"]
                return inner if isinstance(inner, dict) else {"data": inner}
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                e.read()
                e.close()
            except Exception:
                pass
            last_err = HubRequestError(f"HTTP {status} 调 {path} 失败", status_code=status)
            # 4xx（除 429）不重试，避免无效死循环
            if 400 <= status < 500 and status != 429:
                raise last_err from e
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            last_err = e
        if attempt < attempts - 1:
            sleep_fn(min(10.0, 1.0 * (2**attempt)))
    raise HubRequestError(f"请求采集 Hub 失败（{path}）：{last_err}") from last_err


def run_cli_step(domain: str, step: str, max_workers: int = 4, timeout: int = 1800) -> dict[str, Any]:
    """执行单个 engine.cli 子命令（fetch 或 filter），返回退出码与日志尾部。参数已做白名单约束。"""
    if not domain.replace("-", "").replace("_", "").isalnum() or not domain[0].islower():
        raise ValueError(f"非法 domain：{domain!r}")
    if step not in ("fetch", "filter"):
        raise ValueError(f"非法 cli 步骤：{step!r}")
    cmd = [sys.executable, "-m", "engine.cli", "-d", domain, step]
    if step == "fetch":
        cmd += ["--max-workers", str(max(1, min(16, int(max_workers))))]
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False, env=env,
    )
    log_tail = (proc.stdout or "")[-1500:] + ("\n" + (proc.stderr or "")[-1500:] if proc.stderr else "")
    return {"step": step, "exitCode": proc.returncode, "logTail": log_tail[-2500:]}


def read_selected_items(domain: str, days: int = 2, min_score: float = 5.5, limit: int = 50) -> list[dict[str, Any]]:
    """从 intel-pipeline SQLite Store 读取精选条目（只读查询，不写 intel-data.json，不触发文件监听）。"""
    from engine.store import Store  # 懒加载：单测传输层时无需安装依赖
    from engine.timeutil import business_today

    cutoff = (business_today() - timedelta(days=max(1, int(days)))).isoformat()
    with Store() as store:
        rows = store.get_selected(domain, published_since=cutoff, take=max(1, min(200, int(limit))), min_score=float(min_score))
    return list(rows or [])


def rows_to_canonical_items(rows: list[dict[str, Any]], domain: str, max_items: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for r in rows:
        url = str(r.get("url") or "").strip()
        title = str(r.get("title_display") or r.get("headline") or r.get("title") or "").strip()
        if not url and not title:
            continue
        content = str(r.get("full_text") or r.get("content") or r.get("summary") or "").strip()[:20000]
        pub_raw = str(r.get("published") or "").strip()
        published_at: str | None = None
        if pub_raw:
            try:
                dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                published_at = dt.isoformat()
            except ValueError:
                published_at = None
        digest = hashlib.sha256((url or f"{domain}:{title}").encode("utf-8")).hexdigest()[:24]
        annotations: dict[str, Any] = {
            "platform": "intel-pipeline",
            "provenance": "intel-pipeline-hub-worker",
            "domain": domain,
            "score": round(float(r.get("score") or 0.0), 2),
            "category": str(r.get("category") or ""),
            "sourceId": str(r.get("source_id") or ""),
            "sourceName": str(r.get("source_display") or r.get("source_id") or ""),
        }
        if r.get("summary"):
            annotations["summary"] = str(r.get("summary"))[:500]
        if r.get("reason"):
            annotations["reason"] = str(r.get("reason"))[:300]
        item: dict[str, Any] = {
            "externalId": f"intel:{domain}:{digest}",
            "title": title or url,
            "url": url,
            "content": content,
            "annotations": annotations,
        }
        if published_at:
            item["publishedAt"] = published_at
        items.append(item)
        if len(items) >= max_items:
            break
    return items


def default_intel_pipeline_executor(params: dict[str, Any], lease_seconds: int = 1800) -> dict[str, Any]:
    """默认 intel_pipeline 执行器：按 stage 执行 fetch / filter，再读精选条目转成标准 items。"""
    domain = str(params.get("domain") or "elderly-care").strip()
    stage = str(params.get("stage") or "fetch_filter").strip()
    if stage == "pipe":
        stage = "fetch_filter"  # 不触发 pipe 自带的飞书日报 notify，避免重复通知
    max_workers = int(params.get("maxWorkers") or 4)
    days = int(params.get("days") or 2)
    min_score = float(params.get("minScore") or 5.5)
    limit = max(1, min(200, int(params.get("limit") or 50)))
    step_timeout = max(120, min(int(lease_seconds), 3600))

    steps: list[str] = ["fetch"] if stage == "fetch" else ["fetch", "filter"]
    step_results: list[dict[str, Any]] = []
    failed_steps: list[str] = []
    for s in steps:
        sr = run_cli_step(domain, s, max_workers=max_workers, timeout=step_timeout)
        step_results.append({"step": s, "exitCode": sr["exitCode"], "logTail": sr["logTail"][-400:]})
        if sr["exitCode"] != 0:
            failed_steps.append(s)
            break

    try:
        rows = read_selected_items(domain, days=days, min_score=min_score, limit=limit)
    except Exception as exc:  # pragma: no cover - 真库异常防御
        rows = []
        failed_steps.append("read_store")
        step_results.append({"step": "read_store", "exitCode": -1, "logTail": str(exc)[:300]})

    items = rows_to_canonical_items(rows, domain, limit)
    source_status = "ok" if not failed_steps and items else ("empty" if not failed_steps else "failed")
    report: dict[str, Any] = {
        "sourceKey": f"intel_pipeline:{domain}",
        "label": f"intel-pipeline 领域 {domain}",
        "status": source_status,
        "counts": {"selected": len(items)},
    }
    if failed_steps:
        report["errorCode"] = "INTEL_STEP_FAILED"
        report["errorMessage"] = f"步骤失败：{', '.join(failed_steps)}"

    status = "ok" if source_status == "ok" else ("empty" if source_status == "empty" else "partial" if items else "failed")
    result: dict[str, Any] = {
        "producer": {"name": "intel-pipeline", "kind": "worker", "version": WORKER_VERSION},
        "status": status,
        "items": items,
        "sourceReports": [report],
        "stats": {"domain": domain, "stage": stage, "steps": step_results, "selectedCount": len(items)},
    }
    if status == "failed":
        result["errorCode"] = "INTEL_PIPELINE_FAILED"
        result["errorMessage"] = f"{domain} 采集失败（{', '.join(failed_steps)}），未产出精选条目"
    return result


def run_custom_executor_cmd(cmd: str, params: dict[str, Any], timeout: int = 1800) -> dict[str, Any]:
    """运行外部自定义执行命令（支持 {domain} 占位或直接整段 shell 命令），stdin 传 params JSON，stdout 取 result JSON。

    这允许项目在不修改 Python 代码的前提下扩展其它任务处理脚本；stdout 若混有日志，会从最后一个完整 JSON 对象行解析。
    """

    proc = subprocess.run(
        cmd, input=json.dumps(params, ensure_ascii=False), shell=True,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"自定义执行命令退出码 {proc.returncode}：{(proc.stderr or proc.stdout or '')[-300:]}")
    out = (proc.stdout or "").strip()
    try:
        obj = json.loads(out)
    except json.JSONDecodeError:
        obj = None
        for line in reversed(out.splitlines()):
            try:
                candidate = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict):
                obj = candidate
                break
        if obj is None:
            raise RuntimeError("自定义执行命令 stdout 不是合法 JSON 对象") from None
    if not isinstance(obj, dict):
        raise RuntimeError("自定义执行命令返回结果不是 JSON 对象")
    return obj


ExecutorFn = Callable[[dict[str, Any]], dict[str, Any]]


class HubWorker:
    def __init__(self, config: WorkerConfig, executor: ExecutorFn | None = None, sleep_fn: Callable[[float], None] = time.sleep) -> None:
        self.config = config
        self.sleep_fn = sleep_fn
        if executor is not None:
            self.executor: ExecutorFn = executor
        elif config.executor_cmd:
            self.executor = lambda params: run_custom_executor_cmd(config.executor_cmd, params, config.task_timeout)
        else:
            self.executor = lambda params: default_intel_pipeline_executor(params, config.lease_seconds)

    def heartbeat(self) -> dict[str, Any]:
        return _http_json(
            self.config,
            "POST",
            "/api/hub/workers/heartbeat",
            {
                "workerId": self.config.worker_id,
                "label": f"intel-pipeline worker ({self.config.worker_id})",
                "capabilities": list(self.config.capabilities),
                "meta": {"version": WORKER_VERSION, "pid": os.getpid(), "host": socket.gethostname()},
            },
            max_retries=2,
            sleep_fn=self.sleep_fn,
        )

    def pull(self, max_tasks: int = 1) -> list[dict[str, Any]]:
        data = _http_json(
            self.config,
            "POST",
            "/api/hub/workers/pull",
            {
                "workerId": self.config.worker_id,
                "capabilities": list(self.config.capabilities),
                "maxTasks": max_tasks,
                "leaseSeconds": self.config.lease_seconds,
            },
            sleep_fn=self.sleep_fn,
        )
        tasks = data.get("tasks")
        return list(tasks) if isinstance(tasks, list) else []

    def report_result(self, task_id: str, result: dict[str, Any]) -> dict[str, Any]:
        payload = dict(result)
        payload["workerId"] = self.config.worker_id
        path = f"/api/hub/workers/tasks/{urllib.parse.quote(task_id, safe='')}/result"
        return _http_json(self.config, "POST", path, payload, sleep_fn=self.sleep_fn)

    def execute_envelope(self, envelope: dict[str, Any]) -> dict[str, Any]:
        kind = str(envelope.get("taskKind") or "")
        params = envelope.get("params") if isinstance(envelope.get("params"), dict) else {}
        if kind != "intel_pipeline":
            return {
                "producer": {"name": "hub-worker", "kind": "worker", "version": WORKER_VERSION},
                "status": "failed",
                "errorCode": "UNSUPPORTED_TASK_KIND",
                "errorMessage": f"本 worker 仅支持 intel_pipeline 任务，收到不支持的类型：{kind or '(空)'}",
                "sourceReports": [
                    {
                        "sourceKey": "hub_worker",
                        "label": kind or "unknown",
                        "status": "failed",
                        "errorCode": "UNSUPPORTED_TASK_KIND",
                        "errorMessage": "任务类型不被当前 worker 支持",
                    }
                ],
            }
        try:
            result = self.executor(params)
            if not isinstance(result, dict):
                raise TypeError("执行器返回结果必须是 dict")
            result.setdefault("producer", {"name": "intel-pipeline", "kind": "worker", "version": WORKER_VERSION})
            result.setdefault("status", "ok")
            result.setdefault("items", [])
            result.setdefault("sourceReports", [])
            return result
        except subprocess.TimeoutExpired as e:
            return self._failure_result("TASK_TIMEOUT", f"任务执行超时：{e}")
        except Exception as e:  # noqa: BLE001 - worker 必须把任意执行异常如实回传给 Hub
            return self._failure_result("EXECUTOR_ERROR", str(e)[:400] or repr(e))

    def _failure_result(self, code: str, message: str) -> dict[str, Any]:
        return {
            "producer": {"name": "intel-pipeline", "kind": "worker", "version": WORKER_VERSION},
            "status": "failed",
            "errorCode": code,
            "errorMessage": message,
            "items": [],
            "sourceReports": [
                {
                    "sourceKey": "intel_pipeline",
                    "label": "intel-pipeline",
                    "status": "failed",
                    "errorCode": code,
                    "errorMessage": message,
                }
            ],
        }

    def run_once(self) -> dict[str, Any]:
        summary: dict[str, Any] = {"pulled": 0, "completed": 0, "failed": 0, "reported": 0, "errors": []}
        try:
            self.heartbeat()
        except Exception as e:  # noqa: BLE001
            summary["errors"].append(f"heartbeat: {e}")

        try:
            tasks = self.pull(max_tasks=1)
        except Exception as e:  # noqa: BLE001
            summary["errors"].append(f"pull: {e}")
            return summary

        for envelope in tasks:
            task_id = str(envelope.get("taskId") or "")
            if not task_id:
                summary["errors"].append("收到缺少 taskId 的任务包，跳过")
                continue
            summary["pulled"] += 1
            result = self.execute_envelope(envelope)
            if result.get("status") in ("failed",):
                summary["failed"] += 1
            else:
                summary["completed"] += 1
            try:
                self.report_result(task_id, result)
                summary["reported"] += 1
            except Exception as e:  # noqa: BLE001
                summary["errors"].append(f"report {task_id}: {e}")
        return summary

    def run_forever(self, max_cycles: int | None = None) -> None:
        cycles = 0
        print(f"[hub-worker] 启动 worker_id={self.config.worker_id} hub={self.config.base_url} capabilities={self.config.capabilities}", flush=True)
        while True:
            s = self.run_once()
            cycles += 1
            if s["pulled"] or s["errors"]:
                print(f"[hub-worker] cycle={cycles} {json.dumps(s, ensure_ascii=False)}", flush=True)
            if max_cycles is not None and cycles >= max_cycles:
                return
            self.sleep_fn(self.config.poll_interval)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="intel-pipeline 主动出站采集 Hub worker")
    p.add_argument("--base-url", default=os.environ.get("HUB_BASE_URL") or os.environ.get("GLEAN_HUB_BASE_URL") or "http://127.0.0.1:5850")
    p.add_argument("--token", default=os.environ.get("HUB_TOKEN") or os.environ.get("GLEAN_TOKEN") or "")
    p.add_argument("--worker-id", default=os.environ.get("HUB_WORKER_ID") or "")
    p.add_argument(
        "--capabilities",
        default=os.environ.get("HUB_WORKER_CAPABILITIES") or "intel_pipeline",
        help="逗号分隔任务能力，默认 intel_pipeline",
    )
    p.add_argument("--interval", type=float, default=float(os.environ.get("HUB_POLL_INTERVAL") or 15))
    p.add_argument("--lease-seconds", type=int, default=int(os.environ.get("HUB_LEASE_SECONDS") or 1800))
    p.add_argument("--executor-cmd", default=os.environ.get("HUB_WORKER_EXECUTOR_CMD") or "", help="可选自定义执行命令（stdin 收 params JSON，stdout 输出 result JSON）")
    p.add_argument("--once", action="store_true", help="只跑一轮心跳+拉取+执行+回传后退出（适合 Windows 任务计划程序）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    caps = [c.strip() for c in args.capabilities.split(",") if c.strip()]
    cfg = WorkerConfig(
        base_url=args.base_url,
        token=args.token,
        worker_id=args.worker_id,
        capabilities=caps or ["intel_pipeline"],
        poll_interval=max(1.0, args.interval),
        lease_seconds=max(60, args.lease_seconds),
        executor_cmd=str(args.executor_cmd or "").strip(),
    )
    worker = HubWorker(cfg)
    if args.once:
        result = worker.run_once()
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0 if not result["errors"] and not result["failed"] else 1
    worker.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
