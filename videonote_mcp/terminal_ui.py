"""Shared terminal prompts; imports stay lightweight for installer previews."""
import os
import shutil
import sys
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from videonote_mcp.setup_i18n import tr

_dashboard = ContextVar("videonote_dashboard", default=None)


class Navigate(Exception):
    """Leave an unfinished edit and open another section."""


def active_dashboard():
    return _dashboard.get()


def _console_log_allowed(_record):
    # Keep the file handler active, including logs from the dashboard's I/O worker.
    return active_dashboard() is None


@contextmanager
def interactive_ui(enabled=True):
    """Keep shell output, dry runs and noninteractive commands independent of the TUI."""
    # An install launched from client management shares the parent's screen.
    if active_dashboard() is not None:
        yield active_dashboard()
        return
    width, height = shutil.get_terminal_size()
    view = None
    if enabled and sys.stdin.isatty() and color_enabled():
        try:
            from videonote_mcp.dashboard import Dashboard, usable
        except ImportError:
            pass
        else:
            if usable(width, height):
                view = Dashboard()
    if view:
        from app.utils.logger import console_handler

        console_handler.addFilter(_console_log_allowed)
    token = _dashboard.set(view)
    try:
        yield view
    finally:
        _dashboard.reset(token)
        if view:
            console_handler.removeFilter(_console_log_allowed)
            view.output.close()


def ui_print(*args, feedback=False, **kwargs):
    """Pass feedback across the next dashboard redraw without changing console output."""
    view = active_dashboard()
    if view:
        view.add(" ".join(map(str, args)), feedback=feedback)
        return
    print(*args, **kwargs)


def run_with_status(label, work, *, detail="", cancel_event=None):
    """Show blocking work in the wizard, retaining normal output for scripts."""
    view = active_dashboard()
    if view:
        return view.run_with_status(label, work, detail=detail, cancel_event=cancel_event)
    message(label, flush=True)
    return work()


@dataclass(frozen=True)
class CheckResult:
    headline: str
    detail: str = ""


def run_check(title, label, work, *, detail="", cancel_event=None) -> str:
    """A standalone check owns its result until dismissed. Text menus print it once."""
    view = active_dashboard()
    if view:
        view.run_with_status(label, work, detail=detail, cancel_event=cancel_event, check_title=title)
        return ""
    result = run_with_status(label, work)
    return tr("：").join(filter(None, (result.headline, result.detail)))


BACK_KEYS = {"interrupt": [{"key": "escape"}, {"key": "c-c"}]}
COLORS = {"title": "1;36", "section": "1", "label": "36", "value": "1;32",
          "info": "36", "success": "1;32", "warning": "1;33", "error": "1;31",
          "muted": "2", "reset": "0"}
PROMPT_THEME = {
    "": "", "questionmark": "ansicyan bold", "answermark": "ansigreen bold",
    "question": "bold", "answered_question": "ansibrightblack",
    "answer": "ansicyan", "input": "", "pointer": "ansicyan bold",
    "checkbox": "ansigreen bold", "marker": "ansigreen bold", "instruction": "ansibrightblack",
    "long_instruction": "ansibrightblack", "separator": "ansibrightblack", "skipped": "ansibrightblack",
    "validator": "ansired", "fuzzy_prompt": "ansimagenta", "fuzzy_info": "ansicyan",
    "fuzzy_border": "ansicyan", "fuzzy_match": "ansiyellow bold", "spinner_pattern": "ansiyellow",
    "spinner_text": "ansicyan",
}


def _windows_colors(stream) -> bool:
    try:
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(stream.fileno())
        kernel = ctypes.windll.kernel32
        mode = ctypes.c_ulong()
        kernel.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(mode))
                    and kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except (ImportError, AttributeError, OSError, ValueError):
        return False


