"""engine.hub_worker 出站协议测试（纯标准库 http.server 桩 + 可注入 executor，无需安装 intel-pipeline 依赖）。"""
from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock

from engine.hub_worker import (
    HubWorker,
    WorkerConfig,
    default_intel_pipeline_executor,
    rows_to_canonical_items,
    run_custom_executor_cmd,
)


class _FakeHubHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # 静默测试日志
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        hub: dict[str, Any] = self.server.hub_state  # type: ignore[attr-defined]
        hub["requests"].append({"path": self.path, "auth": self.headers.get("Authorization", ""), "body": body})

        if self.path == "/api/hub/workers/heartbeat":
            hub["heartbeats"] += 1
            self._send(200, {"success": True, "data": {"id": body.get("workerId")}})
            return

        if self.path == "/api/hub/workers/pull":
            if hub["fail_pull"]:
                self._send(503, {"success": False, "error": "simulated hub down"})
                return
            tasks = []
            if hub["queued"]:
                envelope = hub["queued"].pop(0)
                tasks.append(envelope)
            self._send(200, {"success": True, "data": {"tasks": tasks, "serverTime": "2026-12-29T00:00:00Z"}})
            return

        if self.path.startswith("/api/hub/workers/tasks/") and self.path.endswith("/result"):
            task_id = self.path.split("/")[5]
            hub["results"][task_id] = body
            self._send(200, {"success": True, "data": {"id": task_id, "status": body.get("status")}})
            return

        self._send(404, {"success": False, "error": "not found"})

    def _send(self, code: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class HubWorkerOutboundTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeHubHandler)
        self.state: dict[str, Any] = {
            "requests": [],
            "heartbeats": 0,
            "queued": [],
            "results": {},
            "fail_pull": False,
        }
        self.server.hub_state = self.state  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _config(self) -> WorkerConfig:
        return WorkerConfig(
            base_url=self.base_url,
            token="gl_test_worker_token",
            worker_id="win-test-1",
            capabilities=["intel_pipeline"],
            poll_interval=0.01,
            max_retries=2,
        )

    def test_outbound_pull_execute_report_roundtrip(self) -> None:
        self.state["queued"].append({
            "taskId": "hubt_abc1",
            "taskKind": "intel_pipeline",
            "params": {"domain": "elderly-care", "stage": "fetch_filter", "limit": 5},
        })
        seen_params: list[dict[str, Any]] = []

        def fake_executor(params: dict[str, Any]) -> dict[str, Any]:
            seen_params.append(params)
            return {
                "status": "ok",
                "items": [{"title": "社区养老新政策", "url": "https://example.com/a1", "externalId": "e1"}],
                "sourceReports": [{"sourceKey": "intel_pipeline:elderly-care", "status": "ok"}],
            }

        w = HubWorker(self._config(), executor=fake_executor)
        summary = w.run_once()
        self.assertEqual(summary["pulled"], 1)
        self.assertEqual(summary["reported"], 1)
        self.assertEqual(summary["errors"], [])
        self.assertEqual(seen_params[0]["domain"], "elderly-care")
        self.assertIn("hubt_abc1", self.state["results"])
        posted = self.state["results"]["hubt_abc1"]
        self.assertEqual(posted["workerId"], "win-test-1")
        self.assertEqual(posted["status"], "ok")
        self.assertEqual(posted["items"][0]["title"], "社区养老新政策")
        # 所有出站请求都带 Bearer token
        for req in self.state["requests"]:
            self.assertEqual(req["auth"], "Bearer gl_test_worker_token")

    def test_unsupported_task_kind_fails_honestly_not_hang(self) -> None:
        self.state["queued"].append({"taskId": "hubt_badkind", "taskKind": "rss", "params": {}})
        w = HubWorker(self._config(), executor=lambda p: {"status": "ok", "items": []})
        summary = w.run_once()
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["reported"], 1)
        posted = self.state["results"]["hubt_badkind"]
        self.assertEqual(posted["status"], "failed")
        self.assertEqual(posted["errorCode"], "UNSUPPORTED_TASK_KIND")

    def test_executor_exception_reported_as_failed_result(self) -> None:
        self.state["queued"].append({"taskId": "hubt_boom", "taskKind": "intel_pipeline", "params": {"domain": "elderly-care"}})

        def broken(_params: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("disk full")

        w = HubWorker(self._config(), executor=broken)
        summary = w.run_once()
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["errors"], [])
        posted = self.state["results"]["hubt_boom"]
        self.assertEqual(posted["status"], "failed")
        self.assertIn("disk full", posted["errorMessage"])

    def test_hub_offline_pull_retries_and_recovers_without_crash(self) -> None:
        self.state["fail_pull"] = True
        w = HubWorker(self._config(), executor=lambda p: {"status": "ok", "items": []})
        w.sleep_fn = lambda _s: None  # 测试不等真实退避
        s1 = w.run_once()
        self.assertEqual(s1["pulled"], 0)
        self.assertTrue(any("pull:" in e for e in s1["errors"]))

        self.state["fail_pull"] = False
        s2 = w.run_once()
        self.assertEqual(s2["errors"], [])

    def test_default_executor_stage_mapping_and_canonical_mapping(self) -> None:
        rows = [
            {
                "title_display": "适老化改造补贴申领指南",
                "title": "Original title",
                "url": "https://example.com/p1",
                "full_text": "正文全文",
                "summary": "摘要",
                "published": "2026-12-28T02:30:00Z",
                "score": 8.4,
                "category": "policy",
                "source_id": "gov_src",
                "source_display": "民政部",
            }
        ]
        calls: list[tuple[str, str]] = []

        def fake_step(domain: str, step: str, max_workers: int = 4, timeout: int = 1800) -> dict[str, Any]:
            calls.append((domain, step))
            return {"step": step, "exitCode": 0, "logTail": "ok"}

        with mock.patch("engine.hub_worker.run_cli_step", side_effect=fake_step), mock.patch(
            "engine.hub_worker.read_selected_items", return_value=rows
        ):
            res = default_intel_pipeline_executor(
                {"domain": "elderly-care", "stage": "pipe", "limit": 10}, lease_seconds=600
            )
        # pipe 映射为 fetch+filter（不发飞书日报）
        self.assertEqual(calls, [("elderly-care", "fetch"), ("elderly-care", "filter")])
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["items"][0]["title"], "适老化改造补贴申领指南")
        self.assertEqual(res["items"][0]["publishedAt"], "2026-12-28T02:30:00+00:00")
        self.assertTrue(res["items"][0]["externalId"].startswith("intel:elderly-care:"))
        self.assertEqual(res["sourceReports"][0]["status"], "ok")

    def test_rows_to_canonical_items_handles_missing_url_or_bad_date(self) -> None:
        items = rows_to_canonical_items(
            [
                {"title": "只有标题无 URL", "url": "", "published": "not-a-date"},
                {"title": "", "url": ""},
            ],
            "elderly-care",
            10,
        )
        self.assertEqual(len(items), 1)
        self.assertNotIn("publishedAt", items[0])
        self.assertEqual(items[0]["title"], "只有标题无 URL")


    def test_custom_executor_cmd_reads_json_stdout(self) -> None:
        code = "import sys,json; p=json.loads(sys.stdin.read()); print(json.dumps({'status':'ok','items':[{'title':p['x'],'url':'https://e.com/1'}],'sourceReports':[]}))"
        import shlex
        res = run_custom_executor_cmd(f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}", {"x": "外部扩展信号"})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["items"][0]["title"], "外部扩展信号")


