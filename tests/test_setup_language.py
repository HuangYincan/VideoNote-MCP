"""Exercise the setup UI with local settings only, including the numbered fallback."""
import ast
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from string import Formatter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from videonote_mcp import cli, setup_i18n, terminal_ui
from videonote_mcp.setup_i18n import _english, display_label, setup_language, tr


def test_english_catalog_covers_templates_and_preserves_format_specs():
    def fields(template):
        return Counter((key, spec, conversion) for _, key, spec, conversion in Formatter().parse(template)
                       if key is not None)

    catalog = _english()
    for source, translation in catalog.items():
        assert translation.strip(), source
        assert fields(source) == fields(translation), source
    for path in Path(cli.__file__).parent.glob("*.py"):
        code = path.read_text(encoding="utf-8")
        if "setup_i18n import" not in code:
            continue
        for call in ast.walk(ast.parse(code)):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "tr"):
                continue
            if isinstance(call.args[0], ast.Constant):
                source = call.args[0].value
                assert source in catalog, (path.name, call.lineno, source)
                assert {int(key) for key, _, _ in fields(source)} == set(range(len(call.args) - 1)), source


@pytest.mark.parametrize(("env", "args", "expected"), [
    ("", [], "语音转写"),
    ("unsupported", [], "语音转写"),
    ("EN", [], "Transcribe"),
    ("en", ["--lang", "zh"], "语音转写"),
    ("zh", ["--lang", "en"], "Transcribe"),
])
def test_numbered_menu_and_language_precedence(monkeypatch, tmp_path, capsys, env, args, expected):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("VIDEONOTE_UI_LANG", env)
    monkeypatch.setattr("builtins.input", lambda _: "8")
    cli._setup_cli(["--plain", *args])
    assert f"3. {expected}" in capsys.readouterr().out
    assert tr("返回") == "返回"
    assert not list(tmp_path.iterdir())


