"""Terminal layout, key dispatch and edit safety with isolated settings."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from videonote_mcp import __version__, cli, installer, terminal_ui
from videonote_mcp.dashboard import Dashboard, Screen
from videonote_mcp.hardware import Hardware
from videonote_mcp.mcp_clients import Client
from videonote_mcp.setup_i18n import setup_language, tr


class RecordingOutput(DummyOutput):
    def __init__(self):
        self.text = []
        self.transitions = []

    def write(self, data):
        self.text.append(data)

    def enter_alternate_screen(self):
        self.transitions.append("enter")

    def quit_alternate_screen(self):
        self.transitions.append("leave")


@pytest.fixture
def terminal(monkeypatch, tmp_path):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("VIDEONOTE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(terminal_ui.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(terminal_ui, "color_enabled", lambda *args: True)
    monkeypatch.setattr(
        terminal_ui.shutil,
        "get_terminal_size",
        lambda *args: os.terminal_size((100, 28)),
    )
    output = RecordingOutput()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        yield pipe, output


def render(screen, width=100, height=28):
    fragments = screen.render(width, height)
    rows = "".join(f[1] for f in fragments).splitlines()
    assert len(rows) == height
    assert all(get_cwidth(row) <= width for row in rows)
    return rows


@pytest.mark.parametrize(
    "width,height,cols",
    [(54, 18, 2), (72, 20, 2), (80, 24, 2), (100, 28, 2), (128, 32, 3)],
)
def test_overview_layout_and_resize(terminal, width, height, cols):
    nav = tuple(terminal_ui.menu_item(f"设置{i}", str(i)) for i in range(8))
    # A future entry with no summary still needs its own card.
    ui = Dashboard(nav=nav, summary={str(i): "视频理解 · 中文长名称" for i in range(7)})
    screen = Screen(ui, "select", message="设置", choices=nav)
    lines = render(screen, width, height)
    assert "VideoNote" in lines[1] and "设置概览" in lines[1]
    assert max(row.count("设置") for row in lines[5:]) == cols + 1
    assert all("".join(lines).count(item["name"]) == 2 for item in nav)
    assert "Esc" in lines[-1]
    assert "放大窗口" in screen.render(42, 13)[0][1]
    assert render(screen, width, height) == lines


def test_setup_has_six_cards_and_three_clickable_actions(terminal, monkeypatch, tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    path = config / "downloader.json"
    path.write_text(
        '{"bilibili":"secret","youtube":{"browser":"chrome"},"empty":{"cookie":""}}'
    )
    monkeypatch.setattr(
        "videonote_mcp.mcp_clients.clients",
        lambda *_: [Client("cursor", tmp_path / "cursor.json", detected=True)],
    )
    app = Mock()
    monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)

    def inspect_home(screen):
        assert screen.home
        rows = render(screen, 72, 20)
        assert "检测到 1 个 Agent" in "".join(rows) and "已配置 2 个平台" in "".join(
            rows
        )
        assert "secret" not in "".join(rows)
        assert screen.primary == 6
        assert [item["value"] for item in screen.choices[6:]] == ["language", "about", "exit"]
        assert all(label in rows[-4] for label in ("语言 / Language", "关于与更新", "退出"))
        for index, choice in enumerate(screen.choices):
            screen.index = index
            targets = [
                f
                for f in screen.render(72, 20)
                if f[0] in ("class:active", "class:card", "class:secondary")
            ]
            assert [f[1].strip() for f in targets] == [
                item["name"] for item in screen.choices
            ]
            assert [f[1].strip() for f in targets if f[0] == "class:active"] == [
                choice["name"]
            ]
            screen.index = (index + 1) % len(targets)
            targets[index][2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
            app.exit.assert_called_with(result=choice["value"])
        return "exit"

    monkeypatch.setattr(Screen, "run", inspect_home)
    with terminal_ui.interactive_ui() as view:
        cli._wizard(view)
    path.write_text("{")
    assert cli._login_summary() == "配置待检查" and path.read_text() == "{"
    path.unlink()
    assert cli._login_summary() == "尚未配置" and not path.exists()


def test_english_home_and_speech_actions_fit_narrow_terminals(terminal, monkeypatch):
    monkeypatch.setattr("videonote_mcp.mcp_clients.clients", lambda *_: [])
    answers = iter(["transcriber", "back", "exit"])

    def inspect(screen):
        for width in (54, 66, 72, 100):
            rows = render(screen, width, 18)
            assert "Esc" in rows[-1] and "…" not in rows[-1]
            if screen.home:
                assert "Overview" in rows[1] and "Exit" in rows[-4]
                assert "语言 / Language" in rows[-4] and "About" in rows[-4] and "…" not in rows[-4]
                assert "Notes/Export" in "".join(rows[5:-4])
            else:
                assert "Prep audio" in rows[-4] and "Speakers" in rows[-4]
                assert "Models" in rows[-4] and "Back" in rows[-4]
                assert "…" not in rows[-4]
        answer = next(answers)
        assert answer in [item["value"] for item in screen.choices]
        return answer

    monkeypatch.setattr(Screen, "run", inspect)
    cli._setup_cli(["--lang", "en"])
    assert not list(answers)


def test_english_worker_and_confirm_keep_the_safe_default(terminal):
    pipe, _ = terminal
    with setup_language("en"), terminal_ui.interactive_ui() as view:
        assert terminal_ui.run_with_status("Checking…", lambda: tr("返回")) == "Back"
        pipe.send_text(ENTER)
        assert view.confirm(message="Remove?", default=False).execute() is False


def test_arrow_keys_checkboxes_and_secret_form(terminal):
    pipe, output = terminal
    choices = [terminal_ui.menu_item(str(i), i) for i in range(6)]
    with terminal_ui.interactive_ui() as view:
        view.header("设置", "视频理解")
        pipe.send_text("\x1b[B\x1b[C\r")
        assert view.select(message="设置", choices=choices).execute() == 3
        pipe.send_text(" \t \r")
        assert view.checkbox(message="选择", choices=choices).execute() == [0, 1]
        pipe.send_text("api.example\tprivate-value\tmodel\x1b[Z!\r")
        assert view.form(
            "连接设置",
            [("API 地址", "", False), ("API Key", "", True), ("模型 ID", "", False)],
        ) == ["api.example", "private-value!", "model"]
        pipe.send_text("discard\x03")
        with pytest.raises(KeyboardInterrupt):
            view.text("编辑").execute()
    assert "private-value" not in "".join(output.text)
    assert "*****" in "".join(output.text)
    assert output.transitions == ["enter", "leave"]
    assert terminal_ui.active_dashboard() is None


def test_beginner_hints_follow_focus_without_hiding_status(terminal, monkeypatch):
    with terminal_ui.interactive_ui() as view:
        answers = iter(["mode", "quality", "back"])

        def choose(screen):
            rows = render(screen, 72, 20)
            if screen.message == "选择策略":
                assert "日常使用" in rows[-2]
                screen._move(2)
                rows = render(screen, 72, 20)
                assert "可能下载完整视频" in rows[-2] and "日常使用" not in "".join(
                    rows
                )
                assert "Esc" in rows[-1] and "…" not in rows[-2]
            elif screen.index == 1:
                assert "已保存" in "".join(rows) and "何时只读文字" in rows[-2]
            else:
                assert "WeMM" in rows[-2]
            return next(answers)

        monkeypatch.setattr(Screen, "run", choose)
        cli._video_menu(view)
    assert cli.get_app_config()["media_mode"] == "quality"
    assert terminal_ui.menu_item("视频引擎", "engine", hint="说明") == {
        "name": "视频引擎",
        "value": "engine",
    }


def test_confirm_defaults_and_paging(terminal):
    pipe, _ = terminal
    with terminal_ui.interactive_ui() as view:
        view.header("设置", "清理任务")
        for i in range(50):
            view.add(f"确认前检查第{i}项")
        screen = Screen(view, "confirm", message="确认删除？", default=False)
        assert "PgDn" in "".join(render(screen, 72, 20))
        screen.scroll = 500
        rows = render(screen, 72, 20)
        assert "确认前检查第49项" in "".join(rows)
        assert "是" in "".join(rows) and "否" in "".join(rows)
        pipe.send_text("\r")
        assert screen.run() is False


def test_click_to_other_section_discards_unfinished_form(terminal, monkeypatch):
    with terminal_ui.interactive_ui() as view:
        visited = []

        def select(screen):
            if screen.home:
                return "video" if not visited else "exit"
            if screen.kind == "form":
                item = next(f for f in screen.render(100, 28) if "笔记与导出" in f[1])
                app = Mock()
                monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)
                item[2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
                raise app.exit.call_args.kwargs["exception"]
            visited.append(screen.ui.section)
            return "interval" if screen.ui.section == "视频理解" else "back"

        monkeypatch.setattr(Screen, "run", select)
        cli._wizard(view)
        assert visited == ["视频理解", "笔记与导出"]
        assert not cli.get_app_config()


@pytest.mark.parametrize("consent", [False, True])
def test_api_form_does_not_forward_old_key(terminal, monkeypatch, consent):
    from app.video_providers.gateway import Gateway

    config = {
        "video_remote_base_url": "https://old.example/v1",
        "video_remote_api_key": "old-secret",
        "video_interval": 13,
        "media_mode": "quality",
    }
    monkeypatch.setattr(cli, "get_app_config", lambda: config)
    save = Mock()
    monkeypatch.setattr(cli, "update_app_config", save)
    monkeypatch.setattr(Gateway, "models", lambda self: ["demo"])
    with terminal_ui.interactive_ui() as view:
        answers = iter(["remote", "auto", "demo", consent, False])

        def submit(screen):
            if screen.fields:
                assert [f[0] for f in screen.fields] == [
                    "API 地址",
                    "API Key",
                    "模型 ID",
                ]
                assert screen.fields[1] == ("API Key", "", True)
                form = "".join(render(screen, 72, 20))
                assert (
                    "服务商后台" in form
                    and "留空提交" in form
                    and "换地址需重填" in form
                )
                assert "PgDn" not in form and "old-secret" not in form
                return ["https://new.example/v1", "", ""]
            assert "old-secret" not in "".join(render(screen))
            return next(answers)

        monkeypatch.setattr(Screen, "run", submit)
        assert cli._edit_video_config(view) is consent
        if consent:
            values = save.call_args.args[0]
            assert values["video_remote_api_key"] == ""
            assert values["video_remote_model"] == "demo"
            assert "media_mode" not in values and "video_interval" not in values
        else:
            save.assert_not_called()


def test_plain_and_small_terminals(terminal, monkeypatch):
    captured = Mock()
    monkeypatch.setattr(cli, "_wizard", captured)
    cli._setup_cli(["--plain"])
    assert isinstance(captured.call_args.args[0], terminal_ui.PlainPrompts)
    monkeypatch.setattr(terminal_ui.shutil, "get_terminal_size", lambda: (66, 18))
    with terminal_ui.interactive_ui() as view:
        assert isinstance(view, Dashboard)
    monkeypatch.setattr(terminal_ui.shutil, "get_terminal_size", lambda: (53, 17))
    with terminal_ui.interactive_ui() as view:
        assert view is None


def test_install_plan_can_cancel_without_runtime_or_registration(
    terminal, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        installer, "clients", lambda *_: [Client("cursor", tmp_path / "cursor.json")]
    )
    monkeypatch.setattr(
        installer,
        "inspect_hardware",
        lambda: Hardware("linux", "x86_64", False, False, False, "CPU"),
    )
    monkeypatch.setattr(installer, "find_runner", lambda name: name)
    runtime = Mock()
    monkeypatch.setattr(installer, "runtime_action", runtime)

    def cancel(screen):
        rows = render(screen, 80, 24)
        assert "安装计划" in rows[1] and screen.primary == 0
        assert rows[-4].split() == ["开始安装", "取消"]
        return "cancel"

    monkeypatch.setattr(Screen, "run", cancel)
    assert installer.main(["--client", "cursor", "--asr", "skip"]) == 0
    runtime.assert_not_called()
    assert not (tmp_path / "cursor.json").exists()


UP, DOWN, RIGHT, LEFT, ENTER, ESC = "\x1b[A", "\x1b[B", "\x1b[C", "\x1b[D", "\r", "\x1b"


@pytest.mark.parametrize("home", [True, False])
@pytest.mark.parametrize(
    "width, keys, expected",
    [
        (80, LEFT + RIGHT + RIGHT + DOWN, 3),
        (80, DOWN + LEFT + UP, 0),
        (128, RIGHT + RIGHT + DOWN + DOWN, 7),
        (128, DOWN + DOWN + DOWN, 6),
        (128, RIGHT + RIGHT + RIGHT + UP, 2),
    ],
)
def test_grid_arrows_move_without_accepting_or_leaving(
    terminal, monkeypatch, home, width, keys, expected
):
    from prompt_toolkit.data_structures import Size

    pipe, output = terminal
    monkeypatch.setattr(output, "get_size", lambda: Size(rows=24, columns=width))
    choices = [{"name": f"选项{i}", "value": i} for i in range(8)]
    with terminal_ui.interactive_ui() as view:
        view.nav = choices
        view.header("设置", "" if home else "测试菜单")
        pipe.send_text(keys + ENTER)
        assert view.select(message="选择", choices=choices).execute() == expected
        footer = "".join(output.text)
        assert "Enter" in footer and "→ 进入" not in footer
        assert output.transitions == ["enter"]
    assert output.transitions == ["enter", "leave"]


def test_escape_form_arrows_and_confirmation_require_enter(terminal):
    pipe, output = terminal
    with terminal_ui.interactive_ui() as view:
        view.header("设置", "测试")
        pipe.send_text(LEFT + RIGHT + ENTER)
        assert view.confirm(message="确定？", default=False).execute() is False
        pipe.send_text("y" + RIGHT + ENTER)
        assert view.confirm(message="确定？", default=False).execute() is False
        pipe.send_text(LEFT + ENTER)
        assert view.confirm(message="确定？", default=False).execute() is True
        pipe.send_text(
            "ac" + LEFT + "b" + DOWN + "df" + LEFT + "e" + UP + RIGHT + "!" + ENTER
        )
        assert view.form("表单", [("名称", "", False), ("密钥", "", True)]) == [
            "abc!",
            "def",
        ]
        pipe.send_text(ESC)
        with pytest.raises(KeyboardInterrupt):
            view.select(
                message="操作", choices=[{"name": "继续", "value": "go"}]
            ).execute()
    assert "def" not in "".join(output.text)
    assert output.transitions == ["enter", "leave"]


def drive_screens(monkeypatch, pipe, keys):
    """Run real prompt applications. Inject each page's keys only after work has finished."""
    old_run = Screen.run
    steps = iter(keys)
    visited = []

    def drive(screen):
        visited.append((screen.message, screen.index, "".join(render(screen))))
        pipe.send_text(next(steps))
        return old_run(screen)

    monkeypatch.setattr(Screen, "run", drive)
    return visited


