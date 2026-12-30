"""CLI（videonote_mcp.cli）非交互子命令的契约测试。

覆盖 `providers` / `transcriber` / `export` 三个子命令：
- providers add/set/list：加密落盘、掩码不泄明文、交互取 key、错误路径（SystemExit）；
- transcriber set/list/preprocess/diarization：配置读写闭环；
- export list/export：格式清单、找不到任务、真实任务渲染出文件。

不碰真实网络 / 转写 / LLM。数据目录与 DB 由根 conftest 按 pid 隔离；
`main()` 的未知子命令错误路径也一并覆盖。

运行（仓库根目录）：
    .venv/bin/python tests/test_cli.py
"""
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import videonote_mcp.cli as cli
from app.db.provider_dao import delete_provider
from app.services.provider import ProviderService
from videonote_mcp.config import get_app_config


@pytest.fixture(autouse=True)
def clean_providers():
    """每个测试前清空供应商表，保证起点确定（同进程其他测试文件可能 seed 内置供应商）。"""
    for p in ProviderService.get_all_providers():
        delete_provider(p["id"])
    yield


def _cli_out(capsys):
    # cli.py 模块级 `builtins.print = _print_to_stderr`（MCP 场景防 stdio 污染）：
    # 默认 print 被重定向到 stderr，但显式 `file=sys.stdout` 的调用绕过重定向。
    # 断言取两流并集，不依赖具体落点。
    out, err = capsys.readouterr()
    return out + err


class TestProvidersCli:
    def test_add_and_list_masks_key(self, capsys):
        cli._providers_cli(
            ["add", "--name", "中转站A", "--base-url", "https://example.com/v1", "--api-key", "sk-test-secret-123456"]
        )
        out = _cli_out(capsys)
        assert "sk-test-secret-123456" not in out  # 明文绝不回显
        assert "已新增 中转站A" in out
        # 加密落盘（6g）：DB 里带 enc: 前缀，decrypt 后一致
        rows = ProviderService.get_all_providers()
        assert len(rows) == 1
        assert rows[0]["name"] == "中转站A"
        # safe 视图掩码：只露首尾
        safe = ProviderService.get_all_providers_safe()[0]
        masked = safe["api_key"]
        assert "sk-test-secret-123456" not in masked
        assert masked.startswith("sk-t") and masked.endswith("3456")

    def test_list_prints_masked_rows(self, capsys):
        cli._providers_cli(["add", "--name", "P1", "--base-url", "https://e.com/v1", "--api-key", "abcdefgh12345678"])
        capsys.readouterr()
        cli._providers_cli(["list"])
        out = _cli_out(capsys)
        assert "P1" in out
        assert "key=已填" in out
        assert "abcdefgh12345678" not in out  # 完整 key 不出现

    def test_add_interactive_key(self, capsys, monkeypatch):
        monkeypatch.setattr(cli, "_ask_secret", lambda prompt: "sk-interactive-key")
        cli._providers_cli(["add", "--name", "P2", "--base-url", "https://e.com/v1"])
        rows = ProviderService.get_all_providers()
        assert rows[0]["api_key"] == "sk-interactive-key"
        assert "已新增 P2" in _cli_out(capsys)

    def test_add_requires_name_and_base_url(self):
        with pytest.raises(SystemExit):
            cli._providers_cli(["add", "--name", "P3"])  # 缺 --base-url
        with pytest.raises(SystemExit):
            cli._providers_cli(["add", "--base-url", "https://e.com/v1"])  # 缺 --name

    def test_set_api_key_updates_and_masks(self, capsys):
        cli._providers_cli(["add", "--name", "P4", "--base-url", "https://e.com/v1", "--api-key", "old-key-1234"])
        capsys.readouterr()
        pid = ProviderService.get_all_providers()[0]["id"]
        cli._providers_cli(["set", pid, "--api-key", "new-key-5678"])
        assert ProviderService.get_provider_by_id(pid)["api_key"] == "new-key-5678"
        out = _cli_out(capsys)
        assert "new-key-5678" not in out

    def test_set_requires_at_least_one_field(self):
        with pytest.raises(SystemExit) as ei:
            cli._providers_cli(["set", "some-id"])
        assert ei.value.code == 2  # argparse 用法错误

    def test_set_missing_provider(self, capsys):
        with pytest.raises(SystemExit) as ei:
            cli._providers_cli(["set", "nonexistent-id", "--name", "X"])
        assert ei.value.code == 1
        assert "不存在" in capsys.readouterr().err

    def test_add_duplicate_name_clean_exit(self, capsys):
        """重名 add 此前裸 traceback（向导有捕获、CLI 无）——现在打印原因后退出，
        不把堆栈甩给用户（#124 A2）。"""
        cli._providers_cli(["add", "--name", "同名源", "--base-url", "https://a.com/v1", "--api-key", "sk-1"])
        capsys.readouterr()
        with pytest.raises(SystemExit) as ei:
            cli._providers_cli(["add", "--name", "同名源", "--base-url", "https://b.com/v1", "--api-key", "sk-2"])
        assert ei.value.code == 1
        err = capsys.readouterr().err
        assert "供应商名称已存在" in err
        assert "Traceback" not in err
        # 第二次 add 未落库：仍只有一条
        rows = ProviderService.get_all_providers()
        assert len(rows) == 1


class TestTranscriberCli:
    def test_set_fast_whisper_and_list(self, capsys):
        cli._transcriber_cli(["set", "fast-whisper", "--size", "small"])
        out = _cli_out(capsys)
        assert "fast-whisper / small" in out
        capsys.readouterr()
        cli._transcriber_cli(["list"])
        out = _cli_out(capsys)
        assert "当前引擎: fast-whisper / small" in out
        assert "可选引擎" in out

    def test_set_local_engine_defaults_size(self, capsys):
        cli._transcriber_cli(["set", "mlx-whisper"])
        out = _cli_out(capsys)
        assert "mlx-whisper / small" in out  # 本地引擎未给 --size 时默认 small

    def test_set_cloud_engine_no_size(self, capsys):
        cli._transcriber_cli(["set", "groq"])
        # 云端引擎无 size 概念：配置文件保留旧值，不提示本地下载
        out = _cli_out(capsys)
        assert "已切换: groq /" in out
        assert "本地模型还需下载" not in out

    def test_set_invalid_engine(self):
        with pytest.raises(SystemExit) as ei:
            cli._transcriber_cli(["set", "not-an-engine"])
        assert ei.value.code == 2

    def test_set_invalid_size_rejected(self, capsys):
        # set --size 是自由串（download 才有 choices）：非法尺寸持久化后运行时才炸，
        # 与 MCP set_transcriber 同口径入口拒绝（#108）
        with pytest.raises(SystemExit) as ei:
            cli._transcriber_cli(["set", "fast-whisper", "--size", "bogus-size"])
        assert ei.value.code == 1
        assert "未知 whisper 模型尺寸" in capsys.readouterr().err

    def test_set_repo_id_size_accepted(self, capsys):
        # 含 "/" 的 HF repo_id 是合法输入（resolve 直通），不得误伤
        cli._transcriber_cli(["set", "fast-whisper", "--size", "Systran/faster-whisper-small"])
        assert "fast-whisper / Systran/faster-whisper-small" in _cli_out(capsys)

    def test_preprocess_toggle(self, capsys):
        cli._transcriber_cli(["preprocess", "on"])
        assert "音频预处理: 开" in _cli_out(capsys)
        capsys.readouterr()
        cli._transcriber_cli(["preprocess", "off"])
        assert "音频预处理: 关" in _cli_out(capsys)

    def test_diarization_toggle(self, capsys):
        cli._transcriber_cli(["diarization", "on"])
        assert "说话人分离: 开" in _cli_out(capsys)
        capsys.readouterr()
        cli._transcriber_cli(["diarization", "off"])
        assert "说话人分离: 关" in _cli_out(capsys)