def color_enabled(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    if not getattr(stream, "isatty", lambda: False)():
        return False
    return os.name != "nt" or _windows_colors(stream)


def ansi(role: str, *, stream=None) -> str:
    return f"\033[{COLORS[role]}m" if color_enabled(stream) else ""


def paint(text, role="info", *, stream=None) -> str:
    code = ansi(role, stream=stream)
    return f"{code}{text}\033[0m" if code else str(text)


def message(text, role="info", *, file=None, **kwargs) -> None:
    file = sys.stdout if file is None else file
    ui_print(paint(text, role, stream=file), file=file, **kwargs)


def field(label, value, note="", *, role="value", indent="  ") -> None:
    view = active_dashboard()
    if view:
        view.facts.append((label, str(value) + note, role))
        return
    ui_print(indent + paint(label + tr("："), "label") + paint(value, role) + paint(note, "muted"), file=sys.stdout)


def _width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def menu_item(label, value, detail="", *, hint=""):
    """Keep labels readable on narrow terminals. Values and stored settings stay intact."""
    if active_dashboard():
        # The dashboard measures the actual card width on each resize.
        return {"name": f"{label}  {detail}" if detail else label, "value": value, "hint": hint}
    if not detail:
        return {"name": label, "value": value}
    columns = shutil.get_terminal_size().columns - 7
    width = sum(map(_width, label))
    prefix = label + " " * max(2, 18 - width)
    available = columns - sum(map(_width, prefix))
    if available < 6:
        return {"name": label, "value": value}
    detail = "".join(c for c in str(detail) if c.isprintable())
    if sum(map(_width, detail)) > available:
        used = 0
        for i, char in enumerate(detail):
            used += _width(char)
            if used >= available:
                detail = detail[:i] + "…"
                break
    return {"name": prefix + detail, "value": value}


def menu_action(label, value, detail="", *, hint="", warning=False):
    """One compact button in the dashboard, an ordinary choice in text menus."""
    if not active_dashboard():
        return menu_item(label, value, detail, hint=hint)
    return {
        "name": label,
        "value": value,
        "secondary": True,
        "detail": detail,
        "hint": hint,
        "warning": warning,
    }


def with_cancel(choices, label=None):
    """Give a dashboard picker a clickable equivalent of Esc, never a saved value."""
    if not active_dashboard():
        return choices
    return [*choices, {**menu_action(tr("返回") if label is None else label, None), "command": "cancel"}]


def prompt_style():
    from InquirerPy import get_style

    enabled = color_enabled()
    return get_style({key: value if enabled else "" for key, value in PROMPT_THEME.items()})


class _ThemedPrompts:
    """Apply one theme to all prompt types without modifying choice names/values."""

    def __init__(self, inquirer):
        self.inquirer = inquirer

    def confirm(self, *, message, default=False, **kwargs):
        return self.select(message=message, choices=[
            {"name": tr("是"), "value": True}, {"name": tr("否"), "value": False},
        ], default=bool(default), **kwargs)

    def __getattr__(self, name):
        factory = getattr(self.inquirer, name)

        def themed(*args, **kwargs):
            kwargs.setdefault("style", prompt_style())
            if name in ("select", "checkbox"):
                kwargs.setdefault("pointer", "›")
                kwargs.setdefault("qmark", "")
                kwargs.setdefault("max_height", "70%")
                kwargs.setdefault("cycle", False)
                if name == "select":
                    kwargs.setdefault("long_instruction", tr("↑↓ 移动    Enter 确认    Esc 返回"))
                else:
                    kwargs.setdefault("instruction", tr("↑↓ 移动 · 空格勾选 · Enter 应用 · Esc 取消"))
            return factory(*args, **kwargs)

        return themed


def header(title: str, section: str = "", *, clear: bool = True) -> None:
    view = active_dashboard()
    if view:
        view.header(title, section)
        return
    if clear and color_enabled():
        print("\033[2J\033[H", end="", file=sys.stdout)
    heading = paint(f"VideoNote  {title}", "title")
    if section:
        heading += paint("  /  ", "muted") + paint(section, "section")
    print(heading + "\n", file=sys.stdout)


def prompts():
    if active_dashboard():
        return active_dashboard()
    try:
        from InquirerPy import inquirer
    except ImportError:
        return None
    return _ThemedPrompts(inquirer)


def checkbox(message: str, choices: list[dict], *, inq=None) -> list:
    inq = inq or prompts()
    if inq:
        return inq.checkbox(message=message, choices=choices, keybindings=BACK_KEYS,
                            instruction=tr("↑↓ 移动 · 空格勾选 · Enter 应用 · Esc 取消"),
                            raise_keyboard_interrupt=True).execute()
    return _plain_checkbox(message, choices)


def _plain_checkbox(message, choices):
    for index, choice in enumerate(choices, 1):
        mark = "✓" if choice.get("enabled") else " "
        print(paint(f"  {index}. [{mark}] {choice['name']}", "success" if choice.get("enabled") else "info"), file=sys.stdout)
    while True:
        answer = input(message + tr("  ·  逗号分隔，回车保留，0 清空，q 取消 > ")).strip()
        if answer.lower() == "q":
            raise KeyboardInterrupt
        if not answer:
            return [item["value"] for item in choices if item.get("enabled")]
        if answer == "0":
            return []
        try:
            indexes = list(dict.fromkeys(int(item.strip()) - 1 for item in answer.split(",")))
            if all(0 <= index < len(choices) for index in indexes):
                return [choices[index]["value"] for index in indexes]
        except ValueError:
            pass
        print(paint(tr("请输入列表中的序号。"), "warning"), file=sys.stdout)


def select(message: str, choices: list[dict], default=None, *, inq=None):
    inq = inq or prompts()
    if inq:
        return inq.select(message=message, choices=choices, default=default,
                          keybindings=BACK_KEYS, raise_keyboard_interrupt=True).execute()
    return _plain_select(message, choices, default)


def _plain_select(message, choices, default):
    for index, choice in enumerate(choices, 1):
        mark = "*" if choice["value"] == default else " "
        print(f" {mark} {index}. {choice['name']}", file=sys.stdout)
    while True:
        answer = input(tr("{0}  ·  0 返回 > ", message)).strip()
        if answer.lower() in ("0", "q"):
            raise KeyboardInterrupt
        if not answer and default is not None:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1]["value"]
        print(tr("请输入列表中的序号。"), file=sys.stdout)