def test_switch_dashboard_language_in_place_and_cancel(terminal, monkeypatch, capsys):
    pipe, output = terminal
    monkeypatch.setattr("videonote_mcp.mcp_clients.clients", lambda *_: [])
    visited = drive_screens(
        monkeypatch, pipe, ["\x1b[F" + ENTER, RIGHT + ENTER, ENTER, ESC, "\x03"]
    )
    cli._setup_cli(["--lang", "zh"])
    assert "设置概览" in visited[0][2] and "语言 / Language" in visited[0][2]
    assert "简体中文" in visited[1][2] and "English" in visited[1][2]
    assert visited[1][1] == 0 and visited[3][1] == 1
    for _, _, page in (visited[2], visited[4]):
        assert "Overview" in page and "Notes/Export" in page and "Not configured" in page
        assert "语言 / Language" in page and "语音转写" not in page
    assert "Exited setup" in capsys.readouterr().out
    assert output.transitions == ["enter", "leave"]
    assert tr("返回") == "返回"


def test_arrow_menu_language_picker_uses_the_current_choice(terminal):
    pipe, _ = terminal
    inq = terminal_ui.prompts()
    with setup_language("zh"):
        pipe.send_text(DOWN + ENTER)
        cli._wizard_language(inq)
        assert tr("返回") == "Back"
        pipe.send_text(UP + ENTER)
        cli._wizard_language(inq)
        assert tr("返回") == "返回"