class TestProxyCli:
    def test_set_and_list(self, capsys):
        cli._proxy_cli(["set", "http://127.0.0.1:7897"])
        # 展示走 sanitize_url：userinfo/query 剥离，无 path 时补尾斜杠（#140 A5）
        assert "代理已启用: http://127.0.0.1:7897/" in _cli_out(capsys)
        capsys.readouterr()
        cli._proxy_cli(["list"])
        out = _cli_out(capsys)
        assert "http://127.0.0.1:7897/" in out
        assert "配置文件启用" in out

    def test_env_proxy_credentials_masked(self, capsys, monkeypatch):
        # 环境变量代理可能带 user:pass@：list 只留 host，不落凭据（#140 A5）。
        # 先关掉配置文件启用态（前序用例可能留下 enabled 配置），确保走 env 分支
        cli._proxy_cli(["off"])
        capsys.readouterr()
        monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@127.0.0.1:7897")
        cli._proxy_cli(["list"])
        out = _cli_out(capsys)
        assert "user:secret" not in out
        assert "http://127.0.0.1:7897/" in out
        assert "环境变量" in out

    def test_list_masks_credentials(self, capsys):
        # 代理 URL 可带 user:pass@：list 只留 host，不落凭据（与 _apply_proxy 日志同口径）
        cli._proxy_cli(["set", "http://user:secret@127.0.0.1:7897"])
        capsys.readouterr()
        cli._proxy_cli(["list"])
        out = _cli_out(capsys)
        assert "user:secret" not in out
        assert "http://127.0.0.1:7897" in out

    def test_off_falls_back_to_env(self, capsys, monkeypatch):
        cli._proxy_cli(["set", "http://127.0.0.1:7897"])
        capsys.readouterr()
        cli._proxy_cli(["off"])
        assert "代理已关闭" in _cli_out(capsys)
        monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:8080")
        capsys.readouterr()
        cli._proxy_cli(["list"])
        out = _cli_out(capsys)
        assert "http://10.0.0.1:8080" in out
        assert "环境变量" in out

    def test_set_missing_url(self):
        with pytest.raises(SystemExit) as ei:
            cli._proxy_cli(["set"])
        assert ei.value.code == 2


class TestCookieCli:
    def test_set_and_list_masks_value(self, capsys):
        cli._cookie_cli(["set", "youtube", "SID=abc; LOGIN_INFO=xyz"])
        out = _cli_out(capsys)
        assert "已保存 youtube 的 Cookie" in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        out = _cli_out(capsys)
        assert "youtube" in out
        assert "已配置" in out
        assert "abc" not in out  # 不显示明文
        assert "xyz" not in out

    def test_from_browser_and_list(self, capsys):
        cli._cookie_cli(["from-browser", "youtube", "safari"])
        out = _cli_out(capsys)
        assert "youtube 将直接读取 safari 的登录态" in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        out = _cli_out(capsys)
        assert "youtube: 浏览器（safari）" in out

    def test_from_browser_keeps_manual_cookie(self, capsys):
        # set 与 from-browser 互不覆盖（#C2）
        cli._cookie_cli(["set", "youtube", "SID=abc"])
        capsys.readouterr()
        cli._cookie_cli(["from-browser", "youtube", "chrome"])
        capsys.readouterr()
        cli._cookie_cli(["list"])
        out = _cli_out(capsys)
        assert "浏览器（chrome）" in out
        assert "手动 cookie" in out

    def test_clear(self, capsys):
        cli._cookie_cli(["set", "youtube", "SID=abc"])
        capsys.readouterr()
        cli._cookie_cli(["clear", "youtube"])
        out = _cli_out(capsys)
        assert "已清除 youtube" in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        assert "未配置" in _cli_out(capsys)

    def test_invalid_platform(self):
        with pytest.raises(SystemExit) as ei:
            cli._cookie_cli(["set", "vimeo", "x=1"])
        assert ei.value.code == 2

    def test_set_xiaoyuzhou_masks_value(self, capsys):
        cli._cookie_cli(["set", "xiaoyuzhou", "x-jike-access-token=secret-jwt"])
        assert "已保存 xiaoyuzhou" in _cli_out(capsys)
        capsys.readouterr()
        cli._cookie_cli(["list"])
        out = _cli_out(capsys)
        assert "xiaoyuzhou" in out
        assert "secret-jwt" not in out

    def test_from_browser_rejects_xiaoyuzhou(self):
        with pytest.raises(SystemExit) as ei:
            cli._cookie_cli(["from-browser", "xiaoyuzhou", "safari"])
        assert ei.value.code == 2

    def test_from_browser_rejects_xiaohongshu(self):
        with pytest.raises(SystemExit) as ei:
            cli._cookie_cli(["from-browser", "xiaohongshu", "safari"])
        assert ei.value.code == 2

    def test_set_xiaohongshu_masks_value(self, capsys):
        cli._cookie_cli(["set", "xiaohongshu", "web_session=secret-sess; a1=aaa"])
        assert "已保存 xiaohongshu" in _cli_out(capsys)
        capsys.readouterr()
        cli._cookie_cli(["list"])
        out = _cli_out(capsys)
        assert "xiaohongshu" in out
        assert "secret-sess" not in out
        capsys.readouterr()
        cli._cookie_cli(["clear", "xiaohongshu"])


