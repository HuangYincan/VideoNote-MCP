"""Full-screen terminal views shared by setup and install. No settings are written here."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from functools import partial
from threading import Event
from types import SimpleNamespace

from prompt_toolkit import Application
from prompt_toolkit.application import get_app, get_app_session
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (
    Float,
    FloatContainer,
    FormattedTextControl,
    Layout,
    Window,
)
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea

from videonote_mcp import __version__
from videonote_mcp.terminal_ui import CheckResult, Navigate

STYLE = Style.from_dict(
    {
        "": "bg:#111827 #dee7f5",
        "brand": "bg:#192439 #65e5ce bold",
        "version": "bg:#192439 #9eb0c9",
        "rail": "bg:#192439 #c6d4e9",
        "navactive": "bg:#254745 #96f6dd bold",
        "title": "#f0f5ff bold",
        "hint": "#a5b7cf",
        "card": "bg:#202e45 #f0f5ff bold",
        "passed": "bg:#202e45 #80eac9 bold",
        "attention": "bg:#202e45 #ffcb83 bold",
        "value": "bg:#202e45 #b1c5e0",
        "secondary": "bg:#192439 #c3d4ec",
        "active": "bg:#87e7d2 #0c2830 bold",
        "activevalue": "bg:#87e7d2 #174245",
        "foot": "bg:#192439 #c3d4ec",
        "ok": "#80eac9 bold",
        "warn": "#ffcb83",
        "entry": "bg:#2d405c #f0f5ff",
        "qr": "bg:#ffffff #000000",
    }
)
INSTALL_STEPS = ("选择 Agent", "语音转写", "安装计划")
CARD_SPLIT = re.compile(r"\s{2,}| — ")
ESCAPES = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def rail_width(width):
    return 21 if width >= 86 else 18 if width >= 66 else 0


def usable(width, height):
    return width >= 54 and height >= 18


class _ScreenOutput:
    """Share the terminal's alternate buffer across consecutive prompt applications."""

    def __init__(self):
        self.output = get_app_session().output
        self.entered = False
        self.inherited = False

    def __getattr__(self, name):
        return getattr(self.output, name)

    def enter_alternate_screen(self):
        if not self.entered and not self.inherited:
            self.output.enter_alternate_screen()
            self.entered = True
        self.output.cursor_goto(0, 0)

    def quit_alternate_screen(self):
        # The wizard owns the buffer. A single completed prompt leaves it open.
        pass

    def close(self):
        if self.entered:
            self.output.quit_alternate_screen()
            self.output.flush()
            self.entered = False


def clean(value):
    text = ESCAPES.sub("", str(value))
    return "".join(c for c in text if c.isprintable())


def fit(value, width):
    """Truncate by terminal cells, including wide CJK characters."""
    text = clean(value)
    width = max(0, width)
    if get_cwidth(text) > width:
        used = 0
        for i, char in enumerate(text):
            used += get_cwidth(char)
            if used >= width:
                text = text[:i] + ("…" if width else "")
                break
    return text + " " * max(0, width - get_cwidth(text))


def wrap(value, width):
    line, used = "", 0
    for char in clean(value):
        size = get_cwidth(char)
        if used + size > width and line:
            yield line
            line, used = "", 0
        line += char
        used += size
    if line:
        yield line


@dataclass
class Activity:
    """Transient display data. Only the UI thread writes to the terminal."""

    label: str
    cancel_event: Event | None = None
    started: float = field(default_factory=time.monotonic)
    detail: str = ""
    qr: tuple[str, ...] = field(default=(), repr=False)
    check_title: str = ""
    result: CheckResult | None = None
    finished: float | None = None

    def show_qr(self, matrix):
        # Two square modules per cell, with a white lower half on the final odd row.
        pairs = zip(matrix[::2], matrix[1::2] + [[False] * len(matrix)])
        self.qr = tuple(
            "".join(" ▄▀█"[2 * int(top) + int(bottom)] for top, bottom in zip(a, b))
            for a, b in pairs
        )