def test_english_cleanup_cancel_survives_redraw(terminal, monkeypatch):
    pipe, _ = terminal
    cleanup = Mock()
    monkeypatch.setattr(cli, "_list_running_tasks", lambda: [])
    monkeypatch.setattr("app.utils.task_manifest.cleanup_all_files", cleanup)
    visited = drive_screens(monkeypatch, pipe, ["\x1b[F" + ENTER, ENTER, ENTER, ENTER, "\x03"])
    with setup_language("en"), terminal_ui.interactive_ui() as view:
        cli._wizard_data(view)
    assert "Cleanup of all tasks canceled" in visited[-1][2]
    cleanup.assert_not_called()


def dismiss_checks(monkeypatch, pipe, keys):
    """Observe a complete result render before sending the requested dismissal key."""
    from prompt_toolkit.application import get_app

    original = Screen.render
    responses = iter(keys)
    completed = {}

    def inspect(screen, width, height):
        fragments = original(screen, width, height)
        if (
            screen.kind == "progress"
            and screen.ui.activity.result
            and screen not in completed
        ):
            completed[screen] = "".join(f[1] for f in fragments)
            get_app().loop.call_later(0.18, pipe.send_text, next(responses))
        return fragments

    monkeypatch.setattr(Screen, "render", inspect)
    return completed


def test_updates_wait_retry_and_return_stay_in_one_screen(
    terminal, monkeypatch, capsys
):
    from videonote_mcp import setup_about

    pipe, output = terminal
    visited = drive_screens(monkeypatch, pipe, [ENTER, ENTER, ENTER, ENTER, "\x03"])
    completed = dismiss_checks(monkeypatch, pipe, [ENTER, ESC, ENTER, ESC])
    outcomes = iter(
        [
            setup_about.UpdateCheckError("检查失败：请重试"),
            setup_about.UpdateResult("1.2.3", 1),
            setup_about.UpdateResult(__version__, 0),
            setup_about.UpdateResult("0.2.7", -1),
        ]
    )

    def check():
        assert output.transitions == ["enter"]
        assert "正在检查 PyPI" in "".join(output.text)
        result = next(outcomes)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(setup_about, "check_update", check)
    with terminal_ui.interactive_ui() as view:
        cli._wizard_about(view)
        assert view.activity is None and output.transitions == ["enter"]
    assert output.transitions == ["enter", "leave"]
    assert [pos for _, pos, _ in visited] == [0] * 5
    pages = list(completed.values())
    assert "检查失败" in pages[0] and "请重试" in pages[0]
    assert "发现新版本 v1.2.3" in pages[1]
    assert "已是最新版本" in pages[2] and "高于 PyPI" in pages[3]
    for page in pages:
        assert "关于与更新 · 检查更新" in page and "Enter 或 Esc 返回" in page
        assert "项目主页" not in page and "正在检查" not in page
    for _, _, parent in visited[1:]:
        assert not any(
            text in parent
            for text in (
                "检查失败",
                "发现新版本",
                "已是最新版本",
                "高于 PyPI",
                "尚未检查",
            )
        )
    assert "正在检查" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "outcome,expected",
    [
        ("ok", "测试通过"),
        ("fail", "测试失败"),
        ("cancel", "已取消"),
        ("text", "文字测试通过"),
        ("frames", "图文测试通过"),
    ],
)
def test_video_test_progress_and_result_keep_focus(
    terminal, monkeypatch, outcome, expected
):
    from app.services import video_analysis

    pipe, output = terminal
    monkeypatch.delenv("VIDEONOTE_VIDEO_DEPLOYMENT", raising=False)
    monkeypatch.setattr(
        cli,
        "get_app_config",
        lambda: {
            "video_deployment": "local",
            "video_local_base_url": "http://localhost:8100/v1",
            "video_local_model": "demo",
            "video_local_api_key": "hidden-token",
            "video_local_protocol": "video_url",
        },
    )
    visited = drive_screens(monkeypatch, pipe, [DOWN * 2 + ENTER, "\x03"])
    completed = dismiss_checks(monkeypatch, pipe, [ESC if outcome == "fail" else ENTER])

    def test(settings, *, cancel_event):
        assert settings.model == "demo"
        assert "正在测试辅助模型" in "".join(output.text) and output.transitions == [
            "enter"
        ]
        if outcome == "fail":
            raise RuntimeError("模拟失败 https://host.example/v1?api_key=hidden-token")
        if outcome == "cancel":
            pipe.send_text(ESC)
            assert cancel_event.wait(3)
        return outcome if outcome in ("text", "frames") else "video_url"

    monkeypatch.setattr(video_analysis, "test_connection", test)
    with terminal_ui.interactive_ui() as view:
        cli._video_menu(view)
        assert view.activity is None
    assert [pos for _, pos, _ in visited] == [0, 4]
    (page,) = completed.values()
    assert expected in page and "视频理解 · 测试辅助模型" in page
    assert (
        "Enter 或 Esc 返回" in page
        and "正在测试" not in page
        and "素材策略" not in page
    )
    assert expected not in visited[-1][2] and "已保存" not in visited[-1][2]
    if outcome == "fail":
        assert "模拟失败" in page
    assert "hidden-token" not in "".join(output.text)
    assert output.transitions == ["enter", "leave"]