class TestLoginYoutube:
    def test_browser_success_saves_and_verifies(self, capsys, monkeypatch):
        monkeypatch.setattr(cli, "_verify_youtube_login", lambda **kw: "")
        cli._login_youtube(["--browser", "safari"])
        out = _cli_out(capsys)
        assert "访问测试通过" in out and "登录态有效" not in out
        # 配置已保存（cookie list 可见）
        capsys.readouterr()
        cli._cookie_cli(["list"])
        assert "youtube: 浏览器（safari）" in _cli_out(capsys)
        # 清理：不污染共享 downloader.json（其它测试假设 youtube 无 browser 配置）
        capsys.readouterr()
        cli._cookie_cli(["clear", "youtube"])

    def test_browser_failure_reports_and_exits(self, capsys, monkeypatch):
        monkeypatch.setattr(cli, "_verify_youtube_login", lambda **kw: "Read error")
        with pytest.raises(SystemExit) as ei:
            cli._login_youtube(["--browser", "chrome"])
        assert ei.value.code == 1
        out = _cli_out(capsys)
        assert "验证失败" in out
        assert "Read error" in out

    def test_browser_failure_exit_on_fail_false_returns(self, capsys, monkeypatch):
        monkeypatch.setattr(cli, "_verify_youtube_login", lambda **kw: "Read error")
        cli._login_youtube(["--browser", "chrome"], exit_on_fail=False)
        assert "验证失败" in _cli_out(capsys)

    def test_invalid_browser(self):
        with pytest.raises(SystemExit) as ei:
            cli._login_youtube(["--browser", "netscape"])
        assert ei.value.code == 2

    @pytest.mark.parametrize("source", [{"browser": "chrome"}, {"cookie": "SID=test-value"}])
    def test_failed_access_test_keeps_original_settings(self, source, tmp_path, monkeypatch, capsys):
        from app.services.cookie_manager import CookieConfigManager

        monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
        mgr = CookieConfigManager()
        mgr.set_browser("youtube", "firefox")
        before = mgr.path.read_bytes()
        monkeypatch.setattr(cli, "_verify_youtube_login", lambda **kw: "Read error SID=test-value" if kw["cookie"] else "Read error")
        cli._test_youtube_source(**source, exit_on_fail=False)
        out = _cli_out(capsys)
        assert "原设置已保留" in out and "test-value" not in out
        assert mgr.path.read_bytes() == before

    def test_manual_source_supersedes_browser_after_access_test(self, monkeypatch, tmp_path, capsys):
        from app.services.cookie_manager import CookieConfigManager

        monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
        mgr = CookieConfigManager()
        mgr.set_browser("youtube", "edge")
        monkeypatch.setattr(cli, "_verify_youtube_login", lambda **kw: "")
        cli._test_youtube_source(cookie="SID=test-value")
        assert mgr.get("youtube") == "SID=test-value" and not mgr.get_browser("youtube")
        assert "test-value" not in _cli_out(capsys)

    def test_invalid_manual_source_is_not_verified_or_saved(self, monkeypatch, tmp_path, capsys):
        from app.services.cookie_manager import CookieConfigManager

        monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
        mgr = CookieConfigManager()
        mgr.set_browser("youtube", "chrome")
        verify = mock.Mock()
        monkeypatch.setattr(cli, "_verify_youtube_login", verify)
        cli._test_youtube_source(cookie="not-a-cookie", exit_on_fail=False)
        verify.assert_not_called()
        assert mgr.get_browser("youtube") == "chrome"
        assert "原设置已保留" in _cli_out(capsys)

    def test_unknown_platform_rejected(self, capsys):
        with pytest.raises(SystemExit) as ei:
            cli._login_cli(["vimeo"])
        assert ei.value.code == 2
        err = capsys.readouterr().err
        assert "未知平台" in err
        assert "xiaoyuzhou" in err
        assert "xiaohongshu" in err
        assert "douyin" in err


class _FakeXyzResp:
    def __init__(self, status_code, json_data, headers=None, content=b"{}"):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}
        self.content = content if json_data is None else b"{}"
        self.cookies = {}

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json


class _FakeXyzSession:
    def __init__(self, posts):
        self.headers = {}
        self.cookies = mock.Mock()
        self.cookies.get.return_value = ""
        self._posts = list(posts)
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        if not self._posts:
            raise AssertionError(f"unexpected POST {url}")
        return self._posts.pop(0)


class TestLoginXiaoyuzhou:
    def test_token_flag_saves_and_verifies(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = "ref-tok" if "refresh" in message else "acc-tok"
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        monkeypatch.setattr(
            "app.downloaders.xiaoyuzhou_subtitle.verify_xiaoyuzhou_login",
            lambda: "",
        )
        cli._login_xiaoyuzhou(["--token"])
        out = _cli_out(capsys)
        assert "登录态有效" in out
        assert "acc-tok" not in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        listed = _cli_out(capsys)
        assert "xiaoyuzhou" in listed
        assert "acc-tok" not in listed
        capsys.readouterr()
        cli._cookie_cli(["clear", "xiaoyuzhou"])

    def test_token_empty_access_cancels(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = ""
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        cli._login_xiaoyuzhou(["--token"])
        assert "已取消" in _cli_out(capsys)

    def test_qr_saves_tokens_without_printing_them(self, capsys, monkeypatch):
        create = _FakeXyzResp(
            200,
            {"id": "qr-id-1", "url": "https://h5.xiaoyuzhoufm.com/oauth?qrcode_id=qr-id-1"},
        )
        wait = _FakeXyzResp(200, {"status": "WAITTING"})
        scanned = _FakeXyzResp(200, {"status": "SCANNED"})
        confirmed = _FakeXyzResp(
            200,
            {"status": "CONFIRMED"},
            headers={
                "x-jike-access-token": "acc-from-qr",
                "x-jike-refresh-token": "ref-from-qr",
            },
        )
        session = _FakeXyzSession([create, wait, scanned, confirmed])
        monkeypatch.setattr("app.utils.url_safety.PublicOnlySession", lambda: session)
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: print(f"QR:{data}", file=sys.stdout))
        monkeypatch.setattr(
            "app.downloaders.xiaoyuzhou_subtitle.verify_xiaoyuzhou_login",
            lambda: "",
        )
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_xiaoyuzhou([])
        out = _cli_out(capsys)
        assert "已保存小宇宙登录态" in out
        assert "已扫码" in out
        assert "acc-from-qr" not in out
        assert "ref-from-qr" not in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        listed = _cli_out(capsys)
        assert "xiaoyuzhou" in listed
        assert "acc-from-qr" not in listed
        capsys.readouterr()
        cli._cookie_cli(["clear", "xiaoyuzhou"])

    def test_qr_expired_code_21(self, capsys, monkeypatch):
        create = _FakeXyzResp(
            200,
            {"id": "qr-id-2", "url": "https://h5.xiaoyuzhoufm.com/oauth?qrcode_id=qr-id-2"},
        )
        expired = _FakeXyzResp(401, {"code": 21, "toast": "二维码已失效"})
        session = _FakeXyzSession([create, expired])
        monkeypatch.setattr("app.utils.url_safety.PublicOnlySession", lambda: session)
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: None)
        cli._login_xiaoyuzhou([])
        assert "已过期" in _cli_out(capsys)

    def test_qr_create_failure_exits(self, capsys, monkeypatch):
        session = _FakeXyzSession([_FakeXyzResp(400, {"toast": "参数错误"})])
        monkeypatch.setattr("app.utils.url_safety.PublicOnlySession", lambda: session)
        with pytest.raises(SystemExit) as ei:
            cli._login_xiaoyuzhou([])
        assert ei.value.code == 1
        assert "生成二维码失败" in capsys.readouterr().err