def test_switch_language_live_and_remember_only_explicit_choices(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("VIDEONOTE_UI_LANG", "zh")
    settings = tmp_path / "app_config.json"
    settings.write_text('{"notes_dir": "中文 {0}", "default_style": "academic"}', encoding="utf-8")
    original = settings.read_bytes()

    def run(*answers, args=()):
        scripted = iter(answers)
        monkeypatch.setattr("builtins.input", lambda _: next(scripted))
        cli._setup_cli(["--plain", *args])
        assert not list(scripted)
        assert tr("返回") == "返回"
        return capsys.readouterr().out

    output = run("9", "2", "8")
    assert "9. 语言 / Language" in output and "1. 简体中文" in output and "2. English" in output
    assert output.index("1. Agent 管理") < output.index("1. Agents")
    assert "Exited setup" in output
    assert json.loads((tmp_path / "setup_ui.json").read_text(encoding="utf-8")) == {"language": "en"}
    assert "1. Agent 管理" in run("8", args=("--lang", "zh"))
    assert "1. Agents" in run("9", "0", "8")
    assert "1. Agents" in run("8")
    assert "已退出设置" in run("9", "1", "8")
    monkeypatch.setenv("VIDEONOTE_UI_LANG", "en")
    assert "1. Agent 管理" in run("8")
    assert settings.read_bytes() == original


def test_language_picker_cancel_and_write_error(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("VIDEONOTE_UI_LANG", raising=False)
    responses = iter(["9", "0", "8"])
    monkeypatch.setattr("builtins.input", lambda _: next(responses))
    cli._setup_cli(["--plain", "--lang", "en"])
    assert not list(responses) and not list(tmp_path.iterdir())
    assert "Exited setup" in capsys.readouterr().out

    # A directory in place of a preferences file works even when running as root.
    (tmp_path / "setup_ui.json").mkdir()
    responses = iter(["9", "1", "0", "8"])
    cli._setup_cli(["--plain", "--lang", "en"])
    output = capsys.readouterr().out
    assert "Couldn't save" in output and "Exited setup" in output
    assert not list(responses)
    assert tr("返回") == "返回"


@pytest.mark.parametrize("raw", ["bad json", "[]", '{"language": []}', '{"language": "xx"}'])
def test_invalid_saved_language_falls_back_without_rewriting(monkeypatch, tmp_path, raw):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("VIDEONOTE_UI_LANG", "en")
    pref = tmp_path / "setup_ui.json"
    pref.write_text(raw, encoding="utf-8")
    assert setup_i18n.default_language() == "en"
    assert pref.read_text(encoding="utf-8") == raw


def test_progress_uses_setup_language_in_download_pool(monkeypatch):
    activity = SimpleNamespace(detail="")
    monkeypatch.setattr(cli, "active_dashboard", lambda: SimpleNamespace(activity=activity))
    with setup_language("en"), ThreadPoolExecutor(max_workers=1) as pool:
        bar_class = cli._tqdm_bar()
        for desc, unit, label in [("Downloading", "B", "Transferred"), ("Writing", "B", "Written"),
                                  ("Files", "it", "File")]:
            with bar_class(total=4, desc=desc, unit=unit, miniters=1, mininterval=0) as bar:
                pool.submit(bar.update, 1).result()
                assert activity.detail.startswith(label) and "25%" in activity.detail


@pytest.mark.parametrize(("platform", "hint"), [
    ("darwin", "Metal build"), ("linux", "CUDA build"), ("win32", "WSL2"),
])
def test_english_video_hints_and_validation_are_localized(monkeypatch, tmp_path, capsys, platform, hint):
    from app.video_providers import wemm_device, wemm_models

    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("VIDEONOTE_WEMM_GPU_LAYERS", raising=False)
    monkeypatch.setattr(wemm_models, "runner", lambda: None)
    monkeypatch.setattr(wemm_models, "installed", lambda *_: False)
    monkeypatch.setattr(wemm_device, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(wemm_device, "probe", lambda _: wemm_device.Probe(reason="GPU 检测超时"))
    inq = Mock()
    inq.select.return_value.execute.side_effect = ["native", KeyboardInterrupt, "gemini"]
    inq.text.return_value.execute.return_value = "gemini-demo"
    inq.secret.return_value.execute.return_value = ""
    with setup_language("en"):
        cli._wizard_video(inq)
        cli._wemm_acceleration("fake-runner")
        cli._wizard_video(inq)
    output = capsys.readouterr().out
    assert hint in output and "GPU check timed out" in output and "Gemini API key" in output
    assert not re.search(r"[\u3400-\u9fff]", output)
    assert not list(tmp_path.iterdir())


def test_help_and_interrupt_restore_the_callers_language(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_:
        cli._setup_cli(["--help", "--lang", "en"])
    assert exit_.value.code == 0
    assert "numbered menus" in capsys.readouterr().out
    assert tr("返回") == "返回"

    def interrupt(_):
        assert tr("返回") == "Back"
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_wizard", interrupt)
    cli._setup_cli(["--lang", "en", "--plain"])
    assert "Exited setup" in capsys.readouterr().out
    assert tr("返回") == "返回"


def test_english_selections_save_original_ids_and_paths(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    folder = str(tmp_path / "笔记 {0}")
    # Notes → style, auto-export, save location. Video → device.
    answers = iter(["5", "3", "3", "7", "1,3", "6", folder, "8", "4", "3", "3", "5", "8"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    cli._setup_cli(["--plain", "--lang", "en"])
    assert not list(answers)
    output = capsys.readouterr().out
    assert "Academic" in output and "CPU only" in output and "SRT,JSON" in output
    assert cli.get_app_config() == {
        "default_style": "academic",
        "default_export_formats": ["srt", "json"],
        "notes_dir": folder,
        "video_native_device": "cpu",
    }


def test_display_labels_preserve_unknown_ids_and_interpolated_data():
    with setup_language("en"):
        assert display_label(cli._NOTE_STYLES, "academic") == "Academic"
        assert display_label(cli._NOTE_STYLES, "返回") == "返回"
        assert tr("  任务 ID：{0}", "取消 {0}") == "  Task ID: 取消 {0}"
        assert tr("  原始时长：{0:g} 秒", 1.5) == "  Duration: 1.5 s"
        assert tr("untranslated {0}", "x") == "untranslated x"
        with setup_language("zh"):
            assert tr("返回") == "返回"
        assert tr("返回") == "Back"


def test_qr_feedback_does_not_depend_on_matching_translated_text(monkeypatch):
    lines = []

    class View:
        add = staticmethod(lines.append)

    monkeypatch.setattr(cli, "active_dashboard", lambda: View())
    with setup_language("en"):
        cli._login_message("fallback command", file=sys.stdout, kind="hint")
        cli._login_message("expired", file=sys.stdout, kind="expired")
        cli._login_message("closed", file=sys.stdout, kind="warning")
    assert lines == ["⚠ QR code expired. Scan again.", "⚠ closed"]


def test_all_sections_show_english_labels_and_keep_menu_values(monkeypatch, tmp_path):
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("videonote_mcp.client_management.clients", lambda *_: [])
    sections = ["agents", "cookies", "transcriber", "video", "notes", "data", "about", "exit"]
    expected = iter(sections)
    pages = []

    def select(*, message, choices, default=None, **kwargs):
        ordinary = [item for item in choices if item["value"] != "language"]
        assert not re.search(r"[\u3400-\u9fff]", message + "".join(item["name"] for item in ordinary))
        values = [item["value"] for item in ordinary]
        if message == "Settings":
            assert choices[-1]["name"] == "语言 / Language"
            assert values == sections
            return terminal_ui._PlainPrompt(lambda: next(expected))
        assert "back" in values
        pages.append(message)
        return terminal_ui._PlainPrompt(lambda: "back")

    inq = terminal_ui.PlainPrompts()
    monkeypatch.setattr(inq, "select", select)
    with setup_language("en"):
        cli._wizard(inq)
    assert len(pages) == len(sections) - 1