@pytest.mark.parametrize("language,cancel", [("zh", False), ("zh", True), ("en", True)])
def test_qr_login_finishes_or_cancels_before_saving(terminal, monkeypatch, language, cancel):
    from app.downloaders.xiaohongshu_auth import QR_SUCCESS

    pipe, output = terminal
    session = Mock(pumps_events=True)
    session.create_qr.return_value = {
        "qr_id": "id",
        "code": "test",
        "url": "xhsdiscover://login?qid=hidden-qr",
    }
    session.persist.return_value = ""
    monkeypatch.setattr(cli, "_open_xiaohongshu_qr_session", lambda: session)
    monkeypatch.setattr(
        "builtins.input", lambda *_: pytest.fail("unexpected console input")
    )
    visited = drive_screens(monkeypatch, pipe, [ENTER, "\x03"])

    def poll(*args):
        view = terminal_ui.active_dashboard()
        assert view.activity.qr
        assert output.transitions == ["enter"]
        if cancel:
            pipe.send_text(ESC)
            assert view.activity.cancel_event.wait(3)
        return {"code_status": QR_SUCCESS}

    session.poll_qr.side_effect = poll
    with setup_language(language), terminal_ui.interactive_ui() as view:
        cli._wizard_cookie_platform(view, "xiaohongshu")
        assert view.activity is None
    session.close.assert_called_once()
    if cancel:
        session.persist.assert_not_called()
        assert ("已取消扫码登录" if language == "zh" else "QR sign-in canceled") in visited[1][2]
    else:
        session.persist.assert_called_once()
        assert "已保存小红书登录态" in visited[1][2]
    assert "hidden-qr" not in "".join(output.text)
    assert output.transitions == ["enter", "leave"]


@pytest.mark.parametrize("failed", [False, True])
def test_in_setup_install_keeps_dashboard_and_has_only_one_confirmation(
    terminal, tmp_path, monkeypatch, failed
):
    from videonote_mcp import __version__, client_management
    from videonote_mcp.mcp_clients import ConfigError

    pipe, output = terminal
    client = Client("cursor", tmp_path / "cursor.json", detected=True)
    monkeypatch.setattr(client_management, "clients", lambda *_: [client])
    monkeypatch.setattr(installer, "clients", lambda *_: [client])
    monkeypatch.setattr(
        installer,
        "inspect_hardware",
        lambda: Hardware("linux", "x86_64", False, False, False, "CPU"),
    )
    monkeypatch.setattr(installer, "find_runner", lambda name: name)
    monkeypatch.setattr(installer, "source_root", lambda: None)
    visited = drive_screens(
        monkeypatch, pipe, [ENTER, ENTER, LEFT + ENTER, ESC, ESC, ESC]
    )
    phases = []

    def run(runtime, phase, *args):
        assert terminal_ui.active_dashboard() and output.transitions == ["enter"]
        phases.append(phase)
        if failed:
            raise ConfigError("模拟环境准备失败")
        if phase == "probe":
            return {"version": __version__}
        return {"model_ready": True, "asr_verified": True}

    async def verify(runtime):
        phases.append("verify")
        assert "验证 MCP 启动与握手" in "".join(output.text)

    monkeypatch.setattr(installer, "runtime_action", run)
    monkeypatch.setattr(installer, "verify_mcp", verify)
    with terminal_ui.interactive_ui() as view:
        client_management.wizard(tmp_path / "config", view)
        assert terminal_ui.active_dashboard() is view
        assert output.transitions == ["enter"]
    assert phases == (["probe"] if failed else ["probe", "prepare", "verify"])
    assert len(visited) == 6 and visited[-1][:2] == ("Agent 管理", 0)
    assert "Cursor" in visited[0][2] and "未接入" in visited[0][2]
    assert "接入 VideoNote" in visited[1][2]
    assert ("未接入" if failed else "已启用") in visited[-1][2]
    assert "VIDEONOTE_DATA_DIR" not in "".join(output.text)
    assert ("模拟环境准备失败" if failed else "安装完成") in visited[3][2]
    assert client.path.exists() is not failed
    assert output.transitions == ["enter", "leave"]


def test_download_displays_numeric_progress_without_url_or_console(terminal, capsys):
    from threading import Event

    pipe, output = terminal
    with terminal_ui.interactive_ui() as view:
        view.header("设置", "模型下载")

        def download():
            with cli._tqdm_bar()(
                total=4_000_000,
                unit="B",
                desc="https://host/?token=secret",
                mininterval=0,
            ) as bar:
                bar.update(1_000_000)
                assert "25%" in view.activity.detail
                assert "1.0 MB" in view.activity.detail
                assert "secret" not in view.activity.detail
                pipe.send_text(ENTER + RIGHT)
                Event().wait(0.25)
                assert output.transitions == ["enter"]
            return 42

        assert terminal_ui.run_with_status("正在下载模型…", download) == 42
        terminal_ui.ui_print("✓ 模型下载完成", file=terminal_ui.sys.stdout, flush=True)
        pipe.send_text(ENTER)
        assert view.confirm(message="返回？", default=False).execute() is False
    text = "".join(output.text)
    assert "25%" in text and "模型下载完成" in text and "secret" not in text
    assert output.transitions == ["enter", "leave"]
    captured = capsys.readouterr()
    assert "secret" not in captured.err and "模型下载完成" not in captured.out


def test_narrow_interactive_confirm_uses_arrows_and_enter(terminal):
    pipe, _ = terminal
    pipe.send_text(LEFT + UP + ENTER)
    assert terminal_ui.confirm("是否继续？", default=False) is True
    pipe.send_text(RIGHT + DOWN + ENTER)
    assert terminal_ui.confirm("是否继续？", default=True) is False


def test_qr_round_trip_and_resize_never_clip_a_module(terminal):
    from threading import Event

    import qrcode

    from videonote_mcp.dashboard import Activity

    with terminal_ui.interactive_ui() as view:
        view.header("设置", "平台登录")
        view.activity = Activity("扫码登录", Event(), detail="请用手机扫码")
        code = qrcode.QRCode(
            border=2, error_correction=qrcode.constants.ERROR_CORRECT_L
        )
        code.add_data("x" * 120)
        code.make(fit=True)
        matrix = code.get_matrix()
        view.activity.show_qr(matrix)
        screen = Screen(view, "progress", message="扫码登录")
        assert "窗口太小" in "".join(render(screen, 80, 18))
        for width, height in [(80, 24), (66, 24), (100, 35)]:
            lines = render(screen, width, height)
            assert "Esc 取消" in lines[-1] and "请用手机扫码" in "".join(lines)
            rows = [s[1] for s in screen.render(width, height) if s[0] == "class:qr"]
            decoded = []
            for row in rows:
                decoded.append([c in "▀█" for c in row])
                decoded.append([c in "▄█" for c in row])
            assert decoded[: len(matrix)] == matrix
        view.activity.cancel_event.set()
        assert all(s[0] != "class:qr" for s in screen.render(100, 35))
        view.activity = None


def test_dashboard_hides_console_logs_only_until_exit(terminal, monkeypatch):
    from app.utils.logger import console_handler, get_logger

    stream = Mock()
    monkeypatch.setattr(console_handler, "stream", stream)
    logger = get_logger("videonote.tests.ui")
    with terminal_ui.interactive_ui() as view:
        logger.info("inside")
        view.run_with_status("测试日志", lambda: logger.warning("worker"))
        stream.write.assert_not_called()
    logger.warning("outside")
    assert "outside" in stream.write.call_args.args[0]