@dataclass
class Dashboard:
    title: str = ""
    section: str = ""
    active: int = 0
    nav: tuple = ()
    notes: tuple = ()
    summary: dict[str, str] = field(default_factory=dict)
    facts: list = field(default_factory=list)
    output: _ScreenOutput = field(default_factory=_ScreenOutput)
    feedback: str = ""
    activity: Activity | None = None
    # Keep the selected Agent visible across a rescan or a trip to the toolbar.
    toolbar_origin: dict[str, str] = field(default_factory=dict)

    def run_with_status(
        self, label, work, *, detail="", cancel_event=None, check_title=""
    ):
        """Run synchronous I/O off the UI loop, waiting for cleanup even on EOF."""
        if self.activity:
            self.activity.detail = label
            return work()
        self.activity = Activity(
            label, cancel_event, detail=detail, check_title=check_title
        )
        try:
            return Screen(self, "progress", message=label).run_progress(work)
        finally:
            self.activity = None

    def header(self, title, section):
        if self.activity:
            self.activity.label = section or title
            return
        self.title, self.section = title, section
        self.notes = (self.feedback,) if section and self.feedback else ()
        self.feedback = ""
        self.facts.clear()

    def add(self, line):
        for item in str(line).splitlines():
            text = clean(item).strip()
            if text:
                if self.activity:
                    self.activity.detail = text
                else:
                    self.notes += (text,)
                if text.startswith(("✓", "⚠", "✗", "已取消", "未保存")):
                    self.feedback = text

    def _prompt(self, kind, **kwargs):
        return SimpleNamespace(execute=lambda: Screen(self, kind, **kwargs).run())

    def select(self, **kwargs):
        return self._prompt("select", **kwargs)

    def checkbox(self, **kwargs):
        return self._prompt("checkbox", **kwargs)

    def confirm(self, **kwargs):
        return self._prompt("confirm", **kwargs)

    def text(self, message, default="", **kwargs):
        return SimpleNamespace(
            execute=lambda: self.form("编辑设置", [(message, default, False)])[0]
        )

    def secret(self, message, **kwargs):
        return SimpleNamespace(
            execute=lambda: self.form("密钥输入", [(message, "", True)])[0]
        )

    def form(self, message, fields):
        return Screen(self, "form", message=message, fields=fields).run()


