"""Exercise the setup UI with local settings only, including the numbered fallback."""
import ast
import re
import sys
from collections import Counter
from pathlib import Path
from string import Formatter

import pytest

from videonote_mcp import cli, terminal_ui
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
def test_numbered_menu_and_language_precedence(monkeypatch, capsys, env, args, expected):
    monkeypatch.setenv("VIDEONOTE_UI_LANG", env)
    monkeypatch.setattr("builtins.input", lambda _: "8")
    cli._setup_cli(["--plain", *args])
    assert f"3. {expected}" in capsys.readouterr().out
    assert tr("返回") == "返回"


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
        assert not re.search(r"[\u3400-\u9fff]", message + "".join(item["name"] for item in choices))
        values = [item["value"] for item in choices]
        if message == "Settings":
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