def test_escape_in_nested_form_and_submenus_keeps_parent(terminal, monkeypatch):
    pipe, output = terminal
    visited = drive_screens(
        monkeypatch, pipe, [ENTER, ESC, ESC, RIGHT + ENTER, ESC, ESC, ENTER, ESC, ESC]
    )
    with terminal_ui.interactive_ui() as view:
        cli._video_menu(view)
        cli._wizard_cookie_platform(view, "bilibili")
        cli._wizard_cookie_platform(view, "youtube")
    assert [item[:2] for item in visited] == [
        ("选择设置", 0),
        ("选择辅助模型", 0),
        ("选择设置", 0),
        ("管理 B 站", 0),
        ("密钥输入", 0),
        ("管理 B 站", 1),
        ("管理 YouTube", 0),
        ("选择浏览器", 0),
        ("管理 YouTube", 0),
    ]
    assert output.transitions == ["enter", "leave"]


@pytest.mark.parametrize("failure", [True, False])
def test_youtube_browser_check_waits_for_acknowledgement(
    terminal, monkeypatch, failure
):
    pipe, output = terminal
    visited = drive_screens(monkeypatch, pipe, [ENTER, ENTER, ESC])
    completed = dismiss_checks(monkeypatch, pipe, [ESC if failure else ENTER])
    monkeypatch.setattr(
        cli,
        "_verify_youtube_login",
        lambda **kw: "访问失败 https://example.com/?token=hidden" if failure else "",
    )
    with terminal_ui.interactive_ui() as view:
        cli._wizard_cookie_platform(view, "youtube")
    (page,) = completed.values()
    expected = "验证失败" if failure else "访问测试通过"
    assert expected in page and "平台登录 · YouTube · 访问测试" in page
    assert "Enter 或 Esc 返回" in page
    assert "hidden" not in "".join(output.text) and expected not in visited[-1][2]
    assert ("未配置" if failure else "已配置") in visited[-1][2]
    assert output.transitions == ["enter", "leave"]


def test_qr_failed_session_is_closed_and_never_reported_as_saved(terminal, monkeypatch):
    from app.downloaders.xiaohongshu_auth import QR_SUCCESS

    session = Mock(pumps_events=True)
    session.create_qr.return_value = {"url": "xhsdiscover://login?qid=example"}
    session.poll_qr.return_value = {"code_status": QR_SUCCESS}
    session.persist.return_value = "登录成功但未取到 web_session"
    monkeypatch.setattr(cli, "_open_xiaohongshu_qr_session", lambda: session)
    with terminal_ui.interactive_ui() as view:
        cli._scan_login("xiaohongshu")
        assert "未取到" in view.feedback and "✓" not in view.feedback
        session.close.assert_called_once()
        session.create_qr.return_value = {"url": "https://invalid.example/"}
        cli._scan_login("xiaohongshu")
        assert "官方域名" in view.feedback and session.close.call_count == 2


