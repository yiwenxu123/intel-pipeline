"""LLM 客户端封装，支持 token 用量追踪与自动重试。"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from openai import APIConnectionError, APITimeoutError, OpenAI

from engine.config import settings

logger = logging.getLogger(__name__)

# LLM 调用重试参数
_MAX_RETRIES = 3
_RETRY_DELAYS = [1, 3, 5]  # 秒
_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


class LLMError(RuntimeError):
    """LLM 调用最终失败；message 为不含密钥/Token 的安全摘要。"""

    def __init__(
        self,
        message: str,
        *,
        model: str = "",
        status_code: int | None = None,
        error_code: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.model = model
        self.status_code = status_code
        self.error_code = error_code
        self.retryable = retryable

    def safe_message(self) -> str:
        return str(self)


class LLMResponseError(LLMError):
    """LLM 返回内容无法解析、数量不足或字段无效。"""


class LLMUsageTracker:
    """线程安全的 LLM 用量追踪器：成功调用计用量，失败调用计 failed_calls。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._call_count: int = 0
        self._failed_calls: int = 0
        self._input_tokens: int = 0
        self._output_tokens: int = 0

    def reset(self):
        """重置用量计数器（线程安全）。"""
        with self._lock:
            self._call_count = 0
            self._failed_calls = 0
            self._input_tokens = 0
            self._output_tokens = 0

    def record(self, input_tokens: int, output_tokens: int):
        """记录一次成功的调用。"""
        with self._lock:
            self._call_count += 1
            self._input_tokens += input_tokens
            self._output_tokens += output_tokens

    def record_failure(self):
        """记录一次最终失败的逻辑调用（重试耗尽或不可重试）。"""
        with self._lock:
            self._failed_calls += 1

    def get_usage(self) -> dict:
        """获取当前用量统计快照（线程安全）。"""
        with self._lock:
            return {
                "calls": self._call_count,
                "failed_calls": self._failed_calls,
                "input_tokens": self._input_tokens,
                "output_tokens": self._output_tokens,
                "total_tokens": self._input_tokens + self._output_tokens,
            }


# 模块级单例
usage_tracker = LLMUsageTracker()


# 向后兼容的函数接口
def reset_usage():
    """重置 token 用量计数器。"""
    usage_tracker.reset()


def get_usage() -> dict:
    """获取当前 token 用量统计。"""
    return usage_tracker.get_usage()


# OpenAI 客户端单例
_client: OpenAI | None = None
_client_lock = threading.Lock()


def get_client() -> OpenAI:
    """获取 OpenAI 客户端单例（线程安全）；重试由 chat() 统一负责。"""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = OpenAI(
                    base_url=settings.llm_base_url,
                    api_key=settings.llm_api_key,
                    timeout=120.0,  # 120 秒超时，防止 API 卡死阻塞流水线
                    max_retries=0,
                )
    return _client


def _error_code(exc: Exception) -> str:
    body: Any = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            code = err.get("code")
            if code:
                return str(code)
    return type(exc).__name__


def _is_retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in _RETRYABLE_STATUS
    if isinstance(exc, (APIConnectionError, APITimeoutError, TimeoutError, ConnectionError)):
        return True
    return "timeout" in type(exc).__name__.lower()


def _safe_error(exc: Exception, model: str) -> str:
    status = getattr(exc, "status_code", None)
    code = _error_code(exc)
    prefix = f"HTTP {status} " if status is not None else ""
    return f"LLM 调用失败：{prefix}{code}（model={model}）"


def chat(model: str, system: str, user: str, temperature: float = 0.3) -> str:
    """调用 LLM 并返回文本；失败时抛 LLMError，不再返回空字符串。

    只对超时/连接错误/408/409/429/5xx 重试，最多 3 次；4xx 配置或凭证错误立即失败。
    """
    client = get_client()

    for attempt in range(_MAX_RETRIES):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=temperature,
            )
            usage_tracker.record(
                resp.usage.prompt_tokens if resp.usage else 0,
                resp.usage.completion_tokens if resp.usage else 0,
            )
            return resp.choices[0].message.content or ""
        except Exception as e:
            retryable = _is_retryable(e)
            status = getattr(e, "status_code", None)
            code = _error_code(e)
            if retryable and attempt < _MAX_RETRIES - 1:
                delay = _RETRY_DELAYS[attempt]
                logger.warning(
                    "LLM 调用可重试失败（第%d/%d次），%ss 后重试：model=%s status=%s code=%s",
                    attempt + 1, _MAX_RETRIES, delay, model, status, code,
                )
                time.sleep(delay)
                continue
            usage_tracker.record_failure()
            logger.error(
                "LLM 调用失败（model=%s status=%s code=%s retryable=%s）",
                model, status, code, retryable,
            )
            raise LLMError(
                _safe_error(e, model),
                model=model,
                status_code=status if isinstance(status, int) else None,
                error_code=code,
                retryable=retryable,
            ) from e

    # 循环逻辑不会到这里；保留防御性抛错
    usage_tracker.record_failure()
    raise LLMError(f"LLM 调用失败（model={model}）", model=model)