def test_main_once_returns_nonzero_when_task_failed(monkeypatch):
    import engine.hub_worker as hw

    monkeypatch.setattr(
        hw.HubWorker, "run_once",
        lambda self: {"pulled": 1, "completed": 0, "failed": 1, "reported": 1, "errors": []},
    )
    assert hw.main(["--once"]) == 1


def test_main_once_returns_zero_on_clean_run(monkeypatch):
    import engine.hub_worker as hw

    monkeypatch.setattr(
        hw.HubWorker, "run_once",
        lambda self: {"pulled": 0, "completed": 0, "failed": 0, "reported": 0, "errors": []},
    )
    assert hw.main(["--once"]) == 0


def test_run_cli_step_uses_utf8_decode(monkeypatch):
    import engine.hub_worker as hw
    from types import SimpleNamespace

    captured = {}
    def fake_run(cmd, **kwargs):
        captured['cmd'] = cmd
        captured['kwargs'] = kwargs
        return SimpleNamespace(returncode=0, stdout='采集完成 ✅ 新增 1 条', stderr='')

    monkeypatch.setattr(hw.subprocess, 'run', fake_run)
    result = hw.run_cli_step('elderly-care', 'fetch', max_workers=4, timeout=30)
    assert result['exitCode'] == 0
    assert '采集完成' in result['logTail']
    assert captured['kwargs']['encoding'] == 'utf-8'
    assert captured['kwargs']['errors'] == 'replace'
    assert captured['kwargs']['env']['PYTHONIOENCODING'] == 'utf-8'

if __name__ == "__main__":
    unittest.main()
