"""build_openai_client 超时收敛（#113）：默认连接 10s / 读写 300s，显式传参覆盖。

此前 timeout=None → openai SDK 默认 600s（代理路径另写 600s）——上游挂死时
LLM 调用卡 10 分钟 ×重试次数，占死 worker 槽。默认超时在构造点单点收敛，
LLM 调用（gpt_factory）与 groq 转写都吃这个默认。
"""
import os
import tempfile
import unittest
from unittest import mock

import httpx
import openai

from app.gpt.gpt_factory import GPTFactory
from app.models.model_config import ModelConfig
from app.utils.openai_client import build_openai_client


class BuildOpenaiClientTimeoutTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {
            "VIDEONOTE_DATA_DIR": root, "VIDEONOTE_CONFIG_DIR": root, "NOTE_OUTPUT_DIR": root,
        }))
        # CI or the developer's proxy must not silently turn a direct test into a proxy test.
        self.proxy = self.enterContext(mock.patch(
            "app.utils.openai_client.ProxyConfigManager.get_proxy_url", return_value=None,
        ))

    def test_default_timeout_bounded(self):
        # 缺省 → 连接 10s 快速失败 + 读写 300s 兜底死读（不再吃 SDK 600s 默认）
        client = self.enterContext(build_openai_client("test-key", "https://api.example.com"))
        self.assertEqual(client.timeout.connect, 10.0)
        self.assertEqual(client.timeout.read, 300.0)

    def test_explicit_timeout_override(self):
        # 显式传参覆盖（连通性测试 15s 等），不被默认值抢走（float 原样交给 SDK）
        for timeout in (15.0, 0.0):
            with build_openai_client("test-key", "https://api.example.com", timeout=timeout) as client:
                self.assertEqual(client.timeout, timeout)

    def test_proxy_path_uses_same_timeout(self):
        self.proxy.return_value = "http://127.0.0.1:9999"
        client = self.enterContext(build_openai_client("test-key", "https://api.example.com"))
        self.assertEqual(client.timeout.connect, 10.0)
        self.assertEqual(client.timeout.read, 300.0)
        self.assertIsInstance(client._client, openai.DefaultHttpxClient)
        self.assertEqual(client._client.timeout, client.timeout)

    def test_custom_provider_uses_sdk_timeout_in_generate_note_path(self):
        # #81: uvx resolves the published SDK independently of the repository lockfile.
        config = ModelConfig("demo", "custom", "test-key", "https://example.com/v1", "demo-model")
        with GPTFactory.from_config(config).client as client:
            self.assertIsInstance(client.timeout, openai.Timeout)
            self.assertEqual(client.timeout.as_dict(), dict(connect=10, read=300, write=300, pool=300))

    def test_explicit_httpx_timeout_preserves_all_fields_with_either_sdk_backend(self):
        custom = httpx.Timeout(connect=2, read=45, write=12, pool=None)
        for proxy in (None, "http://127.0.0.1:9999"):
            self.proxy.return_value = proxy
            with build_openai_client("test-key", "https://example.com/v1", timeout=custom) as client:
                self.assertIsInstance(client.timeout, openai.Timeout)
                self.assertEqual(client.timeout.as_dict(), custom.as_dict())
                self.assertEqual(client._client.timeout.as_dict(), custom.as_dict())

    def test_proxy_client_closed_when_sdk_initialization_fails(self):
        self.proxy.return_value = "http://127.0.0.1:9999"
        with mock.patch("app.utils.openai_client.OpenAI", side_effect=ValueError("invalid config")) as sdk:
            with self.assertRaisesRegex(ValueError, "invalid config"):
                build_openai_client("test-key", "https://example.com/v1")
        self.assertTrue(sdk.call_args.kwargs["http_client"].is_closed)

    def test_empty_key_still_rejected(self):
        with self.assertRaises(ValueError):
            build_openai_client("", "https://api.example.com")


if __name__ == "__main__":
    unittest.main()