class Screen:
    """One view, with the same navigation rail for menus, forms and confirmations."""

    def __init__(
        self, ui, kind, *, message, choices=(), default=None, fields=(), **kwargs
    ):
        self.ui, self.kind, self.message = ui, kind, message
        self.home = kind == "select" and not ui.section and bool(ui.nav)
        self.choices = list(choices)
        self.fields = fields
        self.checked = {i for i, c in enumerate(choices) if c.get("enabled")}
        if kind == "confirm":
            default = bool(default)
            self.choices = [
                {"name": "是", "value": True},
                {"name": "否", "value": False},
            ]
        self.index = next(
            (i for i, c in enumerate(self.choices) if c["value"] == default), 0
        )
        self.primary = next(
            (i for i, c in enumerate(self.choices) if c.get("secondary")),
            len(self.choices),
        )
        self.last_card = min(self.index, max(0, self.primary - 1))
        if self.primary and self.index >= self.primary:
            previous = ui.toolbar_origin.get(ui.section)
            self.last_card = next(
                (
                    i
                    for i, c in enumerate(self.choices[: self.primary])
                    if c["value"] == previous
                ),
                self.last_card,
            )
        self.columns = 1
        self.scroll = 0
        self.scrollable = False
        self.scroll_step = 1
        self.page_size = 1
        self.entries = []
        self.label_width = (
            max((get_cwidth(label) for label, _, _ in fields), default=0) + 4
        )

    def _inline(self, pane):
        return self.label_width + 27 <= pane

    def _click(self, action, index, event):
        if event.event_type == MouseEventType.MOUSE_UP:
            app = get_app()
            if action == "nav":
                if self.home:
                    self.index = index
                    self._accept(app)
                elif index != self.ui.active:
                    app.exit(exception=Navigate(self.ui.nav[index]["value"]))
            elif action == "apply":
                self._accept(app)
            elif action == "dismiss":
                app.exit(result=self.ui.activity.result)
            elif action == "card":
                self.index = index
                if self.kind == "checkbox":
                    self.checked.symmetric_difference_update({index})
                else:
                    self._accept(app)
        elif event.event_type in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            direction = -1 if event.event_type == MouseEventType.SCROLL_UP else 1
            if self.scrollable and action != "card":
                self.scroll += direction * self.scroll_step
            else:
                self._navigate("up" if direction < 0 else "down")

    def _move(self, step):
        self.index = max(0, min(len(self.choices) - 1, self.index + step))

    def _navigate(self, key):
        """Arrows follow the visible grid. Only Tab can cross a row horizontally."""
        row, col = divmod(self.index, self.columns)
        tools = len(self.choices) - self.primary
        if key in ("c-i", "s-tab"):
            self._move(1 if key == "c-i" else -1)
        elif tools and self.index >= self.primary:
            tool = self.index - self.primary
            if key == "left" and tool:
                self._move(-1)
            elif key == "right" and tool + 1 < tools:
                self._move(1)
            elif key == "up":
                self.index = self.last_card
        elif key == "left" and col:
            self._move(-1)
        elif (
            key == "right" and col + 1 < self.columns and self.index + 1 < self.primary
        ):
            self._move(1)
        elif key == "up" and row:
            self._move(-self.columns)
        elif key == "down" and (row + 1) * self.columns < self.primary:
            self.index = min(self.index + self.columns, self.primary - 1)
        elif key == "down" and tools:
            self.index = self.primary + col * tools // self.columns
        if self.index < self.primary:
            self.last_card = self.index

    def _accept(self, app):
        if self.kind == "checkbox":
            result = [
                c["value"] for i, c in enumerate(self.choices) if i in self.checked
            ]
        elif self.kind == "form":
            result = [entry.text for entry in self.entries]
        else:
            result = self.choices[self.index]["value"]
            if self.home:
                self.ui.active = self.index
            elif self.index >= self.primary and self.primary:
                self.ui.toolbar_origin[self.ui.section] = self.choices[self.last_card][
                    "value"
                ]
        app.exit(result=result)

    def _details(self, pane):
        ui = self.ui
        # Use a compact two-column summary for short installation and client facts.
        # Longer paths take a full line and remain readable by scrolling.
        notes = []
        gap, half = 2, (pane - 2) // 2
        for label, value, role in ui.facts:
            text = f"{label}  {value}"
            role = "warn" if role in ("warning", "error") else "hint"
            if get_cwidth(text) <= half:
                if (
                    notes
                    and len(notes[-1]) == 1
                    and get_cwidth(notes[-1][0][1]) == half
                ):
                    notes[-1].extend(
                        [("", " " * gap), ("class:" + role, fit(text, half))]
                    )
                else:
                    notes.append([("class:" + role, fit(text, half))])
            else:
                notes.extend([[("class:" + role, s)] for s in wrap(text, pane)])
        for note in ui.notes:
            role = (
                "ok"
                if note.startswith("✓")
                else "warn"
                if note.startswith(("⚠", "✗", "未保存", "操作失败"))
                else "hint"
            )
            notes.extend([[("class:" + role, s)] for s in wrap(note, pane)])
        return notes

    def _cards(self, right, line, items, begin, pane, height, title):
        items, tools = items[: self.primary], items[self.primary :]
        cols = (
            3
            if (pane >= 94 or (tools and pane >= 72)) and len(items) > 4
            else 2
            if (self.home or pane >= 44) and len(items) > 1
            else 1
        )
        self.columns = cols
        remaining = max(1, height - begin - (4 if tools else 1 if self.home else 2))
        rows = (len(items) + cols - 1) // cols
        has_values = any(CARD_SPLIT.search(item["name"]) for item in items)
        stride = 5 if has_values else 4
        if rows * stride > remaining:
            stride = 3
        card_height = stride - 1
        self.page_size = max(1, remaining // stride) * cols
        if self.index < self.primary:
            self.last_card = self.index
        start = (self.last_card // self.page_size) * self.page_size
        if len(items) > self.page_size:
            line(1, "title", f"{title}    {self.last_card + 1} / {len(items)}")
        cell = (pane + 2) // cols - 2
        for pos, item in enumerate(items[start : start + self.page_size], start):
            label, *parts = CARD_SPLIT.split(item["name"], maxsplit=1)
            detail = parts[0].strip() if parts else ""
            if self.kind == "checkbox":
                label = ("[✓] " if pos in self.checked else "[ ] ") + label
            selected = self.index == pos
            handler = partial(self._click, "nav" if self.home else "card", pos)
            y = begin + (pos - start) // cols * stride
            for dy in range(card_height):
                if y + dy >= height - 1:
                    continue
                if (pos - start) % cols:
                    right[y + dy].append(("", "  "))
                first = dy == (1 if card_height >= 3 else 0)
                second = dy == (2 if card_height == 4 else 1)
                value = label if first else detail if second else ""
                role = (
                    ("active" if selected else "card")
                    if first
                    else ("activevalue" if selected else "value")
                )
                if not selected and second and item.get("status"):
                    if item["status"] == "enabled":
                        role = "passed"
                    elif item["status"] in ("conflict", "error", "disabled", "blocked"):
                        role = "attention"
                right[y + dy].append(
                    (
                        "class:" + role,
                        "  " + fit(value, max(0, cell - 3)) + " ",
                        handler,
                    )
                )
        if tools:
            # A separate, compact action row leaves the main grid to the Agents.
            button = (pane + 1) // len(tools) - 1
            if len(tools) == 1:
                button = min(pane, 14)
                right[height - 4].append(("", " " * (pane - button)))
            for index, tool in enumerate(tools, self.primary):
                if index > self.primary:
                    right[height - 4].append(("", " "))
                label = tool["name"]
                pad = " " * max(0, (button - get_cwidth(label)) // 2)
                role = "active" if index == self.index else "secondary"
                right[height - 4].append(
                    (
                        "class:" + role,
                        fit(pad + label, button),
                        partial(self._click, "card", index),
                    )
                )
        if not self.home and self.kind in ("select", "checkbox"):
            choice = self.choices[self.index]
            name = choice["name"]
            if any(
                get_cwidth(part) > cell - 3
                for part in CARD_SPLIT.split(name, maxsplit=1)
            ):
                line(height - 2, "hint", "  ".join(name.split()))
            elif choice.get("hint"):
                line(height - 2, "hint", choice["hint"])

    def render(self, width, height):
        ui = self.ui
        if not usable(width, height):
            return [("class:warn", fit("请放大窗口至 54 × 18 以上", width))]
        rail = rail_width(width)
        qr = ui.activity.qr if self.kind == "progress" else ()
        if qr and len(qr[0]) > width - rail - 4:
            rail = 0
        # In a resized window keep every menu reachable even without a rail.
        if self.home and not rail:
            rail = 18
        pane = max(1, width - rail - 4)
        install = ui.title == "安装向导"
        nav = INSTALL_STEPS if install else [c["name"] for c in ui.nav]
        active = self.index if self.home else ui.active
        if install:
            active = (
                int(ui.section[0]) - 1
                if ui.section[:1] in ("1", "2", "3")
                else 2
                if ui.section == "正在安装"
                else 1
            )
        title = "安装向导" if install else "设置"
        left = [("rail", "", None)] * height
        if rail:
            left[1] = ("brand", "  VideoNote", None)
            left[2] = ("version", f"  v{__version__}", None)
            stride = 2 if height >= 2 * len(nav) + 6 else 1
            for i, name in enumerate(nav):
                y = 5 + i * stride
                if y >= height - 1:
                    break
                mark = "› " if i == active else "  "
                if install:
                    mark = "✓ " if i < active else f"{i + 1} "
                handler = (
                    None
                    if install or self.kind == "progress"
                    else partial(self._click, "nav", i)
                )
                left[y] = (
                    "navactive" if i == active else "rail",
                    " " + mark + name,
                    handler,
                )
        right = [[] for _ in range(height)]

        def line(y, role, text, handler=None):
            if 0 <= y < height:
                right[y] = [("class:" + role, fit(text, pane), handler)]

        if self.kind == "progress":
            items = []
            status = self._progress(line, right, pane, height, qr)
        elif self.home:
            line(1, "title", "设置概览")
            line(
                3,
                "hint",
                self.choices[self.index].get("hint")
                or "选择左侧分类，或点击卡片进入设置。",
            )
            # Navigation owns the order and targets. Missing status text must never hide an entry.
            items = [
                {"name": f"{choice['name']}  {ui.summary.get(choice['value'], '')}"}
                for choice in self.choices
            ]
            begin = 5
        else:
            line(1, "title", ui.section or title)
            items = self.choices
            begin = 3
            if self.kind == "form":
                line(3, "hint", self.message if len(self.fields) > 1 else "编辑设置")
                for i, (label, _, _) in enumerate(self.fields):
                    focused = (
                        self.entries
                        and self.entries[i].control == get_app().layout.current_control
                    )
                    y = 5 + i * 3
                    if self._inline(pane):
                        line(y, "value", "")
                        line(y + 1, "active" if focused else "card", "  " + label)
                        line(y + 2, "value", "")
                    else:
                        line(y, "ok" if focused else "hint", label)
                begin = 6 + 3 * len(self.fields)
                items = []
            else:
                if self.message not in (
                    ui.section,
                    "选择设置",
                    "选择操作",
                    "转写设置",
                    "确认安装计划",
                ):
                    for text in wrap(self.message, pane):
                        line(begin, "title", text)
                        begin += 1
                    begin += 1
            notes = self._details(pane)
            if notes:
                reserve = 6 if items else 1
                if self.primary < len(items):
                    reserve = 8
                keep = max(1, height - begin - reserve)
                self.scrollable = len(notes) > keep
                if self.scrollable:
                    keep = max(1, keep - 1)
                self.scroll_step = min(3, keep)
                self.scroll = min(max(0, self.scroll), max(0, len(notes) - keep))
                end = min(len(notes), self.scroll + keep)
                for row in notes[self.scroll : end]:
                    if begin >= height - 1:
                        break
                    right[begin] = [
                        (style, text, partial(self._click, "notes", 0))
                        for style, text in row
                    ]
                    begin += 1
                if self.scrollable:
                    line(
                        begin,
                        "warn",
                        f"PgUp / PgDn   {self.scroll + 1}–{end} / {len(notes)}",
                    )
                    begin += 1
                begin += 1

        if items:
            self._cards(right, line, items, begin, pane, height, ui.section or title)

        if self.kind == "progress":
            event = ui.activity.cancel_event
            if ui.activity.result:
                keys = "Enter 或 Esc 返回"
            elif event is None:
                keys = (
                    "完成后在此显示结果"
                    if ui.activity.check_title
                    else "完成后自动返回"
                )
            elif event.is_set():
                keys = "正在取消，请稍候…"
            else:
                keys = "Esc 取消" + (f"   {status}" if status else "")
        elif self.kind == "form":
            keys = (
                "↑↓ 切换字段   ←→ 移动光标   Enter 提交   Esc 取消"
                if pane >= 51
                else "↑↓ 切换  Enter 提交  Esc 取消"
            )
        elif self.kind == "checkbox":
            keys = f"方向键移动  空格勾选  Enter 应用 {len(self.checked)} 项  Esc 取消"
            if get_cwidth(keys) + 2 > pane:
                keys = "↑↓←→ 移动  空格勾选  Enter 应用  Esc 取消"
        elif self.home:
            keys = "方向键移动   Enter 进入   Esc 退出"
        else:
            keys = "方向键移动   Enter 确认   Esc " + (
                "取消" if install or self.kind == "confirm" else "返回"
            )
        if get_cwidth(keys) + 2 > pane:
            keys = keys.replace("方向键移动", "↑↓←→").replace("  ", " ")
        line(height - 1, "foot", "  " + keys)
        if self.kind == "progress" and ui.activity.result:
            right[-1] = [
                ("class:foot", fit("  " + keys, pane - 10)),
                ("class:active", "   返回   ", partial(self._click, "dismiss", 0)),
            ]
        if self.kind in ("form", "checkbox") and get_cwidth(keys) + 12 <= pane:
            right[-1] = [
                ("class:foot", fit("  " + keys, pane - 10)),
                ("class:active", "   应用   ", partial(self._click, "apply", 0)),
            ]
        fragments = []
        for y, row in enumerate(right):
            if y:
                fragments.append(("", "\n"))
            if rail:
                role, text, handler = left[y]
                fragments.append(("class:" + role, fit(text, rail), handler))
            fragments.append(("", "  "))
            fragments.extend(row)
            fragments.append(
                ("", " " * max(0, pane + 2 - sum(get_cwidth(f[1]) for f in row)))
            )
        return [f[:2] if len(f) == 3 and f[2] is None else f for f in fragments]

    def _progress(self, line, right, pane, height, qr):
        activity = self.ui.activity
        now = activity.finished if activity.finished is not None else time.monotonic()
        elapsed = max(0, now - activity.started)
        spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(elapsed * 8) % 10]
        timer = f"{int(elapsed // 60):02}:{int(elapsed % 60):02}"
        title = self.ui.section or self.ui.title
        if activity.check_title:
            title = " · ".join(filter(None, (title, activity.check_title)))
        line(1, "title", title)
        y = max(3, height // 3)
        if activity.result:
            result = activity.result
            role = "passed" if result.headline.startswith("✓") else "attention"
            line(y, "value", "")
            line(y + 1, role, f"  {result.headline}")
            line(y + 2, "value", f"     用时 {timer}")
            line(y + 3, "value", "")
            lines = list(wrap(result.detail, pane))
            keep = height - y - 7
            self.scrollable = len(lines) > keep
            self.scroll = min(max(0, self.scroll), max(0, len(lines) - keep))
            for i, detail in enumerate(lines[self.scroll : self.scroll + keep], y + 5):
                line(i, "hint", detail, partial(self._click, "notes", 0))
            if self.scrollable:
                line(height - 2, "hint", "↑↓ 滚动查看详情")
            return
        cancel = activity.cancel_event
        if cancel is not None and cancel.is_set():
            line(5, "hint", "正在结束当前请求…")
            return
        if qr:
            if len(qr) + 1 > height or len(qr[0]) > pane:
                line(4, "warn", "窗口太小，无法完整显示二维码。")
                line(
                    6,
                    "hint",
                    f"请将窗口放大到至少 {max(54, len(qr[0]) + 4)} 列 × {len(qr) + 1} 行。",
                )
                return
            # Never crop a QR code or wrap a line into the next row.
            top = min(2, height - len(qr) - 1)
            line(0, "title", f"{activity.label}   {timer}")
            line(1, "hint", activity.detail)
            pad = " " * ((pane - len(qr[0])) // 2)
            for i, row in enumerate(qr):
                right[i + top] = [("", pad), ("class:qr", row)]
            return activity.detail if top < 2 else ""
        line(y, "value", "")
        line(y + 1, "card", f"  {spinner}  {activity.label}")
        line(y + 2, "value", f"     已用时 {timer}")
        line(y + 3, "value", "")
        for i, detail in enumerate(wrap(activity.detail, pane), y + 5):
            if i >= height - 1:
                break
            line(i, "hint", detail)

    def run_progress(self, work):
        """Keep completed checks in this application. Other operations advance automatically."""
        activity = self.ui.activity
        kb = KeyBindings()

        @kb.add("escape")
        @kb.add("c-c")
        @kb.add("c-d")
        @kb.add("<sigint>")
        def request_cancel(event):
            if activity.result:
                event.app.exit(result=activity.result)
                return
            cancel = activity.cancel_event
            if cancel is not None:
                cancel.set()
            else:
                activity.detail = "此步骤需要等待完成，结果会自动显示。"

        @kb.add("enter", eager=True)
        def dismiss(event):
            if activity.result:
                event.app.exit(result=activity.result)

        @kb.add("up")
        @kb.add("down")
        def scroll(event):
            if activity.result and self.scrollable:
                self.scroll += 1 if event.key_sequence[0].key == "down" else -1

        def draw():
            size = self.ui.output.get_size()
            return self.render(size.columns, size.rows)

        app = Application(
            layout=Layout(
                Window(
                    FormattedTextControl(draw),
                    wrap_lines=False,
                    always_hide_cursor=True,
                )
            ),
            key_bindings=kb,
            style=STYLE,
            full_screen=True,
            mouse_support=bool(activity.check_title),
            output=self.ui.output,
        )
        app.ttimeoutlen = 0.12

        async def animate():
            # Results are static. Once visible, only user input and resizes redraw them.
            while not app.is_done and activity.result is None:
                await asyncio.sleep(0.125)
                if activity.result is None:
                    app.invalidate()

        async def execute():
            app.create_background_task(animate())
            try:
                result = await asyncio.to_thread(work)
            except asyncio.CancelledError:
                cancel = activity.cancel_event
                if cancel is not None:
                    cancel.set()
                raise
            except BaseException as exc:
                if not app.is_done:
                    app.exit(exception=exc)
            else:
                if app.is_done:
                    return
                if activity.check_title and isinstance(result, CheckResult):
                    activity.finished = time.monotonic()
                    activity.result = result
                    app.invalidate()
                else:
                    app.exit(result=result)

        return app.run(pre_run=lambda: app.create_background_task(execute()))

    def run(self):
        self.ui.feedback = ""
        kb = KeyBindings()

        def draw():
            size = get_app().output.get_size()
            return self.render(size.columns, size.rows)

        content = FormattedTextControl(
            draw, focusable=not self.fields, show_cursor=False
        )
        body = Window(content, wrap_lines=False, always_hide_cursor=True)
        floats = []

        def resize(app):
            size = app.output.get_size()
            width = size.columns
            for i, box in enumerate(floats):
                rail = rail_width(width)
                inline = self._inline(width - rail - 4)
                box.left = rail + 2 + (self.label_width if inline else 0)
                box.right = 3 if inline else 2
                box.top = 6 + i * 3 if usable(width, size.rows) else size.rows

        for i, (_, default, secret) in enumerate(self.fields):
            entry = TextArea(
                text=default or "",
                multiline=False,
                password=secret,
                style="class:entry",
                focus_on_click=True,
            )
            entry.buffer.cursor_position = len(entry.text)
            self.entries.append(entry)
            floats.append(
                Float(content=entry, top=6 + i * 3, left=2, right=2, height=1)
            )

        @kb.add("escape")
        @kb.add("c-c")
        def cancel(event):
            event.app.exit(exception=KeyboardInterrupt())

        @kb.add("c-d")
        def eof(event):
            event.app.exit(exception=EOFError())

        @kb.add("enter", eager=True)
        def accept(event):
            size = event.app.output.get_size()
            if usable(size.columns, size.rows):
                self._accept(event.app)

        @kb.add("pageup")
        @kb.add("pagedown")
        def scroll(event):
            sign = 1 if event.key_sequence[0].key == "pageup" else -1
            if self.scrollable:
                self.scroll -= sign * self.scroll_step
            elif self.primary < len(self.choices):
                self.index = min(self.last_card, self.primary - 1)
                self._move(-sign * self.page_size)
                self.index = self.last_card = min(self.index, self.primary - 1)
            else:
                self._move(-sign * self.page_size)

        if self.fields:

            @kb.add("tab")
            @kb.add("down")
            def next_field(event):
                event.app.layout.focus_next()

            @kb.add("s-tab")
            @kb.add("up")
            def prev_field(event):
                event.app.layout.focus_previous()
        else:

            @kb.add("up")
            @kb.add("down")
            @kb.add("left")
            @kb.add("right")
            @kb.add("tab")
            @kb.add("s-tab")
            def move(event):
                self._navigate(event.key_sequence[0].key)

            if self.kind == "checkbox":

                @kb.add(" ")
                def toggle(event):
                    self.checked.symmetric_difference_update({self.index})

            if self.kind == "confirm":

                @kb.add("y")
                @kb.add("n")
                def yn(event):
                    self.index = 0 if event.data == "y" else 1

        window = FloatContainer(content=body, floats=floats)
        layout = Layout(
            window, focused_element=self.entries[0].control if self.fields else content
        )
        app = Application(
            layout=layout,
            key_bindings=kb,
            style=STYLE,
            full_screen=True,
            mouse_support=True,
            before_render=resize,
            output=self.ui.output,
        )
        app.ttimeoutlen = 0.12
        # Pending input can arrive before the first paint when navigating quickly.
        if not self.fields:
            size = app.output.get_size()
            self.render(size.columns, size.rows)
        return app.run()
