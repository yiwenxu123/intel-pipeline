"""配置加载容错测试。"""

from __future__ import annotations

from engine.config import Settings


def test_settings_ignores_non_intel_keys_in_dotenv(tmp_path):
    """同一 .env 里存在 HUB_*/NO_PROXY 等非 INTEL_ 键时不应触发 extra_forbidden。"""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "INTEL_DOMAIN=elderly-care\n"
        "HUB_BASE_URL=http://10.144.144.1:5850\n"
        "HUB_TOKEN=test-token\n"
        "HUB_WORKER_ID=test-worker\n"
        "NO_PROXY=10.144.144.1,127.0.0.1,localhost\n",
        encoding="utf-8",
    )
    s = Settings(_env_file=str(env_file))
    assert s.domain == "elderly-care"