@pytest.mark.parametrize(
    "width,height", [(54, 18), (66, 18), (80, 24), (100, 28), (128, 32)]
)
def test_agent_cards_paging_toolbar_navigation_and_clicks(
    terminal, width, height, tmp_path, monkeypatch
):
    from videonote_mcp import client_management, mcp_clients

    names = list(mcp_clients.CLIENT_NAMES)
    agents = [
        Client(k, tmp_path / k, detected=True, detected_by="cli", cli=k)
        for k in names[:8]
    ]
    config_only = Client("kiro", tmp_path / "kiro", detected=True, detected_by="config")
    manual = Client("copilot-cli", tmp_path / "copilot")
    agents[1].path.write_text('[mcp_servers.videonote]\ncommand="videonote"\n')
    config_only.path.write_text("{}")
    monkeypatch.setattr(
        client_management, "clients", lambda *_: [config_only, *agents, manual]
    )
    app = Mock()
    monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)

    def inspect(screen):
        rows = render(screen, width, height)
        assert screen.primary == 9
        assert [choice["value"] for choice in screen.choices[:9]] == [
            a.key for a in agents
        ] + ["kiro"]
        assert (
            "检测到 8 个 Agent" in rows[3]
            and "仅配置 1" in rows[3]
            and "已启用 1" in rows[3]
        )
        assert "已启用" in rows[6] or "已启用" in rows[7]
        assert "接入 VideoNote" not in "".join(rows[4:-4])
        for i, choice in enumerate(screen.choices):
            screen.index = i
            rows = render(screen, width, height)
            assert all(
                name in rows[-4]
                for name in ("手动添加", "批量管理", "重新检测", "返回")
            )
            active = [f for f in screen.render(width, height) if f[0] == "class:active"]
            assert len(active) == 1
            assert active[0][1].strip() == choice["name"].split("  ")[0]
            active[0][2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
            app.exit.assert_called_with(result=choice["value"])
        screen.index = screen.primary - 1
        assert "仅配置" in "".join(render(screen, width, height)[4:-4])
        screen._navigate("right")
        assert screen.index == screen.primary - 1
        screen._navigate("down")
        assert screen.index >= screen.primary
        screen._navigate("right")
        screen._navigate("up")
        assert screen.index == screen.primary - 1
        return "back"

    monkeypatch.setattr(Screen, "run", inspect)
    with terminal_ui.interactive_ui() as view:
        client_management.wizard(tmp_path / "config", view)


def test_agent_can_toggle_restore_and_remove_only_selected_registration(
    terminal, tmp_path, monkeypatch
):
    from videonote_mcp import client_management

    pipe, output = terminal
    cursor = Client(
        "cursor", tmp_path / "cursor.json", detected=True, detected_by="app"
    )
    codex = Client("codex", tmp_path / "codex.toml", detected=True, detected_by="cli")
    cursor.path.write_text('{"mcpServers":{"other":{"command":"other"}}}')
    codex.path.write_text(
        '[mcp_servers.videonote]\ncommand="videonote"\n[mcp_servers.videonote.env]\nTOKEN="hidden-agent-token"\n'
    )
    other = cursor.path.read_bytes()
    monkeypatch.setattr(client_management, "clients", lambda *_: [cursor, codex])
    confirm_yes = LEFT + ENTER
    visited = drive_screens(
        monkeypatch,
        pipe,
        [
            RIGHT + ENTER,
            RIGHT + ENTER,
            ENTER,  # default "no"
            ENTER,
            confirm_yes,
            ENTER,
            ENTER,
            confirm_yes,
            ESC,
            DOWN + ENTER,
            confirm_yes,
            ESC,
            ESC,
            ESC,
        ],
    )
    with terminal_ui.interactive_ui() as view:
        client_management.wizard(tmp_path / "config", view)
    assert "在 Codex 中停用 VideoNote" in visited[2][2]
    assert "已启用" in visited[3][2]
    assert "已停用" in visited[6][2]
    assert "在 Codex 中启用 VideoNote" in visited[7][2]
    assert "从 Codex 移除 VideoNote" in visited[10][2]
    assert visited[-1][:2] == ("Agent 管理", 1) and "未接入" in visited[-1][2]
    assert "hidden-agent-token" not in "".join(output.text)
    assert output.transitions == ["enter", "leave"]
    assert (
        cursor.path.read_bytes() == other and "videonote" not in codex.path.read_text()
    )
    assert len(list(tmp_path.glob("codex.toml*.bak"))) == 3


def test_agent_manual_add_cancel_and_rescan(terminal, tmp_path, monkeypatch):
    from videonote_mcp import client_management

    pipe, _ = terminal
    missing = Client("cursor", tmp_path / "cursor.json")
    installed = Client("cursor", missing.path, detected=True, detected_by="app")
    scan = Mock(side_effect=[[missing], [missing], [installed]])
    monkeypatch.setattr(client_management, "clients", scan)
    visited = drive_screens(
        monkeypatch, pipe, [ENTER, ENTER, ENTER, ESC, ESC, RIGHT + ENTER, ESC]
    )
    with terminal_ui.interactive_ui() as view:
        client_management.wizard(tmp_path / "config", view)
    assert "暂未检测到" in visited[0][2] and "手动添加" in visited[0][2]
    assert "未检测到程序" in visited[2][2]
    assert "为 Cursor 接入" in visited[3][2]
    assert visited[-2][:2] == ("Agent 管理", 0)
    assert "检测到 1 个 Agent" in visited[-1][2] and "Cursor" in visited[-1][2]
    assert not missing.path.exists() and scan.call_count == 3


@pytest.mark.parametrize(
    "config, expected",
    [
        ({"video_deployment": "local", "video_local_model": ""}, "配置待检查"),
        (
            {
                "video_deployment": "remote",
                "video_remote_model": "demo",
                "video_remote_base_url": "https://test.example/v1",
            },
            "发送合成素材测试",
        ),
    ],
)
def test_model_check_validation_and_consent_stay_in_wizard(
    terminal, monkeypatch, config, expected
):
    from app.services import video_analysis

    pipe, output = terminal
    monkeypatch.delenv("VIDEONOTE_VIDEO_DEPLOYMENT", raising=False)
    monkeypatch.setattr(cli, "get_app_config", lambda: config)
    run = Mock(side_effect=AssertionError("unexpected external request"))
    monkeypatch.setattr(video_analysis, "test_connection", run)
    remote = config["video_deployment"] == "remote"
    visited = drive_screens(
        monkeypatch, pipe, [DOWN * 2 + ENTER, *([ENTER] if remote else []), ESC]
    )
    finished = dismiss_checks(monkeypatch, pipe, [ENTER])
    with terminal_ui.interactive_ui() as view:
        cli._video_menu(view)
    assert visited[-1][:2] == ("选择设置", 4)
    if remote:
        assert not finished and expected in visited[1][2]
    else:
        (page,) = finished.values()
        assert expected in page and "视频理解 · 测试辅助模型" in page
        assert "操作失败" not in visited[-1][2]
    assert "已保存" not in visited[-1][2]
    run.assert_not_called()
    assert output.transitions == ["enter", "leave"]


def test_check_result_is_static_scrollable_and_clickable(terminal, monkeypatch):
    from videonote_mcp.dashboard import Activity

    app = Mock()
    monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)
    with terminal_ui.interactive_ui() as view:
        view.header("设置", "测试")
        activity = Activity("处理中", started=1, check_title="检查", finished=66)
        activity.result = terminal_ui.CheckResult(
            "✗ 检查失败", "说明" * 400 + "最后一行"
        )
        view.activity = activity
        screen = Screen(view, "progress", message=activity.label)
        for width, height in [(54, 18), (66, 18), (80, 24), (100, 28), (128, 32)]:
            screen.scroll = 0
            lines = render(screen, width, height)
            assert "用时 01:05" in "".join(lines) and "↑↓ 滚动" in lines[-2]
            assert "最后一行" not in "".join(lines)
            screen.scroll = 4000
            lines = render(screen, width, height)
            assert "最后一行" in "".join(lines) and "Enter 或 Esc 返回" in lines[-1]
            button = next(
                f for f in screen.render(width, height) if f[1].strip() == "返回"
            )
            button[2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
            app.exit.assert_called_with(result=activity.result)
        view.activity = None


def test_toolbar_rescan_remembers_agent_and_page_keys_stay_on_cards(
    terminal, monkeypatch
):
    from prompt_toolkit.data_structures import Size

    pipe, output = terminal
    monkeypatch.setattr(output, "get_size", lambda: Size(rows=18, columns=66))
    with terminal_ui.interactive_ui() as view:
        view.header("配置向导", "Agent 管理")
        view.add("检测到 9 个 Agent")
        cards = [
            terminal_ui.menu_item(f"Agent {i}", str(i), "未接入") for i in range(9)
        ]
        tools = [
            dict(terminal_ui.menu_item("重新检测", "refresh"), secondary=True),
            dict(terminal_ui.menu_item("返回", "back"), secondary=True),
        ]
        # PgDn from the right-hand column must never skip over the final partial row.
        pipe.send_text("\x1b[6~" + ENTER)
        assert (
            view.select(
                message="Agent 管理", choices=cards + tools, default="5"
            ).execute()
            == "8"
        )
        pipe.send_text(DOWN + ENTER)
        assert (
            view.select(
                message="Agent 管理", choices=cards + tools, default="8"
            ).execute()
            == "refresh"
        )
        extra = terminal_ui.menu_item("新增 Agent", "extra", "未接入")
        pipe.send_text(UP + ENTER)
        assert (
            view.select(
                message="Agent 管理", choices=[extra, *cards, *tools], default="refresh"
            ).execute()
            == "8"
        )
    assert output.transitions == ["enter", "leave"]


@pytest.mark.parametrize("detected", [True, False])
def test_agent_detail_explains_removal_and_groups_secondary_actions(
    terminal, monkeypatch, tmp_path, detected
):
    from videonote_mcp import client_management

    client = Client(
        "codex",
        tmp_path / ("long-folder-name-" * 8) / "config.toml",
        detected=True,
        detected_by="cli" if detected else "config",
    )
    client.path.parent.mkdir()
    client.path.write_text('[mcp_servers.videonote]\ncommand="videonote"\n')

    def choose(screen):
        assert screen.primary == 2
        assert [item["value"] for item in screen.choices[2:]] == [
            "details",
            "remove",
            "back",
        ]
        for width, height in [(54, 18), (66, 18), (80, 24), (108, 26), (128, 32)]:
            for index in range(5):
                screen.index = index
                rows = render(screen, width, height)
                assert rows[-4].split() == ["配置详情", "移除接入", "返回"]
                assert "Esc" in rows[-1]
                if index == 1:
                    assert "保留设置，可恢复" in "".join(rows)
                if index == 3:
                    assert "删除注册和存档" in "".join(rows)
        return "back"

    monkeypatch.setattr(Screen, "run", choose)
    with terminal_ui.interactive_ui() as view:
        client_management._agent_detail(client, tmp_path / "config", view)


@pytest.mark.parametrize(
    "width,height", [(54, 18), (66, 18), (72, 20), (80, 24), (100, 28), (128, 32)]
)
def test_setup_pages_share_one_fixed_action_row(terminal, monkeypatch, width, height):
    """Inspect menus built by the CLI, including pages with conditional actions."""
    app = Mock()
    monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)
    monkeypatch.setattr(
        cli, "resolve_default_export_formats", lambda: ["srt", "vtt", "json"]
    )
    monkeypatch.setattr(cli.ProviderService, "get_all_providers_safe", lambda: [])
    monkeypatch.setattr(cli, "get_app_config", lambda: {})
    monkeypatch.setattr(
        cli,
        "TranscriberConfigManager",
        lambda: SimpleNamespace(
            get_config=lambda: {
                "transcriber_type": "fast-whisper",
                "whisper_model_size": "small",
                "enable_preprocess": True,
                "diarization": False,
            }
        ),
    )

    def inspect(screen):
        assert screen.primary == count
        assert [c["name"] for c in screen.choices[count:]] == actions
        for index, item in enumerate(screen.choices):
            screen.index = index
            rows = render(screen, width, height)
            assert all(label in rows[-4] for label in actions) and "…" not in rows[-4]
            assert "Esc" in rows[-1] and "…" not in rows[-1]
            if "音频预处理" in actions:
                assert "开" in rows[-4] and "关" in rows[-4]
            if "自动导出" in actions:
                assert "SRT,VTT,JSON" in rows[-4]
            active = [f for f in screen.render(width, height) if f[0] == "class:active"]
            assert len(active) == 1
            if index >= count:
                assert item["name"] in active[0][1]
                active[0][2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
                app.exit.assert_called_with(result=item["value"])
            else:
                assert item["name"].split("  ")[0] in active[0][1]
        return screen.choices[-1]["value"]

    monkeypatch.setattr(Screen, "run", inspect)
    with terminal_ui.interactive_ui() as view:
        for menu, count, actions in [
            (cli._wizard_cookies, 6, ["自定义平台", "返回"]),
            (
                cli._wizard_transcriber,
                6,
                ["音频预处理", "说话人分离", "本地模型", "返回"],
            ),
            (cli._video_menu, 4, ["返回"]),
            (cli._notes_menu, 6, ["自动导出", "返回"]),
            (cli._wizard_data, 2, ["全部清理", "返回"]),
            (cli._wizard_about, 2, ["项目主页", "发行说明", "返回"]),
            (cli._wizard_llm, 0, ["添加供应商", "返回"]),
        ]:
            menu(view)
        monkeypatch.setattr(
            cli,
            "get_app_config",
            lambda: {
                "video_deployment": "local",
                "video_local_base_url": "http://localhost:8000/v1",
                "video_local_model": "demo",
            },
        )
        count, actions = 4, ["测试辅助模型", "返回"]
        cli._video_menu(view)
        count, actions = 30, ["手动输入", "清除默认", "取消"]
        cli._pick_default_model(view, "demo", [f"model-{i}" for i in range(35)])


def test_form_buttons_edit_submit_and_cancel(terminal):
    pipe, output = terminal
    fields = [("API 地址", "", False), ("API Key", "", True), ("模型 ID", "", False)]
    with terminal_ui.interactive_ui() as view:
        view.header("配置向导", "视频理解 · 通用 API")
        for note in [
            "从服务商后台复制地址和密钥。",
            "留空可读取列表。",
            "同一地址可沿用密钥。",
        ]:
            view.add(note)
        screen = Screen(view, "form", message="连接设置", fields=fields)
        for width, height in [(54, 18), (66, 18), (80, 24), (108, 26)]:
            rows = render(screen, width, height)
            for index, (label, _, _) in enumerate(fields):
                assert label in rows[screen._entry_row(index, height)]
            assert rows[-4].split() == ["应用", "取消"]
            assert "Esc" in rows[-1]
        pipe.send_text(
            "host"
            + DOWN
            + "private-value"
            + DOWN
            + "ac"
            + LEFT
            + "b"
            + DOWN
            + RIGHT
            + UP
            + RIGHT
            + "!"
            + DOWN
            + ENTER
        )
        assert screen.run() == ["host", "private-value", "abc!"]
        pipe.send_text("discard" + DOWN + DOWN + DOWN + RIGHT + ENTER)
        with pytest.raises(KeyboardInterrupt):
            view.form("连接设置", fields)
        pipe.send_text("keep" + DOWN + RIGHT + LEFT + ENTER)
        assert view.text("名称").execute() == "keep"
    assert "private-value" not in "".join(output.text)
    assert output.transitions == ["enter", "leave"]


def test_install_multiselect_has_manual_apply_and_cancel(
    terminal, tmp_path, monkeypatch
):
    pipe, output = terminal
    agents = [
        Client("codex", tmp_path / "codex", detected=True),
        Client("cursor", tmp_path / "cursor"),
    ]
    visited = drive_screens(
        monkeypatch,
        pipe,
        [
            " " + DOWN + ENTER,
            " " + DOWN + ENTER,
            " " + DOWN + RIGHT + ENTER,
            " " + DOWN + RIGHT + RIGHT + ENTER,
        ],
    )
    with terminal_ui.interactive_ui():
        assert installer.choose_clients(agents) == agents
        assert installer.choose_clients(agents) == agents[:1]
        with pytest.raises(KeyboardInterrupt):
            installer.choose_clients(agents)
    assert all(name in visited[0][2] for name in ("手动选择", "应用", "取消"))
    assert "手动选择" not in visited[1][2]
    assert output.transitions == ["enter", "leave"]


def test_action_only_menus_keep_safe_default_and_ignore_paging(terminal):
    pipe, _ = terminal
    with terminal_ui.interactive_ui() as view:
        view.header("配置向导", "任务管理")
        keys = "\x1b[5~\x1b[6~" + UP + DOWN
        pipe.send_text(keys + ENTER)
        assert view.confirm(message="确认清理？", default=False).execute() is False
        pipe.send_text(keys + ENTER)
        with pytest.raises(KeyboardInterrupt):
            view.select(
                message="尚无可选项", choices=terminal_ui.with_cancel([])
            ).execute()


def test_cancel_picker_and_checkbox_leave_config_untouched(terminal, monkeypatch):
    from prompt_toolkit.data_structures import Size

    pipe, output = terminal
    monkeypatch.setattr(output, "get_size", lambda: Size(rows=28, columns=100))
    visited = drive_screens(
        monkeypatch,
        pipe,
        [
            RIGHT + ENTER,
            DOWN + DOWN + ENTER,
            "\x03",
            DOWN + DOWN + ENTER,
            " " + DOWN + DOWN + RIGHT + ENTER,
            "\x03",
        ],
    )
    with terminal_ui.interactive_ui() as view:
        cli._video_menu(view)
        cli._notes_menu(view)
    assert visited[1][0] == "选择策略" and "自动导出" in visited[4][0]
    assert "已取消，设置未更改" in visited[2][2]
    assert "已取消，设置未更改" in visited[5][2]
    assert not cli.get_app_config()
    assert output.transitions == ["enter", "leave"]


def test_large_picker_jump_to_actions_and_restore_original_page(terminal, monkeypatch):
    from prompt_toolkit.data_structures import Size

    pipe, output = terminal
    monkeypatch.setattr(output, "get_size", lambda: Size(rows=18, columns=66))
    with terminal_ui.interactive_ui() as view:
        view.header("配置向导", "总结模型")
        cards = [terminal_ui.menu_item(f"model-{i}", i) for i in range(100)]
        choices = terminal_ui.with_cancel(
            [*cards, terminal_ui.menu_action("手动输入", "manual")]
        )
        screen = Screen(view, "select", message="选择模型", choices=choices, default=45)
        rows = render(screen, 66, 18)
        assert "End 底栏" in rows[-1] and "model-45" in "".join(rows)
        pipe.send_text("\x1b[F" + RIGHT + UP + ENTER)
        assert screen.run() == 45
        pipe.send_text("\x1b[F" + ENTER)
        assert (
            view.select(message="选择模型", choices=choices, default=45).execute()
            == "manual"
        )
        multi = Screen(view, "checkbox", message="多选", choices=cards)
        assert "End 底栏" in render(multi, 66, 18)[-1]
        pipe.send_text(" " + "\x1b[F" + ENTER)
        assert multi.run() == [0]


def test_long_prompt_never_covers_actions_or_focused_card(terminal):
    with terminal_ui.interactive_ui() as view:
        view.header("配置向导", "总结模型")
        long_title = "默认模型 · " + "long-model-name/" * 40 + "结束"
        screen = Screen(
            view,
            "select",
            message=long_title,
            choices=terminal_ui.with_cancel(
                [
                    terminal_ui.menu_item("编辑连接", "edit"),
                    terminal_ui.menu_item("测试与选模", "test"),
                ]
            ),
        )
        rows = render(screen, 66, 18)
        assert screen.scrollable and "PgDn" in "".join(rows)
        screen.scroll = 100
        rows = render(screen, 66, 18)
        assert "结束" in "".join(rows) and "编辑连接" in "".join(rows)
        assert rows[-4].strip() == "返回"
        render(screen, 150, 38)
        assert not screen.scrollable and screen.scroll == 0
        confirm = Screen(view, "confirm", message=long_title, default=False)
        assert render(confirm, 66, 18)[-4].split() == ["是", "否"]


def test_form_and_picker_cancel_buttons_never_submit_edits(terminal, monkeypatch):
    app = Mock()
    monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)
    with terminal_ui.interactive_ui() as view:
        view.header("配置向导", "视频理解")
        item = terminal_ui.menu_item("自动选择", "auto")
        for screen in [
            Screen(view, "form", message="连接设置", fields=[("API Key", "", True)]),
            Screen(view, "checkbox", message="多选", choices=[item]),
            Screen(
                view,
                "select",
                message="设备",
                choices=terminal_ui.with_cancel([item], "取消"),
            ),
        ]:
            cancel = next(f for f in screen.render(66, 18) if f[1].strip() == "取消")
            app.exit.reset_mock()
            cancel[2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
            app.exit.assert_called_once()
            assert isinstance(app.exit.call_args.kwargs["exception"], KeyboardInterrupt)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_custom_login_cancel_and_empty_form_do_not_save(
    terminal, tmp_path, monkeypatch, language
):
    pipe, _ = terminal
    visited = drive_screens(
        monkeypatch,
        pipe,
        [
            "\x1b[F" + ENTER,
            "demo" + DOWN + "unused" + DOWN + RIGHT + ENTER,
            ENTER,
            "incomplete" + ENTER,
            "\x03",
        ],
    )
    with setup_language(language), terminal_ui.interactive_ui() as view:
        cli._wizard_cookies(view)
    assert ("登录信息" if language == "zh" else "Sign-in details") in visited[1][0]
    assert ("未保存，请填写平台名称和 Cookie" if language == "zh" else "Enter both the platform name") in visited[4][2]
    assert not (tmp_path / "config" / "downloader.json").exists()


@pytest.mark.parametrize(
    "width,height", [(54, 18), (66, 18), (80, 24), (108, 26), (128, 32)]
)
def test_cleanup_cards_keep_title_first_and_short_id_in_hint(
    terminal, monkeypatch, tmp_path, width, height
):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    tasks = [
        dict(
            task_id=f"{i:08x}abcdef",
            title="课程 — 第 2 讲" if i < 2 else "课程" * 40,
            status="SUCCESS",
            platform="bilibili",
            created_at="2026-12-14T10:15:21",
        )
        for i in range(6)
    ]
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: tasks)
    app = Mock()
    monkeypatch.setattr("videonote_mcp.dashboard.get_app", lambda: app)

    def inspect(screen):
        assert screen.ui.section == "清理任务"
        assert screen.primary == len(tasks)
        for index, task in enumerate(tasks):
            screen.index = index
            rows = render(screen, width, height)
            (selected,) = [
                f for f in screen.render(width, height) if f[0] == "class:active"
            ]
            if index < 2:
                assert selected[1].strip() == task["title"]
            else:
                assert selected[1].strip().startswith("课程") and "…" in selected[1]
            assert "已完成 · 2026-12-14 10:15" in "".join(rows)
            assert "B 站" in rows[-2] and task["task_id"][:8] in rows[-2]
            assert "取消" in rows[-4] and "Esc" in rows[-1]
            selected[2](SimpleNamespace(event_type=MouseEventType.MOUSE_UP))
            app.exit.assert_called_with(result=task["task_id"])
        return "back"

    monkeypatch.setattr(Screen, "run", inspect)
    with terminal_ui.interactive_ui() as view:
        cli._wizard_data_cleanup_one(view)


