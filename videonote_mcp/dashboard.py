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
from prompt_toolkit.filters import Condition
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
from videonote_mcp.setup_i18n import tr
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
        "caution": "bg:#322a30 #ffca9e",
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
# The final four rows hold buttons, a gap, the focused item's hint and key help.
ACTION_ROWS = 4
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
    # A refresh can reorder cards. Restore the original value, not its old slot.
    toolbar_origin: dict[tuple[str, str], object] = field(default_factory=dict)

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

    def add(self, line, *, feedback=False):
        for item in str(line).splitlines():
            text = clean(item).strip()
            if text:
                if self.activity:
                    self.activity.detail = text
                else:
                    self.notes += (text,)
                # Callers mark icon-free outcomes such as cancellation in any language.
                if feedback or text.startswith(("✓", "⚠", "✗")):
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
            execute=lambda: self.form(tr("编辑设置"), [(message, default, False)])[0]
        )

    def secret(self, message, **kwargs):
        return SimpleNamespace(
            execute=lambda: self.form(tr("密钥输入"), [(message, "", True)])[0]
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
        # Stable grouping keeps the numeric/text menu order independent of the layout.
        self.choices = sorted(choices, key=lambda item: bool(item.get("secondary")))
        self.fields = fields
        if kind == "confirm":
            default = bool(default)
            self.choices = self.choices or [
                {"name": tr("是"), "value": True, "secondary": True},
                {"name": tr("否"), "value": False, "secondary": True},
            ]
        elif kind in ("checkbox", "form"):
            self.choices.extend(
                [
                    {
                        "name": tr("应用"),
                        "value": None,
                        "secondary": True,
                        "command": "apply",
                    },
                    {
                        "name": tr("取消"),
                        "value": None,
                        "secondary": True,
                        "command": "cancel",
                    },
                ]
            )
        self.checked = {i for i, c in enumerate(self.choices) if c.get("enabled")}
        self.index = next(
            (
                i
                for i, c in enumerate(self.choices)
                if c["value"] == default and not c.get("command")
            ),
            0,
        )
        self.primary = next(
            (i for i, c in enumerate(self.choices) if c.get("secondary")),
            len(self.choices),
        )
        self.origin_key = (ui.section, message)
        self.last_card = min(self.index, max(0, self.primary - 1))
        if self.primary and self.index >= self.primary:
            previous = ui.toolbar_origin.get(self.origin_key)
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
        self.form_control = None
        self.label_width = (
            max((get_cwidth(label) for label, _, _ in fields), default=0) + 4
        )

    def _inline(self, pane):
        return self.label_width + 27 <= pane

    def _entry_row(self, index, height):
        # Leave room for field help and the action row on small terminals.
        stride = 2 if 6 + 3 * len(self.fields) + 8 > height else 3
        return 6 + index * stride

    def _editing(self):
        return bool(self.fields) and (
            self.form_control is None
            or get_app().layout.current_control != self.form_control
        )

    def _click(self, action, index, event):
        if event.event_type == MouseEventType.MOUSE_UP:
            app = get_app()
            if action == "nav":
                if self.home:
                    self.index = index
                    self._accept(app)
                elif index != self.ui.active:
                    app.exit(exception=Navigate(self.ui.nav[index]["value"]))
            elif action == "dismiss":
                app.exit(result=self.ui.activity.result)
            elif action == "button":
                self.index = index
                self._accept(app, from_button=True)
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
            elif self.kind not in ("progress", "form"):
                self._navigate("up" if direction < 0 else "down")

    def _move(self, step):
        self.index = max(0, min(len(self.choices) - 1, self.index + step))

    def _navigate(self, key):
        """Arrows follow the visible grid. Only Tab can cross a row horizontally."""
        row, col = divmod(self.index, self.columns)
        tools = len(self.choices) - self.primary
        if key == "end" and tools and self.index < self.primary:
            self.last_card = self.index
            self.index = self.primary
        elif key in ("c-i", "s-tab"):
            self._move(1 if key == "c-i" else -1)
        elif tools and self.index >= self.primary:
            tool = self.index - self.primary
            if key == "left" and tool:
                self._move(-1)
            elif key == "right" and tool + 1 < tools:
                self._move(1)
            elif key == "up" and self.primary:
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

    def _accept(self, app, *, from_button=False):
        choice = self.choices[self.index]
        if choice.get("command") == "cancel" and (from_button or not self._editing()):
            app.exit(exception=KeyboardInterrupt())
            return
        if self.kind == "checkbox":
            result = [
                c["value"]
                for i, c in enumerate(self.choices[: self.primary])
                if i in self.checked
            ]
            if self.index >= self.primary and not choice.get("command"):
                result.append(choice["value"])
        elif self.kind == "form":
            result = [entry.text for entry in self.entries]
        else:
            result = choice["value"]
            if self.home:
                self.ui.active = self.index
            if self.index >= self.primary and self.primary:
                self.ui.toolbar_origin[self.origin_key] = self.choices[self.last_card][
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
                if note.startswith(("⚠", "✗"))
                else "hint"
            )
            notes.extend([[("class:" + role, s)] for s in wrap(note, pane)])
        return notes

    def _buttons(self, right, pane, height):
        """Keep actions on one fixed row, independent of card pages and scrolling."""
        dismiss = self.kind == "progress"
        tools = [{"name": tr("返回")}] if dismiss else self.choices[self.primary :]
        if not tools:
            return
        labels = [
            f"{item['name']} · {item['detail']}" if item.get("detail") else item["name"]
            for item in tools
        ]
        count = len(labels)
        room = pane - (count - 1)
        # Compact the separator first, keeping the on/off state visible at 66 columns.
        if sum(map(get_cwidth, labels)) + 2 * count > room:
            labels = [label.replace(" · ", " ") for label in labels]
        if sum(map(get_cwidth, labels)) > room:
            labels = [tool.get("compact", label) for tool, label in zip(tools, labels)]
        widths = list(map(get_cwidth, labels))
        row = right[height - ACTION_ROWS]
        if count == 1:
            room = min(pane, max(14, widths[0] + 4))
            row.append(("", " " * (pane - room)))
        # Share the row evenly unless a long label needs another button's spare cells.
        reserved = sum(widths)
        for i, pos in enumerate(
            sorted(range(count), key=widths.__getitem__, reverse=True)
        ):
            reserved -= widths[pos]
            equal = room // (count - i)
            widths[pos] = max(equal, min(widths[pos] + 2, room - reserved))
            room -= widths[pos]
        for i, (tool, label, width) in enumerate(zip(tools, labels, widths)):
            if i:
                row.append(("", " "))
            pos = self.primary + i
            selected = dismiss or (pos == self.index and not self._editing())
            role = (
                "active"
                if selected
                else "caution"
                if tool.get("warning")
                else "secondary"
            )
            pad = " " * max(0, (width - get_cwidth(label)) // 2)
            row.append(
                (
                    "class:" + role,
                    fit(pad + label, width),
                    partial(self._click, "dismiss" if dismiss else "button", pos),
                )
            )

    def _cards(self, right, line, items, begin, pane, height, title):
        tools = self.primary < len(self.choices)
        cols = (
            3
            if (pane >= 94 or (tools and not self.home and pane >= 72))
            and len(items) > 4
            else 2
            if (self.home or pane >= 44) and len(items) > 1
            else 1
        )
        # Give long task titles room without changing the compact settings grid.
        min_width = max(item.get("min_width", 0) for item in items)
        if min_width:
            cols = min(cols, max(1, (pane + 2) // (min_width + 2)))
        self.columns = cols
        bottom = height - (ACTION_ROWS if tools else 1 if self.home else 2)
        remaining = max(1, bottom - begin)
        rows = (len(items) + cols - 1) // cols
        has_values = any(
            item.get("detail") or CARD_SPLIT.search(item["name"]) for item in items
        )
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
        base, extra = divmod(pane - 2 * (cols - 1), cols)
        for pos, item in enumerate(items[start : start + self.page_size], start):
            cell = base + (pos % cols < extra)
            if "detail" in item:
                # Titles can contain the same punctuation used by legacy menu labels.
                label, detail = item["name"], item["detail"]
            else:
                label, *parts = CARD_SPLIT.split(item["name"], maxsplit=1)
                detail = parts[0].strip() if parts else ""
            if self.kind == "checkbox":
                label = ("[✓] " if pos in self.checked else "[ ] ") + label
            selected = self.index == pos
            handler = partial(self._click, "nav" if self.home else "card", pos)
            y = begin + (pos - start) // cols * stride
            for dy in range(card_height):
                if y + dy >= bottom:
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
        if (
            not self.home
            and self.index < self.primary
            and self.kind in ("select", "checkbox")
        ):
            choice = self.choices[self.index]
            name = choice["name"]
            cell = base + (self.index % cols < extra)
            if "detail" in choice and choice.get("hint"):
                hint = choice["hint"]
                if get_cwidth(name) > cell - 3:
                    hint += " · " + name
                line(height - 2, "hint", hint)
            elif any(
                get_cwidth(part) > cell - (7 if self.kind == "checkbox" else 3)
                for part in CARD_SPLIT.split(name, maxsplit=1)
            ):
                line(height - 2, "hint", "  ".join(name.split()))
            elif choice.get("hint"):
                line(height - 2, "hint", choice["hint"])

    def _body(self, line, right, pane, height):
        """Reserve space for the action row and at least one row of cards."""
        begin = 3
        bottom = height - (ACTION_ROWS if self.primary < len(self.choices) else 2)
        if self.primary:
            bottom -= 4
        notes = self._details(pane)
        if self.kind == "form":
            line(3, "hint", self.message if len(self.fields) > 1 else tr("编辑设置"))
            for i, (label, _, _) in enumerate(self.fields):
                focused = (
                    self.entries
                    and self.entries[i].control == get_app().layout.current_control
                )
                y = self._entry_row(i, height)
                if self._inline(pane):
                    line(y, "active" if focused else "card", "  " + label)
                    if self._entry_row(i + 1, height) - y == 3:
                        line(y - 1, "value", "")
                        line(y + 1, "value", "")
                else:
                    line(y - 1, "ok" if focused else "hint", label)
            begin = self._entry_row(len(self.fields), height)
        elif self.message not in (
            self.ui.section,
            self.ui.section.partition("  ")[2],
            tr("选择设置"),
            tr("选择操作"),
            tr("转写设置"),
            tr("确认安装计划"),
        ):
            confirm = self.kind == "confirm"
            prompt = list(wrap(self.message, pane - 4 if confirm else pane))
            needed = len(prompt) + (3 if confirm else 1)
            if begin + needed + (2 if notes else 0) > bottom:
                # A long model ID or path must not push buttons or cards off screen.
                notes = [[("class:title", text)] for text in prompt] + notes
            else:
                if confirm:
                    begin = max(
                        begin, min(height // 3, bottom - needed - len(notes) - 1)
                    )
                    line(begin, "value", "")
                    begin += 1
                for text in prompt:
                    line(
                        begin,
                        "card" if confirm else "title",
                        "  " + text if confirm else text,
                    )
                    begin += 1
                if confirm:
                    line(begin, "value", "")
                    begin += 1
                begin += 1
        if not notes:
            self.scrollable = False
            self.scroll = 0
            return begin
        keep = max(1, bottom - begin)
        self.scrollable = len(notes) > keep
        if self.scrollable:
            keep = max(1, keep - 1)
        self.scroll_step = min(3, keep)
        self.scroll = min(max(0, self.scroll), max(0, len(notes) - keep))
        end = min(len(notes), self.scroll + keep)
        for row in notes[self.scroll : end]:
            right[begin] = [
                (style, text, partial(self._click, "notes", 0)) for style, text in row
            ]
            begin += 1
        if self.scrollable:
            line(begin, "warn", f"PgUp / PgDn   {self.scroll + 1}–{end} / {len(notes)}")
            begin += 1
        return begin + 1

    def render(self, width, height):
        ui = self.ui
        if not usable(width, height):
            return [("class:warn", fit(tr("请放大窗口至 54 × 18 以上"), width))]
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
        title = "安装向导" if install else tr("设置")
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
            line(1, "title", tr("设置概览"))
            line(
                3,
                "hint",
                self.choices[self.index].get("hint")
                or tr("选择左侧分类，或点击卡片进入设置。"),
            )
            # Navigation owns the order and targets. Missing status text must never hide an entry.
            items = [
                {"name": f"{choice['name']}  {ui.summary.get(choice['value'], '')}"}
                for choice in self.choices[: self.primary]
            ]
            begin = 5
        else:
            line(1, "title", ui.section or title)
            items = self.choices[: self.primary]
            begin = self._body(line, right, pane, height)

        if items:
            self._cards(right, line, items, begin, pane, height, ui.section or title)

        if self.kind != "progress" or ui.activity.result:
            self._buttons(right, pane, height)
        if (
            self.index >= self.primary
            and self.choices
            and not self.home
            and not self._editing()
        ):
            hint = self.choices[self.index].get("hint")
            if hint:
                line(height - 2, "hint", hint)

        cancel = (
            install
            or self.kind in ("form", "checkbox", "confirm")
            or (self.choices and self.choices[-1]["name"] == tr("取消"))
        )
        escape = tr("退出") if self.home else tr("取消") if cancel else tr("返回")
        if self.kind == "progress":
            event = ui.activity.cancel_event
            if ui.activity.result:
                keys = tr("Enter 或 Esc 返回")
            elif event is None:
                keys = (
                    tr("完成后在此显示结果")
                    if ui.activity.check_title
                    else tr("完成后自动返回")
                )
            elif event.is_set():
                keys = tr("正在取消，请稍候…")
            else:
                keys = tr("Esc 取消") + (f"   {status}" if status else "")
        elif self.index >= self.primary and not self._editing():
            keys = tr("←→ 选择   ") if len(self.choices) - self.primary > 1 else ""
            if self.fields:
                keys += tr("↑ 回输入框   ")
            elif self.primary and pane >= 44:
                keys += tr("↑ 回卡片   ")
            keys += tr("Enter 确认   Esc {0}", escape)
        elif self.kind == "form":
            keys = (
                tr("↑↓ 切换字段   ←→ 移动光标   Enter 提交   Esc 取消")
                if pane >= 51
                else tr("↑↓ 切换  Enter 提交  Esc 取消")
            )
        elif self.kind == "checkbox":
            keys = tr("方向键移动  空格勾选  Enter 应用 {0} 项  Esc 取消", len(self.checked))
            if get_cwidth(keys) + 2 > pane:
                keys = tr("↑↓←→ 移动  空格勾选  Enter 应用  Esc 取消")
        elif self.home:
            keys = tr("方向键移动   Enter 进入   Esc 退出")
        else:
            keys = tr("方向键移动   Enter 确认   Esc {0}", escape)
        if (
            self.index < self.primary < len(self.choices)
            and self.page_size < self.primary
        ):
            keys += tr("   End 底栏")
            if self.kind == "checkbox" and get_cwidth(keys) + 2 > pane:
                keys = tr("↑↓←→ 空格勾选 Enter 应用 Esc 取消 End 底栏")
        if get_cwidth(keys) + 2 > pane:
            keys = " ".join(keys.replace(tr("方向键移动"), "↑↓←→").split())
        line(height - 1, "foot", "  " + keys)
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
            line(y + 2, "value", tr("     用时 {0}", timer))
            line(y + 3, "value", "")
            lines = list(wrap(result.detail, pane))
            keep = height - y - 9
            self.scrollable = len(lines) > keep
            self.scroll = min(max(0, self.scroll), max(0, len(lines) - keep))
            for i, detail in enumerate(lines[self.scroll : self.scroll + keep], y + 5):
                line(i, "hint", detail, partial(self._click, "notes", 0))
            if self.scrollable:
                line(height - 2, "hint", tr("↑↓ 滚动查看详情"))
            return
        cancel = activity.cancel_event
        if cancel is not None and cancel.is_set():
            line(5, "hint", tr("正在结束当前请求…"))
            return
        if qr:
            if len(qr) + 1 > height or len(qr[0]) > pane:
                line(4, "warn", tr("窗口太小，无法完整显示二维码。"))
                line(
                    6,
                    "hint",
                    tr("请将窗口放大到至少 {0} 列 × {1} 行。", max(54, len(qr[0]) + 4), len(qr) + 1),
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
        line(y + 2, "value", tr("     已用时 {0}", timer))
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
                activity.detail = tr("此步骤需要等待完成，结果会自动显示。")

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

        content = FormattedTextControl(draw, focusable=True, show_cursor=False)
        if self.fields:
            self.form_control = content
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
                box.top = (
                    self._entry_row(i, size.rows)
                    if usable(width, size.rows)
                    else size.rows
                )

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
            elif not self.primary:
                return
            elif self.primary < len(self.choices):
                self.index = min(self.last_card, self.primary - 1)
                self._move(-sign * self.page_size)
                self.index = self.last_card = min(self.index, self.primary - 1)
            else:
                self._move(-sign * self.page_size)

        if self.fields:
            on_buttons = Condition(lambda: get_app().layout.current_control == content)

            @kb.add("tab")
            @kb.add("down")
            def next_field(event):
                if on_buttons():
                    if event.key_sequence[0].key == "c-i":
                        self._move(1)
                else:
                    event.app.layout.focus_next()
                    self.index = 0

            @kb.add("s-tab")
            @kb.add("up")
            def prev_field(event):
                if on_buttons() and self.index and event.key_sequence[0].key == "s-tab":
                    self._move(-1)
                elif event.app.layout.current_control != self.entries[0].control:
                    event.app.layout.focus_previous()

            @kb.add("left", filter=on_buttons)
            @kb.add("right", filter=on_buttons)
            def move_button(event):
                self._navigate(event.key_sequence[0].key)
        else:

            @kb.add("up")
            @kb.add("down")
            @kb.add("left")
            @kb.add("right")
            @kb.add("end")
            @kb.add("tab")
            @kb.add("s-tab")
            def move(event):
                self._navigate(event.key_sequence[0].key)

            if self.kind == "checkbox":

                @kb.add(" ")
                def toggle(event):
                    if self.index < self.primary:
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