def confirm(message: str, default: bool = False, *, inq=None) -> bool:
    inq = inq or prompts()
    if inq:
        return inq.confirm(message=message, default=default, keybindings=BACK_KEYS,
                           raise_keyboard_interrupt=True).execute()
    return _plain_confirm(message, default)


def _plain_confirm(message, default):
    while True:
        answer = input(message + (" [Y/n]: " if default else " [y/N]: ")).strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer in ("y", "yes")
        if answer == "q":
            raise KeyboardInterrupt
        print(tr("请输入 y 或 n。"), file=sys.stdout)


class _PlainPrompt:
    def __init__(self, execute):
        self.execute = execute


class PlainPrompts:
    """Use the same settings, validation and save paths with numeric input."""

    def select(self, *, message, choices, default=None, **kwargs):
        return _PlainPrompt(lambda: _plain_select(message, choices, default))

    def checkbox(self, *, message, choices, **kwargs):
        return _PlainPrompt(lambda: _plain_checkbox(message, choices))

    def confirm(self, *, message, default=False, **kwargs):
        return _PlainPrompt(lambda: _plain_confirm(message, default))

    def text(self, *, message, default="", **kwargs):
        suffix = f" [{default}]" if default else ""
        return _PlainPrompt(lambda: input(f"{message}{suffix}: ").strip() or default)

    def secret(self, *, message, **kwargs):
        import getpass

        return _PlainPrompt(lambda: getpass.getpass(message + ": "))