@pytest.mark.parametrize("delete_note", [False, True])
def test_cleanup_confirmation_disambiguates_same_title_and_prefix(
    terminal, monkeypatch, tmp_path, delete_note
):
    pipe, _ = terminal
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    tasks = [
        dict(task_id="abcd1234" + suffix, title="同名任务", status="SUCCESS")
        for suffix in ("1111", "2222")
    ]
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: tasks)
    cleanup = Mock()
    monkeypatch.setattr("app.utils.task_manifest.cleanup_task_files", cleanup)
    scope_keys = LEFT + ENTER if delete_note else ENTER
    visited = drive_screens(monkeypatch, pipe, [DOWN + ENTER, scope_keys, ENTER])
    with terminal_ui.interactive_ui() as view:
        cli._wizard_data_cleanup_one(view)
    for _, index, text in visited[1:]:
        assert index == 1
        assert (
            "同名任务" in text and "abcd12342222" in text and "abcd12341111" not in text
        )
    assert "仅清理素材" in visited[1][2] and "删除整条任务" in visited[1][2]
    assert "取消" in visited[2][2]
    scope = "删除任务目录、笔记和记录" if delete_note else "保留笔记和记录"
    assert scope in visited[2][2]
    cleanup.assert_not_called()


def test_cleanup_result_stays_on_task_and_does_not_repeat_on_parent(
    terminal, monkeypatch, tmp_path
):
    pipe, _ = terminal
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    tasks = [dict(task_id="material1", title="素材课", status="SUCCESS")]
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: tasks)
    cleanup = Mock(return_value={"deleted": ["raw"], "note_kept": False})
    monkeypatch.setattr("app.utils.task_manifest.cleanup_task_files", cleanup)
    visited = drive_screens(
        monkeypatch, pipe, [RIGHT + ENTER, ENTER, ENTER, LEFT + ENTER, ENTER, ESC]
    )
    with terminal_ui.interactive_ui() as view:
        cli._wizard_data(view)
    cleanup.assert_called_once_with("material1", include_note=False)
    assert "已清理「素材课」" in visited[-2][2]
    assert "已保留任务记录" in visited[-2][2] and "笔记已删" not in visited[-2][2]
    assert "浏览任务" in visited[-1][2] and "已清理" not in visited[-1][2]