class TestLoginXiaohongshu:
    def test_cookie_flag_saves_without_printing(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = "web_session=sess-tok; a1=aaa"
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        monkeypatch.setattr(
            "app.downloaders.xiaohongshu_auth.verify_xiaohongshu_login",
            lambda: "",
        )
        cli._login_xiaohongshu(["--cookie"])
        out = _cli_out(capsys)
        assert "登录态有效" in out
        assert "sess-tok" not in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        listed = _cli_out(capsys)
        assert "xiaohongshu" in listed
        assert "sess-tok" not in listed
        capsys.readouterr()
        cli._cookie_cli(["clear", "xiaohongshu"])

    def test_cookie_empty_cancels(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = ""
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        cli._login_xiaohongshu(["--cookie"])
        assert "已取消" in _cli_out(capsys)

    def test_qr_saves_without_printing_session(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                return {"qr_id": "qid", "code": "c1", "url": "xhsdiscover://login?qid=qid"}

            def poll_qr(self, qr_id, code):
                return {"code_status": 2, "login_info": {"session": "sess-from-qr"}}

            def persist(self):
                from app.services.cookie_manager import CookieConfigManager

                CookieConfigManager().set("xiaohongshu", "web_session=sess-from-qr; a1=aaa")
                return ""

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_xiaohongshu_qr_session", lambda: _Auth())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: print(f"QR:{data}", file=sys.stdout))
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_xiaohongshu([])
        out = _cli_out(capsys)
        assert "已保存小红书登录态" in out
        assert "sess-from-qr" not in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        listed = _cli_out(capsys)
        assert "xiaohongshu" in listed
        assert "sess-from-qr" not in listed
        capsys.readouterr()
        cli._cookie_cli(["clear", "xiaohongshu"])

    def test_qr_expired(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                return {"qr_id": "qid", "code": "c1", "url": "xhsdiscover://x"}

            def poll_qr(self, qr_id, code):
                return {"code_status": 3}

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_xiaohongshu_qr_session", lambda: _Auth())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: None)
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_xiaohongshu([])
        assert "已过期" in _cli_out(capsys)

    def test_qr_create_failure_exits(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                raise RuntimeError("sign error")

        monkeypatch.setattr(cli, "_open_xiaohongshu_qr_session", lambda: _Auth())
        with pytest.raises(SystemExit) as ei:
            cli._login_xiaohongshu([])
        assert ei.value.code == 1
        assert "生成二维码失败" in capsys.readouterr().err


class TestLoginDouyin:
    def test_cookie_flag_saves_without_printing(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = "sessionid=sess-tok; ttwid=aaa"
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        monkeypatch.setattr(
            "app.downloaders.douyin_auth.verify_douyin_login",
            lambda: "",
        )
        cli._login_douyin(["--cookie"])
        out = _cli_out(capsys)
        assert "登录态有效" in out
        assert "sess-tok" not in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        listed = _cli_out(capsys)
        assert "douyin" in listed
        assert "sess-tok" not in listed
        capsys.readouterr()
        cli._cookie_cli(["clear", "douyin"])

    def test_cookie_empty_cancels(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = ""
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        cli._login_douyin(["--cookie"])
        assert "已取消" in _cli_out(capsys)

    def test_cookie_without_sessionid_exits(self, capsys, monkeypatch):
        import InquirerPy.inquirer as inq_mod

        def _secret(message="", **kwargs):
            box = mock.Mock()
            box.execute.return_value = "ttwid=only-tt"
            return box

        monkeypatch.setattr(inq_mod, "secret", _secret)
        with pytest.raises(SystemExit) as ei:
            cli._login_douyin(["--cookie"])
        assert ei.value.code == 1
        assert "sessionid" in capsys.readouterr().err

    def test_qr_saves_without_printing_session(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                return {"token": "tok", "url": "https://www.douyin.com/scan?token=tok"}

            def poll_qr(self, token):
                return {
                    "status": "3",
                    "redirect_url": "https://www.douyin.com/?ticket=1",
                }

            def finalize(self, redirect_url):
                self.redirect = redirect_url

            def persist(self):
                from app.services.cookie_manager import CookieConfigManager

                CookieConfigManager().set("douyin", "sessionid=sess-from-qr; ttwid=tt")
                return ""

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_douyin_qr_session", lambda: _Auth())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: print(f"QR:{data}", file=sys.stdout))
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_douyin([])
        out = _cli_out(capsys)
        assert "已保存抖音登录态" in out
        assert "sess-from-qr" not in out
        capsys.readouterr()
        cli._cookie_cli(["list"])
        listed = _cli_out(capsys)
        assert "douyin" in listed
        assert "sess-from-qr" not in listed
        capsys.readouterr()
        cli._cookie_cli(["clear", "douyin"])

    def test_qr_scanned_then_success(self, capsys, monkeypatch):
        class _Auth:
            def __init__(self):
                self.n = 0

            def create_qr(self):
                return {"token": "tok", "url": "https://www.douyin.com/scan?token=tok"}

            def poll_qr(self, token):
                self.n += 1
                if self.n == 1:
                    return {"status": "2", "redirect_url": ""}
                return {
                    "status": "3",
                    "redirect_url": "https://www.douyin.com/?ticket=1",
                }

            def finalize(self, redirect_url):
                pass

            def persist(self):
                from app.services.cookie_manager import CookieConfigManager

                CookieConfigManager().set("douyin", "sessionid=sess-from-qr")
                return ""

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_douyin_qr_session", lambda: _Auth())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: None)
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_douyin([])
        out = _cli_out(capsys)
        assert "已扫码" in out
        assert "已保存抖音登录态" in out
        capsys.readouterr()
        cli._cookie_cli(["clear", "douyin"])

    def test_qr_expired(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                return {"token": "tok", "url": "https://www.douyin.com/scan?token=tok"}

            def poll_qr(self, token):
                return {"status": "5", "redirect_url": ""}

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_douyin_qr_session", lambda: _Auth())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: None)
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_douyin([])
        assert "已过期" in _cli_out(capsys)

    def test_qr_create_failure_exits(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                raise RuntimeError("sign error")

        monkeypatch.setattr(cli, "_open_douyin_qr_session", lambda: _Auth())
        with pytest.raises(SystemExit) as ei:
            cli._login_douyin([])
        assert ei.value.code == 1
        assert "生成二维码失败" in capsys.readouterr().err

    def test_qr_browser_unavailable_falls_back_to_http(self, capsys, monkeypatch):
        from app.downloaders.douyin_browser import BrowserQrUnavailable

        class _Browser:
            def create_qr(self):
                raise BrowserQrUnavailable("no chrome")

            def close(self):
                pass

        class _Http:
            def create_qr(self):
                return {"token": "tok", "url": "https://www.douyin.com/scan?token=tok"}

            def poll_qr(self, token):
                return {
                    "status": "3",
                    "redirect_url": "https://www.douyin.com/?ticket=1",
                }

            def finalize(self, redirect_url):
                pass

            def persist(self):
                from app.services.cookie_manager import CookieConfigManager

                CookieConfigManager().set("douyin", "sessionid=sess-from-http")
                return ""

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_douyin_qr_session", lambda: _Browser())
        monkeypatch.setattr("app.downloaders.douyin_auth.DouyinAuth", lambda *a, **k: _Http())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: None)
        monkeypatch.setattr("builtins.input", lambda *_: "")
        cli._login_douyin([])
        captured = capsys.readouterr()
        assert "浏览器扫码不可用" in captured.err
        assert "已保存抖音登录态" in captured.out
        cli._cookie_cli(["clear", "douyin"])

    def test_qr_finalize_rejects_foreign_host(self, capsys, monkeypatch):
        class _Auth:
            def create_qr(self):
                return {"token": "tok", "url": "https://www.douyin.com/scan?token=tok"}

            def poll_qr(self, token):
                return {"status": "3", "redirect_url": "https://evil.example/cb"}

            def finalize(self, redirect_url):
                raise ValueError("登录回调域名不是抖音官方（evil.example）")

            def close(self):
                pass

        monkeypatch.setattr(cli, "_open_douyin_qr_session", lambda: _Auth())
        monkeypatch.setattr(time, "sleep", lambda *_: None)
        monkeypatch.setattr(cli, "_print_ascii_qr", lambda data: None)
        with pytest.raises(SystemExit) as ei:
            cli._login_douyin([])
        assert ei.value.code == 1
        err = capsys.readouterr().err
        assert "官方" in err
        assert "evil.example" in err


class TestExportCli:
    def test_export_list_formats(self, capsys):
        cli._export_cli(["list"])
        out = _cli_out(capsys)
        assert "srt" in out and "vtt" in out and "json" in out

    def test_export_missing_task(self, capsys):
        with pytest.raises(SystemExit) as ei:
            cli._export_cli(["export", "00000000-0000-0000-0000-000000000000"])
        assert ei.value.code == 1
        err = capsys.readouterr().err
        assert "找不到任务" in err

    def test_export_renders_real_task(self, capsys):
        task_id = str(uuid.uuid4())
        note_out = Path(os.environ["NOTE_OUTPUT_DIR"])
        task_dir = note_out / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "result.json").write_text(
            json.dumps(
                {
                    "transcript": {
                        "language": "zh",
                        "full_text": "你好 世界",
                        "segments": [{"start": 0.0, "end": 1.5, "text": "你好"}, {"start": 1.5, "end": 3.0, "text": "世界"}],
                    }
                }
            ),
            encoding="utf-8",
        )
        cli._export_cli(["export", task_id, "--format", "srt"])
        out = _cli_out(capsys)
        assert "✓ 已导出 1 个格式" in out
        srt_file = task_dir / "gen" / "transcript.srt"
        assert srt_file.is_file()
        content = srt_file.read_text(encoding="utf-8")
        assert "你好" in content and "00:00:01,500" in content

    def test_export_unknown_format_rejected(self, capsys):
        # 未知格式此前被 exporter 静默丢弃后仍打印「✓ 已导出 N 个格式」→
        # 用户以为导出齐了实际缺文件；现在入口拒绝并退出（#120 C4）
        with pytest.raises(SystemExit) as ei:
            cli._export_cli(["export", str(uuid.uuid4()), "--format", "srt,bogus"])
        assert ei.value.code == 1
        err = capsys.readouterr().err
        assert "未知导出格式" in err and "bogus" in err
        assert "已导出" not in err

    def test_export_invalid_task_id_rejected(self, capsys):
        # task_id 进路径拼接前校验格式（与 MCP _validate_task_id 同源正则，防 ../ 逃逸）
        with pytest.raises(SystemExit) as ei:
            cli._export_cli(["export", "../escape/../../etc", "--format", "srt"])
        assert ei.value.code == 1
        assert "非法 task_id" in capsys.readouterr().err

    def test_export_default_formats_is_srt_only(self, capsys):
        """缺省格式统一为 ["srt"]（与 MCP export_transcript 同源，#123 A6）——
        旧实现回退全三种，CLI/MCP 行为漂移。"""
        from videonote_mcp.config import get_app_config

        app_cfg = get_app_config()
        if "default_export_formats" in app_cfg:
            cli.remove_app_config("default_export_formats")
        task_id = str(uuid.uuid4())
        note_out = Path(os.environ["NOTE_OUTPUT_DIR"])
        task_dir = note_out / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "result.json").write_text(
            json.dumps(
                {
                    "transcript": {
                        "language": "zh",
                        "full_text": "缺省 格式",
                        "segments": [{"start": 0.0, "end": 1.0, "text": "缺省"}],
                    }
                }
            ),
            encoding="utf-8",
        )
        cli._export_cli(["export", task_id])  # 无 --format、无 app_config 默认
        out = _cli_out(capsys)
        assert "✓ 已导出 1 个格式" in out
        assert (task_dir / "gen" / "transcript.srt").is_file()
        assert not (task_dir / "gen" / "transcript.vtt").is_file()
        assert not (task_dir / "gen" / "transcript.export.json").is_file()

    def test_export_corrupt_cache_falls_back_to_result(self, capsys):
        task_id = str(uuid.uuid4())
        note_out = Path(os.environ["NOTE_OUTPUT_DIR"])
        task_dir = note_out / task_id
        (task_dir / "gen").mkdir(parents=True, exist_ok=True)
        # 规范来源 gen/transcript.json 损坏 → 警告 + 回退 result.json（同源，docs/05 #16）
        (task_dir / "gen" / "transcript.json").write_text("{broken json", encoding="utf-8")
        (task_dir / "result.json").write_text(
            json.dumps(
                {
                    "transcript": {
                        "language": "zh",
                        "full_text": "回退内容",
                        "segments": [{"start": 0.0, "end": 1.0, "text": "回退内容"}],
                    }
                }
            ),
            encoding="utf-8",
        )
        cli._export_cli(["export", task_id, "--format", "srt"])
        out = _cli_out(capsys)
        assert "转写缓存损坏" in out
        assert "✓ 已导出 1 个格式" in out
        srt_file = task_dir / "gen" / "transcript.srt"
        assert srt_file.is_file() and "回退内容" in srt_file.read_text(encoding="utf-8")

    def test_export_corrupt_result_reports_damage(self, capsys):
        task_id = str(uuid.uuid4())
        note_out = Path(os.environ["NOTE_OUTPUT_DIR"])
        task_dir = note_out / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        # 无 gen/transcript.json，result.json 也损坏 → 报「结果文件损坏」而不是裸 traceback
        (task_dir / "result.json").write_text("not-json-at-all", encoding="utf-8")
        with pytest.raises(SystemExit) as ei:
            cli._export_cli(["export", task_id, "--format", "srt"])
        assert ei.value.code == 1
        err = capsys.readouterr().err
        assert "结果文件损坏" in err

    def test_export_garbage_default_formats_falls_back(self, capsys):
        """app_config.default_export_formats 非列表（手滑写成字符串 "srt"）→ 回退默认
        ["srt"] 正常导出——旧实现 `set("srt")` 把合法格式拆成字符报「未知导出格式
        'r','s','t'」（#124 A4，与 MCP 端 #107 守卫同源）。"""
        cli.set_app_config("default_export_formats", "srt")  # 垃圾配置：字符串非列表
        try:
            task_id = str(uuid.uuid4())
            note_out = Path(os.environ["NOTE_OUTPUT_DIR"])
            task_dir = note_out / task_id
            task_dir.mkdir(parents=True, exist_ok=True)
            (task_dir / "result.json").write_text(
                json.dumps(
                    {
                        "transcript": {
                            "language": "zh",
                            "full_text": "垃圾配置回退",
                            "segments": [{"start": 0.0, "end": 1.0, "text": "垃圾配置回退"}],
                        }
                    }
                ),
                encoding="utf-8",
            )
            cli._export_cli(["export", task_id])  # 无 --format → 走缺省链
            out = _cli_out(capsys)
            assert "✓ 已导出 1 个格式" in out
            assert "未知导出格式" not in out
            assert (task_dir / "gen" / "transcript.srt").is_file()
        finally:
            cli.remove_app_config("default_export_formats")


class _InqResult:
    """InquirerPy prompt 的 .execute() 返回体。"""

    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class _FakeInq:
    """InquirerPy 替身：按脚本序列逐项回答（select/text/secret 都走 .execute()）。"""

    def __init__(self, script):
        self.script = list(script)

    def _next(self, kind):
        got_kind, value = self.script.pop(0)
        assert got_kind == kind, f"期望 {got_kind!r}，但调用的是 {kind!r}"
        return value

    def select(self, message, choices=None, keybindings=None, default=None):
        return _InqResult(self._next("select"))

    def confirm(self, message, default=False, keybindings=None):
        return _InqResult(self._next("confirm"))

    def text(self, message, keybindings=None, default=""):
        return _InqResult(self._next("text"))

    def secret(self, message, keybindings=None):
        return _InqResult(self._next("secret"))


class TestSetupCookieMenu:
    def test_cookie_status_distinguishes_saved_login_and_empty_config(self, tmp_path):
        from app.services.cookie_manager import CookieConfigManager

        mgr = CookieConfigManager(filepath=str(tmp_path / "downloader.json"))
        assert cli._cookie_status_text(mgr, "bilibili") == "未配置"
        mgr.set("bilibili", "SESSDATA=test")
        assert cli._cookie_status_text(mgr, "bilibili") == "已配置"
        assert "SESSDATA=test" not in cli._cookie_status_text(mgr, "bilibili")
        mgr.set_browser("youtube", "chrome")
        assert cli._cookie_status_text(mgr, "youtube") == "已配置 · Chrome"

    @pytest.mark.parametrize("platform", ["bilibili", "douyin", "kuaishou"])
    def test_browser_only_legacy_config_does_not_count_as_login(self, tmp_path, monkeypatch, platform):
        from app.services.cookie_manager import CookieConfigManager

        monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
        mgr = CookieConfigManager()
        mgr.set_browser(platform, "chrome")
        assert cli._cookie_status_text(mgr, platform) == "需重新配置"
        assert cli._login_summary() == "尚未配置"
        inq = mock.Mock()
        inq.select.return_value.execute.return_value = "back"
        cli._wizard_cookie_platform(inq, platform)
        actions = [item["value"] for item in inq.select.call_args.kwargs["choices"]]
        assert "browser" not in actions and "clear" in actions and "manual" in actions
        assert mgr.get_browser(platform) == "chrome"
        mgr.set(platform, "token=example")
        assert cli._cookie_status_text(mgr, platform) == "已配置"
        assert cli._login_summary() == "已配置 1 个平台"

    def test_invalid_nested_cookie_values_do_not_count_as_login(self, monkeypatch, tmp_path, capsys):
        from app.services.cookie_manager import CookieConfigManager

        monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
        mgr = CookieConfigManager()
        mgr.path.write_text('{"youtube":{"cookie":{"secret":1},"browser":["secret"]}}')
        assert cli._cookie_status_text(mgr, "youtube") == "未配置"
        assert cli._login_summary() == "尚未配置"
        cli._cookie_cli(["list"])
        assert "secret" not in _cli_out(capsys)

    def test_main_menu_has_dedicated_platform_login_section(self):
        captured = []

        class _MenuInq:
            def select(self, message, choices=None, keybindings=None, **kwargs):
                captured.append([choice["name"] for choice in choices])
                return _InqResult("exit")

        cli._wizard(_MenuInq())
        names = captured[0]
        assert names == ["Agent 管理", "平台登录", "语音转写", "视频理解", "笔记与导出", "任务管理",
                         "语言 / Language", "关于与更新", "退出"]
        assert all("（" not in name and "）" not in name for name in names)
        assert not any("LLM 供应商" in name for name in names)

    def test_agent_menu_dispatch_returns_to_setup(self, monkeypatch):
        from videonote_mcp import client_management

        calls = []
        monkeypatch.setattr(client_management, "wizard", lambda config, inq: calls.append((config, inq)))

        class _MenuInq:
            answers = iter(["agents", "exit"])

            def select(self, **kwargs):
                assert kwargs["default"] == "agents"
                return _InqResult(next(self.answers))

        inq = _MenuInq()
        cli._wizard(inq)
        assert calls == [(Path(os.environ["VIDEONOTE_CONFIG_DIR"]), inq)]

    @pytest.mark.parametrize("key", ["\x03", "\x1b"])
    def test_main_menu_real_interrupt_keys(self, key):
        from InquirerPy import inquirer
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            pipe.send_text(key)
            with pytest.raises(KeyboardInterrupt):
                cli._wizard(inquirer)

    def test_notes_and_video_have_separate_settings(self):
        captured = []

        class _SectionInq:
            def select(self, message, choices=None, keybindings=None, **kwargs):
                captured.append([choice["name"] for choice in choices])
                return _InqResult("back")

        cli._notes_menu(_SectionInq())
        cli._video_menu(_SectionInq())
        assert captured[0][1].split() == ["总结模型", "未填密钥"]
        assert not any("视频引擎" in name for name in captured[0])
        assert [item.split()[0] for item in captured[1][:4]] == ["辅助模型", "素材策略", "计算设备", "抽帧间隔"]


class TestWizardProviderCli:
    """setup 向导内供应商管理：#120 的错误就地消化（重名不崩 / edit 失败如实报）。"""

    def test_wizard_add_duplicate_name_does_not_crash(self, capsys):
        # 已有一个同名供应商 → add 抛 ValueError；向导应消化并提示「未新增」，向导继续
        ProviderService.add_provider(
            name="中转站A", api_key="sk-dup", base_url="https://a.com/v1",
            logo="custom", type_="custom",
        )
        fake = _FakeInq([
            ("select", ("add", None)),
            ("text", "中转站A"),  # 重名
            ("text", "https://relay.example.com/v1"),
            ("secret", "sk-key-2"),
            ("select", ("back", None)),  # 回到主菜单 → 退出
        ])
        cli._wizard_llm(fake)
        out = _cli_out(capsys)
        assert "未新增" in out
        assert "已新增" not in out
        # 已填的 key/base_url 不落库（add_provider 抛错前未 insert）
        rows = ProviderService.get_all_providers()
        assert len(rows) == 1 and rows[0]["name"] == "中转站A"
        assert rows[0]["api_key"] == "sk-dup"

    def test_wizard_add_success_path(self, capsys):
        fake = _FakeInq([
            ("select", ("add", None)),
            ("text", "新供应商"),
            ("text", "https://relay.example.com/v1"),
            ("secret", "sk-new"),
            ("select", ("back", None)),
        ])
        cli._wizard_llm(fake)
        assert "✓ 已新增 新供应商" in _cli_out(capsys)

    def test_edit_provider_failure_reported_not_faked(self, capsys):
        pid = ProviderService.add_provider(
            name="P9", api_key="sk-old", base_url="https://a.com/v1",
            logo="custom", type_="custom",
        )
        with mock.patch.object(ProviderService, "update_provider", return_value=None):
            fake = _FakeInq([("secret", "sk-new"), ("text", "")])  # 换 key，base_url 留空
            cli._edit_provider(fake, pid)
        out = _cli_out(capsys)
        # 失败必须如实报（此前失败也打印「已更新」，用户以为 key 已换，#120）
        assert "更新" in out and "失败" in out
        assert "✓ 已更新" not in out

    def test_edit_provider_reports_real_exception(self, capsys):
        """真实异常（DB 锁等）透传为 ValueError，向导捕获并报出原因，不伪装成「不存在」（#123 B8）。"""
        pid = ProviderService.add_provider(
            name="P9b", api_key="sk-old", base_url="https://a.com/v1",
            logo="custom", type_="custom",
        )
        with mock.patch.object(ProviderService, "update_provider",
                               side_effect=ValueError("更新供应商 p9b 失败: database is locked")):
            fake = _FakeInq([("secret", "sk-new"), ("text", "")])
            cli._edit_provider(fake, pid)  # 不抛异常（_edit_provider 内捕获）
        out = _cli_out(capsys)
        assert "database is locked" in out
        assert "✓ 已更新" not in out

    def test_update_provider_real_exception_raises(self):
        """ProviderService.update_provider 对 DB 异常抛 ValueError（此前 return None 吞掉）。"""
        # A2（docs/05 第 16 轮）把「供应商不存在」检查提前到 DAO 更新前：这里给出存在的
        # 假行，让流程走到 DAO update 抛异常，验证 DB 异常仍被透传成 ValueError。
        fake_row = mock.MagicMock()
        fake_row.base_url = "https://a.com/v1"
        fake_row.api_key = "sk-1"
        fake_row.enabled = 1
        with mock.patch("app.services.provider.get_provider_by_id", return_value=fake_row):
            with mock.patch("app.services.provider.update_provider",
                            side_effect=RuntimeError("sqlite database is locked")):
                with pytest.raises(ValueError) as ei:
                    ProviderService.update_provider("p-zzz", {"name": "x"})
        assert "sqlite database is locked" in str(ei.value)

    def test_edit_provider_success(self, capsys):
        pid = ProviderService.add_provider(
            name="P10", api_key="sk-old", base_url="https://a.com/v1",
            logo="custom", type_="custom",
        )
        fake = _FakeInq([("secret", "sk-new"), ("text", "")])
        cli._edit_provider(fake, pid)
        assert "✓ 已更新" in _cli_out(capsys)
        assert ProviderService.get_provider_by_id(pid)["api_key"] == "sk-new"


class TestWizardTranscriberDefaults:
    """转写引擎向导：#124 A1 当前引擎为 funasr 时默认光标位必须停在 funasr。

    旧实现 default 元组漏 "funasr"——funasr 用户进向导只想回车确认时，光标落在
    fast-whisper 上，多按一次回车就把引擎无意识切回 fast-whisper（配置被覆盖）。
    """

    def _capture_default(self, engine):
        from app.services.transcriber_config_manager import TranscriberConfigManager

        TranscriberConfigManager().update_config(engine)

        class _CaptureInq:
            def __init__(self):
                self.select_defaults = []

            def select(self, message, choices=None, keybindings=None, default=None):
                self.select_defaults.append(default)
                return _InqResult("back")  # 转写菜单的返回项 value 就是字符串 "back"

            def confirm(self, message, default=False, keybindings=None):
                return _InqResult(default)

            def text(self, message, keybindings=None, default=""):
                return _InqResult(default)

            def secret(self, message, keybindings=None):
                return _InqResult("")

        inq = _CaptureInq()
        cli._wizard_transcriber(inq)
        return inq.select_defaults

    def test_funasr_engine_default_is_funasr(self, capsys):
        defaults = self._capture_default("funasr")
        assert defaults and defaults[0] == "funasr"

    def test_fast_whisper_engine_default_is_fast_whisper(self, capsys):
        defaults = self._capture_default("fast-whisper")
        assert defaults and defaults[0] == "fast-whisper"

    def test_mlx_engine_default_is_mlx(self, capsys):
        defaults = self._capture_default("mlx-whisper")
        assert defaults and defaults[0] == "mlx-whisper"


class TestWizardCleanupGuard:
    """#122 A6：CLI 清理向导的运行中任务守卫（与 MCP cleanup_note/cleanup_all 对齐）。

    旧实现：向导无守卫，直接清理会把下载器/转写器正在写的目录删掉。
    CLI 看不到 MCP 内存状态，以磁盘 status.json 的终态判定。
    """

    def _make_task(self, status):
        from app.utils.task_manifest import get_note_dir

        tid = f"wizguard{uuid.uuid4().hex[:8]}"
        tdir = get_note_dir() / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "status.json").write_text(json.dumps({"status": status}), encoding="utf-8")
        return tid

    def test_cleanup_all_refuses_running_without_confirm(self, capsys):
        self._make_task("TRANSCRIBING")
        fake = _FakeInq([("confirm", False)])  # 守卫确认：拒绝强清
        with mock.patch("app.utils.task_manifest.cleanup_all_files") as m_clean:
            cli._wizard_data_cleanup_all(fake)
        m_clean.assert_not_called()
        out = _cli_out(capsys)
        assert "未终态" in out and "仍在运行" in out
        assert "✓ 全局清理完成" not in out

    def test_cleanup_all_proceeds_when_user_confirms(self, capsys):
        self._make_task("TRANSCRIBING")
        fake = _FakeInq([
            ("confirm", True),    # 守卫确认：仍要强清
            ("confirm", False),   # include_config
            ("confirm", False),   # include_models
            ("confirm", True),    # 最终确认
        ])
        with mock.patch("app.utils.task_manifest.cleanup_all_files") as m_clean:
            cli._wizard_data_cleanup_all(fake)
        m_clean.assert_called_once()

    def test_cleanup_one_refuses_running_without_confirm(self, capsys):
        tid = self._make_task("PENDING")
        fake = _FakeInq([
            ("select", tid),
            ("confirm", False),  # 运行中守卫：拒绝
        ])
        with mock.patch("app.db.video_task_dao.list_tasks",
                        return_value=[{"task_id": tid, "title": "x", "status": "PENDING"}]), \
             mock.patch("app.utils.task_manifest.cleanup_task_files") as m_clean:
            cli._wizard_data_cleanup_one(fake)
        m_clean.assert_not_called()
        out = _cli_out(capsys)
        assert "仍在运行" in out

    def test_cleanup_one_terminal_task_skips_guard(self, capsys):
        tid = self._make_task("SUCCESS")
        fake = _FakeInq([
            ("select", tid),
            ("confirm", False),  # include_note（终态 → 无守卫确认，直接到 include_note）
            ("confirm", True),   # 最终确认
        ])
        with mock.patch("app.db.video_task_dao.list_tasks",
                        return_value=[{"task_id": tid, "title": "x", "status": "SUCCESS"}]), \
             mock.patch("app.utils.task_manifest.cleanup_task_files") as m_clean:
            cli._wizard_data_cleanup_one(fake)
        m_clean.assert_called_once()

    def _make_incomplete_models(self, tmp_path):
        """在临时目录构造带 .incomplete 残留的 models/ 布局（huggingface cache 形态）。"""
        models_root = tmp_path / "models"
        blob = models_root / "whisper" / "whisper-tiny" / "blobs"
        blob.mkdir(parents=True)
        (blob / "deadbeef.incomplete").write_text("partial", encoding="utf-8")
        return models_root

    def test_cleanup_all_refuses_incomplete_download(self, capsys, tmp_path):
        """include_models 确认后扫到 .incomplete 残留 → 提示模型可能下载中，拒绝强清（#123 A1）。"""
        models_root = self._make_incomplete_models(tmp_path)
        fake = _FakeInq([
            ("confirm", False),  # include_config
            ("confirm", True),   # include_models
            ("confirm", False),  # .incomplete 守卫：拒绝
        ])
        with mock.patch("videonote_mcp.cli._list_running_tasks", return_value=[]), \
             mock.patch("app.utils.path_helper.get_model_dir",
                        return_value=str(models_root / "whisper")), \
             mock.patch("app.utils.task_manifest.cleanup_all_files") as m_clean:
            cli._wizard_data_cleanup_all(fake)
        m_clean.assert_not_called()
        out = _cli_out(capsys)
        assert "未完成的模型下载" in out and "已取消全局清理" in out

    def test_cleanup_all_proceeds_when_incomplete_confirmed(self, capsys, tmp_path):
        """.incomplete 残留但用户明确确认强清 → 放行。"""
        models_root = self._make_incomplete_models(tmp_path)
        fake = _FakeInq([
            ("confirm", False),  # include_config
            ("confirm", True),   # include_models
            ("confirm", True),   # .incomplete 守卫：仍要清
            ("confirm", True),   # 最终确认
        ])
        with mock.patch("videonote_mcp.cli._list_running_tasks", return_value=[]), \
             mock.patch("app.utils.path_helper.get_model_dir",
                        return_value=str(models_root / "whisper")), \
             mock.patch("app.utils.task_manifest.cleanup_all_files") as m_clean:
            cli._wizard_data_cleanup_all(fake)
        m_clean.assert_called_once_with(include_config=False, include_models=True)


class TestFallbackDefaultModelCli:
    """纯文本兜底向导的默认模型选择：回车=保持现状（此前被当「清除」，#120 S4）。"""
    def _seed(self):
        pid = ProviderService.add_provider(
            name="Fallback1", api_key="sk-fb", base_url="https://a.com/v1",
            logo="custom", type_="custom",
        )
        return pid

    def test_enter_keeps_existing_default(self, capsys, monkeypatch):
        pid = self._seed()
        cli._set_default_model(pid, "existing-model")
        capsys.readouterr()
        monkeypatch.setattr(cli, "probe_models", lambda *a, **k: {"ok": True, "models": ["m1", "m2"]})
        monkeypatch.setattr(cli, "_ask", lambda *a, **k: "")  # 回车=跳过
        cli._fallback_test_and_default(pid)
        assert get_app_config().get(f"default_model:{pid}") == "existing-model"
        assert "未设置" not in _cli_out(capsys)

    def test_explicit_clear_removes_default(self, capsys, monkeypatch):
        pid = self._seed()
        cli._set_default_model(pid, "existing-model")
        capsys.readouterr()
        monkeypatch.setattr(cli, "probe_models", lambda *a, **k: {"ok": True, "models": ["m1", "m2"]})
        monkeypatch.setattr(cli, "_ask", lambda *a, **k: "clear")
        cli._fallback_test_and_default(pid)
        assert get_app_config().get(f"default_model:{pid}") is None

    def test_number_picks_model(self, capsys, monkeypatch):
        pid = self._seed()
        capsys.readouterr()
        monkeypatch.setattr(cli, "probe_models", lambda *a, **k: {"ok": True, "models": ["m1", "m2"]})
        monkeypatch.setattr(cli, "_ask", lambda *a, **k: "2")
        cli._fallback_test_and_default(pid)
        assert get_app_config().get(f"default_model:{pid}") == "m2"


class TestLoginCli:
    """login 失败路径：#120 后向导内调用（exit_on_fail=False）只返回不杀进程。"""

    # _login_cli 函数内 `import requests`：patch 字符串路径替换 sys.modules 里
    # 同一模块对象的 get，函数内 import 绑定到同一对象，同样生效
    def test_failure_returns_without_exit_in_wizard_mode(self, capsys):
        with mock.patch("requests.get", side_effect=RuntimeError("网络失败")):
            cli._login_cli([], exit_on_fail=False)  # 不应 raise SystemExit
        assert "生成二维码失败" in _cli_out(capsys)

    def test_failure_still_exits_in_standalone_mode(self, capsys):
        with mock.patch("requests.get", side_effect=RuntimeError("网络失败")):
            with pytest.raises(SystemExit) as ei:
                cli._login_cli([], exit_on_fail=True)
        assert ei.value.code == 1


class TestMainUnknownCommand:
    def test_unknown_subcommand_subprocess(self):
        # main() 无参数会启动 MCP stdio server（会卡住），故用 subprocess 验证错误路径
        proc = subprocess.run(
            [sys.executable, "-m", "videonote_mcp.cli", "no-such-cmd"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 2
        assert "未知子命令" in proc.stderr

    def test_providers_list_seeds_builtin_subprocess(self):
        """全新 DB：CLI import 时 seed 内置供应商，list 显示 key=空（掩码）。"""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["DATABASE_URL"] = f"sqlite:///{tmp}/empty.db"
            env["VIDEONOTE_DATA_DIR"] = f"{tmp}/data"
            env["VIDEONOTE_CONFIG_DIR"] = f"{tmp}/config"
            proc = subprocess.run(
                [sys.executable, "-m", "videonote_mcp.cli", "providers", "list"],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
            assert proc.returncode == 0
            out = proc.stdout + proc.stderr
            assert "openai" in out and "key=空" in out  # 内置供应商已 seed
            assert "暂无供应商" not in out
