from __future__ import annotations

import json
import time
import uuid
import sys
import shutil
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical
from textual.reactive import reactive
from textual.screen import ModalScreen, Screen
from textual.widgets import Input, Label, ListItem, ListView, Static, TextArea


DATA_DIR = Path.home() / ".today"
LEGACY_DATA_DIR = Path.home() / ".sunsama-terminal"
DATA_FILE = DATA_DIR / "data.json"


def today_str() -> str:
    return date.today().isoformat()


def tomorrow_str() -> str:
    return (date.today() + timedelta(days=1)).isoformat()


def yesterday_str() -> str:
    return (date.today() - timedelta(days=1)).isoformat()


def format_minutes(minutes: int | None) -> str:
    if minutes is None:
        return "—"
    if minutes <= 0:
        return "0m"
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"{hours}h{mins}m"
    if hours:
        return f"{hours}h"
    return f"{mins}m"


def format_elapsed(seconds: float) -> str:
    """Live timer format with seconds for immediate feedback."""
    total_secs = int(seconds)
    if total_secs < 60:
        return f"{total_secs}s"
    mins, secs = divmod(total_secs, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}h{mins:02d}m{secs:02d}s"
    return f"{mins}m{secs:02d}s"


def now_ts() -> float:
    return time.time()


def is_after_10pm() -> bool:
    return datetime.now().hour >= 22


def parse_title_and_minutes(raw: str) -> tuple[str, int | None]:
    text = raw.strip()
    if not text:
        return "", None
    parts = text.split()
    if len(parts) >= 2 and parts[-1].isdigit():
        minutes = int(parts[-1])
        title = " ".join(parts[:-1]).strip()
        if title:
            return title, minutes
    last = parts[-1].lower()
    minutes = None
    match = re.fullmatch(r"(\d+)h(\d+)m", last)
    if match:
        minutes = int(match.group(1)) * 60 + int(match.group(2))
    else:
        match = re.fullmatch(r"(\d+)h", last)
        if match:
            minutes = int(match.group(1)) * 60
        else:
            match = re.fullmatch(r"(\d+)m", last)
            if match:
                minutes = int(match.group(1))
    if minutes is not None:
        title = " ".join(parts[:-1]).strip()
        if title:
            return title, minutes
        return "", None
    if len(parts) >= 3:
        last = parts[-1].lower()
        prev = parts[-2].lower()
        if re.fullmatch(r"\d+m", last) and re.fullmatch(r"\d+h", prev):
            minutes = int(prev[:-1]) * 60 + int(last[:-1])
            title = " ".join(parts[:-2]).strip()
            if title:
                return title, minutes
    return text, None


@dataclass
class Task:
    id: str
    title: str
    planned_minutes: int | None
    date: str  # "backlog" or YYYY-MM-DD
    completed: bool
    actual_minutes: int
    subtasks: list[dict]
    note: str
    timer_running: bool
    timer_start: float | None
    created_at: str


class DataStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict = {}

    def load(self) -> None:
        if not self.path.exists() and LEGACY_DATA_DIR.exists():
            legacy_file = LEGACY_DATA_DIR / "data.json"
            if legacy_file.exists():
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                DATA_FILE.write_text(legacy_file.read_text(encoding="utf-8"), encoding="utf-8")
        if not self.path.exists():
            self.data = {
                "tasks": [],
                "archive": [],
                "reflections": [],
                "settings": {"focus_auto_enter": False, "auto_plan_on_launch": True},
            }
            self.save()
            return
        with self.path.open("r", encoding="utf-8") as handle:
            self.data = json.load(handle)
        self.data.setdefault("tasks", [])
        self.data.setdefault("archive", [])
        self.data.setdefault("reflections", [])
        settings = self.data.setdefault("settings", {})
        settings.setdefault("focus_auto_enter", False)
        settings.setdefault("auto_plan_on_launch", True)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as handle:
            json.dump(self.data, handle, indent=2)

    def tasks(self) -> list[dict]:
        return self.data["tasks"]

    def settings(self) -> dict:
        return self.data["settings"]


class TaskListItem(ListItem):
    def __init__(self, task_id: str, label: str) -> None:
        super().__init__(Static(label, markup=True))
        self.task_id = task_id


class TextPrompt(ModalScreen):
    def __init__(
        self,
        title: str,
        placeholder: str,
        callback,
        value: str = "",
        default_value: str | None = None,
        on_cancel=None,
    ) -> None:
        super().__init__()
        self.title = title
        self.placeholder = placeholder
        self.callback = callback
        self.value = value
        self.default_value = default_value
        self.on_cancel = on_cancel

    def compose(self) -> ComposeResult:
        yield Container(
            Vertical(
                Static(self.title, classes="prompt-title"),
                Input(value=self.value, placeholder=self.placeholder, id="prompt_input"),
                Static("Enter to save · Esc to cancel", classes="prompt-help"),
            ),
            classes="prompt",
        )

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value
        if self.default_value is not None and not value:
            value = self.default_value
        self.callback(value)
        self.dismiss()

    def key_escape(self) -> None:
        if self.on_cancel:
            self.on_cancel()
        self.dismiss()


class NoteScreen(ModalScreen):
    def __init__(self, task: dict, on_save) -> None:
        super().__init__()
        self.task = task
        self.on_save = on_save

    def compose(self) -> ComposeResult:
        yield Container(
            Vertical(
                Static("Notes — anything you want to remember", classes="prompt-title"),
                TextArea(self.task.get("note", ""), id="note_text"),
                Static("Ctrl+S to save · Esc to cancel", classes="prompt-help"),
            ),
            classes="note",
        )

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    def key_ctrl_s(self) -> None:
        note = self.query_one(TextArea).text
        self.on_save(note)
        self.dismiss()

    def key_escape(self) -> None:
        self.dismiss()


class ReflectionScreen(ModalScreen):
    def __init__(self, on_save, on_cancel) -> None:
        super().__init__()
        self.on_save = on_save
        self.on_cancel = on_cancel

    def compose(self) -> ComposeResult:
        yield Container(
            Vertical(
                Static("One win from today, however small?", classes="prompt-title"),
                TextArea("", id="reflection_text"),
                Static("Ctrl+S to save · Esc to skip", classes="prompt-help"),
            ),
            classes="note",
        )

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    def key_ctrl_s(self) -> None:
        note = self.query_one(TextArea).text
        self.on_save(note)
        self.dismiss()

    def key_escape(self) -> None:
        self.on_cancel()
        self.dismiss()


class SubtaskScreen(ModalScreen):
    BINDINGS = [
        Binding("a", "add_subtask", "Add"),
        Binding("x", "toggle_subtask", "Toggle"),
        Binding("d", "delete_subtask", "Delete"),
        Binding("escape", "close", "Close"),
    ]

    def __init__(self, task: dict, on_update) -> None:
        super().__init__()
        self.task = task
        self.on_update = on_update
        self.subtask_list: ListView | None = None

    def compose(self) -> ComposeResult:
        yield Container(
            Vertical(
                Static("Subtasks", classes="prompt-title"),
                ListView(id="subtask_list"),
                Static("a add step · x check off · d remove · esc done", classes="prompt-help"),
            ),
            classes="subtask",
        )

    def on_mount(self) -> None:
        self.subtask_list = self.query_one("#subtask_list", ListView)
        self.refresh_list()
        self.subtask_list.focus()

    def refresh_list(self) -> None:
        assert self.subtask_list is not None
        self.subtask_list.clear()
        for subtask in self.task.get("subtasks", []):
            status = "x" if subtask.get("completed") else " "
            label = f"[{status}] {subtask.get('title')}"
            self.subtask_list.append(ListItem(Label(label)))

    def action_add_subtask(self) -> None:
        def save(text: str) -> None:
            title = text.strip()
            if not title:
                return
            self.task.setdefault("subtasks", []).append({"title": title, "completed": False})
            self.on_update()
            self.refresh_list()

        self.app.push_screen(TextPrompt("Break it down — what's the next step?", "e.g. draft the intro", save))

    def action_toggle_subtask(self) -> None:
        if not self.task.get("subtasks"):
            return
        index = self.subtask_list.index if self.subtask_list else 0
        if index is None:
            return
        subtask = self.task["subtasks"][index]
        subtask["completed"] = not subtask.get("completed", False)
        self.on_update()
        self.refresh_list()

    def action_delete_subtask(self) -> None:
        if not self.task.get("subtasks"):
            return
        index = self.subtask_list.index if self.subtask_list else 0
        if index is None:
            return
        self.task["subtasks"].pop(index)
        self.on_update()
        self.refresh_list()

    def action_close(self) -> None:
        self.dismiss()


class HelpScreen(ModalScreen):
    def compose(self) -> ComposeResult:
        help_text = (
            "Where am I?    1 today · 2 tomorrow · 3 backlog\n"
            "Daily rituals  p plan your day · s shut down · f focus\n"
            "Do things      a add · x done · t start/stop timer · e edit\n"
            "Organize       m move · d delete · > subtasks · n note\n"
            "Move around    j/k up/down · enter details · esc back\n"
            "               ? help · q quit · o auto-focus on timer\n"
        )
        yield Container(Static(help_text, classes="help"), classes="help-wrap")

    def key_escape(self) -> None:
        self.dismiss()

    def key_question_mark(self) -> None:
        self.dismiss()


class MoveTaskScreen(ModalScreen):
    def __init__(self, task: dict, on_move) -> None:
        super().__init__()
        self.task = task
        self.on_move = on_move

    def compose(self) -> ComposeResult:
        text = "When? 1 today · 2 tomorrow · 3 backlog · 4 pick a date"
        yield Container(Static(text, classes="prompt-help"), classes="prompt")

    def key_1(self) -> None:
        self.on_move(today_str())
        self.dismiss()

    def key_2(self) -> None:
        self.on_move(tomorrow_str())
        self.dismiss()

    def key_3(self) -> None:
        self.on_move("backlog")
        self.dismiss()

    def key_4(self) -> None:
        def save(value: str) -> None:
            value = value.strip()
            try:
                date.fromisoformat(value)
            except ValueError:
                return
            self.on_move(value)

        self.app.push_screen(TextPrompt("Which date? (YYYY-MM-DD)", "2026-02-15", save))
        self.dismiss()

    def key_escape(self) -> None:
        self.dismiss()


class DetailScreen(ModalScreen):
    def __init__(self, task: dict) -> None:
        super().__init__()
        self.task = task

    def compose(self) -> ComposeResult:
        planned = format_minutes(self.task.get("planned_minutes"))
        actual = format_minutes(self.task.get("actual_minutes", 0))
        note = self.task.get("note") or "—"
        subtasks = self.task.get("subtasks", [])
        subtask_text = "\n".join(
            [f"[{'x' if s.get('completed') else ' '}] {s.get('title')}" for s in subtasks]
        )
        if not subtask_text:
            subtask_text = "—"
        body = (
            f"Title: {self.task.get('title')}\n"
            f"Planned: {planned}\n"
            f"Actual: {actual}\n"
            f"Date: {self.task.get('date')}\n"
            f"Subtasks:\n{subtask_text}\n"
            f"Note:\n{note}"
        )
        yield Container(Static(body, classes="detail"), classes="detail-wrap")

    def key_escape(self) -> None:
        self.dismiss()

    def key_enter(self) -> None:
        self.dismiss()


class PlanWizard(Screen):
    BINDINGS = [
        Binding("escape", "close", "Close"),
    ]

    def __init__(self, app_ref) -> None:
        super().__init__()
        self.app_ref = app_ref
        self.title_widget: Static | None = None

    def compose(self) -> ComposeResult:
        yield Container(
            Vertical(
                Static("", id="wizard_title"),
                Static("", id="wizard_message"),
                Static("", classes="spacer"),
                Static("", id="wizard_help"),
            ),
            classes="wizard",
        )

    def on_mount(self) -> None:
        self.title_widget = self.query_one("#wizard_title", Static)
        message = self.query_one("#wizard_message", Static)
        help_text = self.query_one("#wizard_help", Static)
        hour = datetime.now().hour
        if hour < 12:
            greeting = "Good morning."
        elif hour < 17:
            greeting = "Good afternoon."
        else:
            greeting = "Good evening."
        self.title_widget.update(greeting)
        message.update(
            "Before you open anything else —\n"
            "what are the 3 things you'll actually finish today?\n"
            "Small, specific, finishable. Not \"work on project.\"\n\n"
            "Add time estimates like: write report 30m"
        )
        help_text.update("Esc to skip planning")
        self.run_guided_setup()

    def action_close(self) -> None:
        self.app.pop_screen()
        self.app_ref.refresh_ui()

    def run_guided_setup(self) -> None:
        def ask(index: int) -> None:
            if index > 3:
                self.finish()
                return

            def finish_or_next(title_value: str) -> None:
                title, parsed_minutes = parse_title_and_minutes(title_value)
                if not title:
                    self.finish()
                    return
                self.app_ref.create_task(title, today_str(), planned_minutes=parsed_minutes)
                self.app.call_later(lambda: ask(index + 1))

            ordinals = {1: "First", 2: "Second", 3: "Third"}
            ordinal = ordinals.get(index, f"#{index}")
            self.app.push_screen(
                TextPrompt(
                    f"{ordinal} thing you'll finish today",
                    "Leave blank when done",
                    finish_or_next,
                    on_cancel=self.finish,
                )
            )

        self.app.call_later(lambda: ask(1))

    def finish(self) -> None:
        self.app_ref.store.settings()["last_plan_date"] = today_str()
        self.app_ref.store.save()
        if len(self.app.screen_stack) > 1:
            self.app.pop_screen()
        self.app_ref.refresh_ui()


class ShutdownWizard(Screen):
    BINDINGS = [
        Binding("n", "next_step", "Next"),
        Binding("escape", "close", "Close"),
        Binding("x", "complete_task", "Complete"),
        Binding("t", "move_tomorrow", "Move Tomorrow"),
        Binding("b", "move_backlog", "Move Backlog"),
        Binding("d", "delete_task", "Delete"),
    ]

    step = reactive(0)

    def __init__(self, app_ref) -> None:
        super().__init__()
        self.app_ref = app_ref
        self.list_view: ListView | None = None
        self.instructions: Static | None = None
        self.title_widget: Static | None = None

    def compose(self) -> ComposeResult:
        yield Container(
            Vertical(
                Static("", id="wizard_title"),
                Static("", id="wizard_instructions"),
                ListView(id="wizard_list"),
            ),
            classes="wizard",
        )

    def on_mount(self) -> None:
        self.list_view = self.query_one("#wizard_list", ListView)
        self.instructions = self.query_one("#wizard_instructions", Static)
        self.title_widget = self.query_one("#wizard_title", Static)
        self.refresh_step()
        self.list_view.focus()

    def refresh_step(self) -> None:
        assert self.list_view is not None
        assert self.instructions is not None
        assert self.title_widget is not None
        self.list_view.clear()

        if self.step == 0:
            self.title_widget.update("Closing out the day — here's what you finished")
            total = self.app_ref.total_actual_minutes(today_str())
            completed = self.app_ref.tasks_for_date(today_str(), completed_only=True)
            if completed:
                self.instructions.update(f"You spent {format_minutes(total)} today. Nice. · n next")
            else:
                self.instructions.update(f"Nothing completed today. Tomorrow's a new day. · n next")
            tasks = completed
        elif self.step == 1:
            self.title_widget.update("What about these? Be honest with yourself.")
            incomplete = self.app_ref.tasks_for_date(today_str(), incomplete_only=True)
            if incomplete:
                self.instructions.update("x done · t tomorrow · b backlog · d let it go · n next")
            else:
                self.instructions.update("Clean slate. · n next")
            tasks = incomplete
        else:
            self.title_widget.update("One last thing")
            self.instructions.update("Anything worth remembering about today? · Ctrl+S save · Esc skip")
            tasks = []
            self.show_reflection_editor()

        for task in tasks:
            label = self.app_ref.format_task_label(task)
            self.list_view.append(TaskListItem(task["id"], label))

        if tasks:
            self.list_view.index = 0

    def show_reflection_editor(self) -> None:
        def save(note: str) -> None:
            note = note.strip()
            if note:
                self.app_ref.store.data["reflections"].append(
                    {"date": today_str(), "note": note}
                )
                self.app_ref.store.save()
            self.finish_shutdown()

        def cancel() -> None:
            self.finish_shutdown()

        self.app.push_screen(ReflectionScreen(save, cancel))

    def finish_shutdown(self) -> None:
        self.app_ref.archive_completed_today()
        self.app.pop_screen()
        self.app_ref.refresh_ui()

    def action_next_step(self) -> None:
        if self.step >= 2:
            self.finish_shutdown()
            return
        self.step += 1
        self.refresh_step()

    def action_close(self) -> None:
        self.app.pop_screen()
        self.app_ref.refresh_ui()

    def _selected_task(self) -> dict | None:
        if not self.list_view:
            return None
        item = self.list_view.get_child_at_index(self.list_view.index or 0)
        if not isinstance(item, TaskListItem):
            return None
        return self.app_ref.find_task(item.task_id)

    def action_complete_task(self) -> None:
        if self.step != 1:
            return
        task = self._selected_task()
        if not task:
            return
        self.app_ref.complete_task(task)
        self.refresh_step()

    def action_move_tomorrow(self) -> None:
        if self.step != 1:
            return
        task = self._selected_task()
        if not task:
            return
        self.app_ref.move_task(task, tomorrow_str())
        self.refresh_step()

    def action_move_backlog(self) -> None:
        if self.step != 1:
            return
        task = self._selected_task()
        if not task:
            return
        self.app_ref.move_task(task, "backlog")
        self.refresh_step()

    def action_delete_task(self) -> None:
        if self.step != 1:
            return
        task = self._selected_task()
        if not task:
            return
        self.app_ref.delete_task(task)
        self.refresh_step()


class FocusScreen(Screen):
    BINDINGS = [
        Binding("t", "toggle_timer", "Timer", priority=True),
        Binding("x", "complete_task", "Complete", priority=True),
        Binding("n", "next_task", "Next", priority=True),
        Binding("escape", "close", "Close", priority=True),
        Binding("q", "close", "Close", priority=True),
    ]

    def __init__(self, app_ref, task_id: str | None = None) -> None:
        super().__init__()
        self.app_ref = app_ref
        self.task_id = task_id

    def compose(self) -> ComposeResult:
        yield Static("", id="focus_title", markup=True)
        yield Static("", id="focus_meta", markup=True)
        yield Static("", id="focus_help", markup=True)

    def on_mount(self) -> None:
        # Lock onto a specific task
        if not self.task_id:
            task = self.app_ref.running_task() or self.app_ref.selected_task()
            if task:
                self.task_id = task["id"]
        self.refresh_focus()
        self.set_interval(1.0, self.refresh_focus)

    def current_task(self) -> dict | None:
        if self.task_id:
            return self.app_ref.find_task(self.task_id)
        return None

    def refresh_focus(self) -> None:
        task = self.current_task()
        title_widget = self.query_one("#focus_title", Static)
        meta = self.query_one("#focus_meta", Static)
        help_widget = self.query_one("#focus_help", Static)
        if not task:
            title_widget.update("Nothing to focus on")
            meta.update("Press [bold]esc[/] to go back and pick a task.")
            help_widget.update("")
            return
        # Title
        title_widget.update(f"[bold]{task['title']}[/]")
        # Timer display
        if task.get("timer_running"):
            elapsed = self.app_ref._live_elapsed(task)
            meta.update(f"[bold cyan]{elapsed}[/]")
            help_widget.update("[bold]t[/] pause  [bold]x[/] done  [bold]n[/] skip to next  [bold]esc[/] back")
        else:
            actual = self.app_ref.actual_minutes(task)
            if actual > 0:
                meta.update(f"[dim]{format_minutes(actual)} spent · paused[/]")
            else:
                meta.update("[dim]ready[/]")
            help_widget.update("[bold]t[/] start  [bold]x[/] done  [bold]n[/] skip to next  [bold]esc[/] back")

    def action_toggle_timer(self) -> None:
        task = self.current_task()
        if not task:
            return
        self.app_ref.toggle_timer(task)
        self.refresh_focus()

    def action_complete_task(self) -> None:
        task = self.current_task()
        if not task:
            return
        self.app_ref.complete_task(task)
        # Move to next incomplete task or close
        next_task = self._next_incomplete()
        if next_task:
            self.task_id = next_task["id"]
            self.refresh_focus()
        else:
            self.app.pop_screen()
            self.app_ref.refresh_ui()

    def action_next_task(self) -> None:
        task = self.current_task()
        if task and task.get("timer_running"):
            self.app_ref.stop_timer(task)
        next_task = self._next_incomplete()
        if next_task:
            self.task_id = next_task["id"]
            self.refresh_focus()

    def _next_incomplete(self) -> dict | None:
        tasks = self.app_ref.tasks_for_date(today_str(), incomplete_only=True)
        for t in tasks:
            if t["id"] != self.task_id:
                return t
        return None

    def action_close(self) -> None:
        self.app.pop_screen()
        self.app_ref.refresh_ui()


class SunsamaApp(App):
    CSS = """
    Screen {
        background: #111318;
        color: #e0e0e0;
        layout: vertical;
    }

    #header {
        padding: 1 2;
        background: #1a1d24;
        color: #c8d0e0;
        text-style: bold;
        dock: top;
        height: auto;
    }

    #footer {
        padding: 1 2;
        background: #1a1d24;
        color: #6b7280;
        dock: bottom;
        height: auto;
    }

    ListView {
        height: 1fr;
        padding: 0 1;
        background: #111318;
    }

    ListView > ListItem {
        padding: 0 1;
        height: auto;
        background: #15171e;
        color: #c8d0e0;
        margin: 0 0 0 0;
    }

    ListView > ListItem.-highlight {
        background: #1e2a3a;
    }

    .prompt, .note, .subtask, .help-wrap, .detail-wrap, .focus {
        padding: 1 2;
        background: #1a1d24;
        border: round #3a3d44;
    }
    .wizard {
        padding: 2 3;
        background: #1a1d24;
    }
    .prompt-title, #wizard_title {
        text-style: bold;
        color: #e0e0e0;
        padding-bottom: 1;
    }
    .prompt-help, #wizard_instructions, #wizard_help {
        color: #6b7280;
        padding-top: 1;
    }
    #focus_title {
        padding: 3 3 1 3;
        text-style: bold;
        color: #e0e0e0;
        content-align: center middle;
        text-align: center;
        width: 1fr;
    }
    #focus_meta {
        padding: 1 3;
        color: #6b7280;
        content-align: center middle;
        text-align: center;
        height: 1fr;
        width: 1fr;
    }
    #focus_help {
        dock: bottom;
        padding: 1 3;
        background: #1a1d24;
        color: #6b7280;
        text-align: center;
    }
    .spacer { height: 1fr; }
    .help { color: #c8d0e0; }

    #prompt_input {
        border: tall #3a3d44;
        background: #111318;
        color: #e0e0e0;
    }
    #prompt_input:focus {
        border: tall #5b8dd9;
    }

    TextArea {
        background: #111318;
        border: tall #3a3d44;
    }
    TextArea:focus {
        border: tall #5b8dd9;
    }

    #focus_meta {
        color: #6b7280;
        padding: 0 0 1 0;
    }
    """

    BINDINGS = [
        Binding("1", "view_today", "Today"),
        Binding("2", "view_tomorrow", "Tomorrow"),
        Binding("3", "view_backlog", "Backlog"),
        Binding("f", "focus_mode", "Focus"),
        Binding("p", "plan_day", "Plan"),
        Binding("s", "shutdown_day", "Shutdown"),
        Binding("a", "add_task", "Add", priority=True),
        Binding("x", "complete_task", "Complete", priority=True),
        Binding("t", "toggle_timer", "Timer", priority=True),
        Binding("m", "move_task", "Move", priority=True),
        Binding("e", "edit_task", "Edit", priority=True),
        Binding("d", "delete_task", "Delete", priority=True),
        Binding("greater_than", "subtasks", "Subtasks"),
        Binding("n", "note", "Note"),
        Binding("j", "down", "Down"),
        Binding("k", "up", "Up"),
        Binding("enter", "detail", "Detail"),
        Binding("escape", "back", "Back"),
        Binding("question_mark", "help", "Help"),
        Binding("q", "quit", "Quit"),
        Binding("o", "toggle_auto_focus", "Toggle auto-focus"),
    ]

    current_view = reactive("today")

    def __init__(self) -> None:
        super().__init__()
        self.store = DataStore(DATA_FILE)
        self.store.load()
        self.header: Static | None = None
        self.footer: Static | None = None
        self.task_list: ListView | None = None
        self.selected_task_id: str | None = None
        self._ensure_single_running_timer()

    def compose(self) -> ComposeResult:
        yield Static("", id="header", markup=True)
        yield ListView(id="task_list")
        yield Static("", id="footer", markup=True)

    def on_mount(self) -> None:
        self.header = self.query_one("#header", Static)
        self.footer = self.query_one("#footer", Static)
        self.task_list = self.query_one("#task_list", ListView)
        self.refresh_ui()
        self.set_interval(1.0, self._tick)
        self.task_list.focus()
        self.maybe_autostart_plan()

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if event.list_view.id != "task_list":
            return
        if isinstance(event.item, TaskListItem):
            self.selected_task_id = event.item.task_id

    def _ensure_single_running_timer(self) -> None:
        running = [t for t in self.store.tasks() if t.get("timer_running")]
        if len(running) <= 1:
            return
        running.sort(key=lambda t: t.get("timer_start") or 0, reverse=True)
        keep = running[0]["id"]
        for task in running[1:]:
            if task["id"] != keep:
                task["timer_running"] = False
                task["timer_start"] = None
        self.store.save()

    def refresh_ui(self, list_changed: bool = True) -> None:
        self.update_header()
        if list_changed:
            self.update_list()
        self.update_footer()

    def _tick(self) -> None:
        self.update_header()
        self.update_footer()
        if self.running_task():
            self.update_list()

    def update_header(self) -> None:
        if not self.header:
            return
        running = self.running_task()
        late = " · It's late. Shut down and go to bed." if is_after_10pm() else ""

        if self.current_view == "today":
            tasks = self.current_tasks()
            completed = len([t for t in tasks if t.get("completed")])
            total = len(tasks)
            if running:
                elapsed = self._live_elapsed(running)
                self.header.update(f"Working on: {running['title']}  ({elapsed}){late}")
            elif total == 0:
                self.header.update(f"Today · {today_str()}{late}")
            elif completed == total:
                self.header.update(f"All done for today.{late}")
            else:
                next_task = next((t for t in tasks if not t.get("completed")), None)
                if next_task:
                    self.header.update(f"Next up: {next_task['title']}  — press t to start{late}")
                else:
                    self.header.update(f"Today · {today_str()}{late}")
        elif self.current_view == "tomorrow":
            self.header.update(f"Tomorrow · {tomorrow_str()}")
        else:
            self.header.update("Backlog")

    def update_footer(self) -> None:
        if not self.footer:
            return
        tasks = self.current_tasks()
        if not tasks:
            self.footer.update("Nothing here yet. [bold]p[/] plan your day  [bold]a[/] add a task  [bold]?[/] help")
            return
        running = self.running_task()
        completed = len([t for t in tasks if t.get("completed")])
        total = len(tasks)

        if running:
            keys = "[bold]t[/] pause  [bold]x[/] done  [bold]f[/] focus  [bold]s[/] shut down"
        else:
            keys = "[bold]t[/] start  [bold]x[/] done  [bold]a[/] add  [bold]s[/] shut down  [bold]?[/] help"

        if completed == total and total > 0:
            status = f"All {total} done. Nice work."
        else:
            remaining = total - completed
            actual = sum(self.actual_minutes(t) for t in tasks)
            parts = [f"{remaining} left"]
            if actual > 0:
                parts.append(f"{format_minutes(actual)} spent")
            status = " · ".join(parts)

        self.footer.update(f"{status}  │  {keys}")

    def update_list(self) -> None:
        if not self.task_list:
            return
        tasks = self.current_tasks()
        self.task_list.clear()
        for task in tasks:
            label = self.format_task_label(task)
            self.task_list.append(TaskListItem(task["id"], label))
        self.restore_selection(tasks)

    def restore_selection(self, tasks: list[dict]) -> None:
        if not self.task_list or not tasks:
            return
        if self.selected_task_id:
            for index, task in enumerate(tasks):
                if task["id"] == self.selected_task_id:
                    self.task_list.index = index
                    return
        self.task_list.index = 0

    def current_tasks(self) -> list[dict]:
        if self.current_view == "today":
            return self.tasks_for_date(today_str())
        if self.current_view == "tomorrow":
            return self.tasks_for_date(tomorrow_str())
        if self.current_view == "backlog":
            return self.tasks_backlog()
        return []

    def tasks_for_date(self, date_str: str, completed_only: bool = False, incomplete_only: bool = False) -> list[dict]:
        tasks = [t for t in self.store.tasks() if t.get("date") == date_str]
        if completed_only:
            tasks = [t for t in tasks if t.get("completed")]
        if incomplete_only:
            tasks = [t for t in tasks if not t.get("completed")]
        return tasks

    def tasks_backlog(self) -> list[dict]:
        return [t for t in self.store.tasks() if t.get("date") == "backlog"]

    def find_task(self, task_id: str) -> dict | None:
        for task in self.store.tasks():
            if task["id"] == task_id:
                return task
        return None

    def selected_task(self) -> dict | None:
        if self.task_list and self.task_list.index is not None:
            try:
                item = self.task_list.get_child_at_index(self.task_list.index)
                if isinstance(item, TaskListItem):
                    self.selected_task_id = item.task_id
                    return self.find_task(item.task_id)
            except (IndexError, Exception):
                pass
        if self.selected_task_id:
            return self.find_task(self.selected_task_id)
        tasks = self.current_tasks()
        if tasks:
            self.selected_task_id = tasks[0]["id"]
            return tasks[0]
        return None

    def running_task(self) -> dict | None:
        for task in self.store.tasks():
            if task.get("timer_running"):
                return task
        return None

    def actual_minutes(self, task: dict) -> int:
        actual = task.get("actual_minutes", 0)
        if task.get("timer_running") and task.get("timer_start"):
            elapsed = now_ts() - task["timer_start"]
            actual += int(round(elapsed / 60))
        return actual

    def _live_elapsed(self, task: dict) -> str:
        """Format with seconds for a running timer."""
        base_secs = task.get("actual_minutes", 0) * 60
        if task.get("timer_running") and task.get("timer_start"):
            base_secs += now_ts() - task["timer_start"]
        return format_elapsed(base_secs)

    def format_task_label(self, task: dict) -> str:
        if task.get("completed"):
            return f"  [dim green]done[/]  [dim strike]{task['title']}[/]"
        actual_mins = self.actual_minutes(task)
        time_parts = []
        if task.get("timer_running"):
            elapsed = self._live_elapsed(task)
            time_parts.append(f"[bold cyan]{elapsed}[/]")
        elif actual_mins > 0:
            time_parts.append(f"[dim]{format_minutes(actual_mins)}[/]")
        if task.get("planned_minutes"):
            time_parts.append(f"[dim]{format_minutes(task['planned_minutes'])}[/]")
        time_str = f"  [dim]({'/'.join(time_parts)})[/]" if time_parts else ""
        if task.get("timer_running"):
            return f"  [bold cyan]>[/]  [bold]{task['title']}[/]{time_str}"
        return f"  [dim]·[/]  {task['title']}{time_str}"

    def add_task_flow(self, default_date: str, on_complete=None) -> None:
        def set_title(title: str) -> None:
            parsed_title, parsed_minutes = parse_title_and_minutes(title)
            if not parsed_title:
                return
            task = self.create_task(parsed_title, default_date, planned_minutes=parsed_minutes)
            self.store.save()
            if on_complete:
                on_complete()
            self.refresh_ui()

        self.push_screen(TextPrompt("What needs to get done?", "e.g. finish report 30m", set_title))

    def edit_task_flow(self, task: dict) -> None:
        def set_title(title: str) -> None:
            title = title.strip()
            if title:
                task["title"] = title

            def set_planned(value: str) -> None:
                value = value.strip()
                if not value:
                    task["planned_minutes"] = None
                else:
                    try:
                        task["planned_minutes"] = int(value)
                    except ValueError:
                        pass
                self.store.save()
                self.refresh_ui()

            current = "" if task.get("planned_minutes") is None else str(task.get("planned_minutes"))
            self.push_screen(TextPrompt("How long should this take? (minutes)", "30", set_planned, value=current))

        self.push_screen(TextPrompt("Update the task", "Task title", set_title, value=task["title"]))

    def create_task(self, title: str, date_str: str, planned_minutes: int | None = None) -> dict:
        task = {
            "id": str(uuid.uuid4()),
            "title": title,
            "planned_minutes": planned_minutes,
            "date": date_str,
            "completed": False,
            "actual_minutes": 0,
            "subtasks": [],
            "note": "",
            "timer_running": False,
            "timer_start": None,
            "created_at": datetime.now().isoformat(),
        }
        self.store.tasks().append(task)
        return task

    def toggle_timer(self, task: dict) -> None:
        if task.get("timer_running"):
            self.stop_timer(task)
            return
        running = self.running_task()
        if running and running["id"] != task["id"]:
            self.stop_timer(running)
        task["timer_running"] = True
        task["timer_start"] = now_ts()
        self.store.save()
        if self.store.settings().get("focus_auto_enter"):
            self.push_screen(FocusScreen(self))

    def stop_timer(self, task: dict) -> None:
        if task.get("timer_running") and task.get("timer_start"):
            elapsed = now_ts() - task["timer_start"]
            task["actual_minutes"] += int(round(elapsed / 60))
        task["timer_running"] = False
        task["timer_start"] = None
        self.store.save()

    def complete_task(self, task: dict) -> None:
        if task.get("timer_running"):
            self.stop_timer(task)
        task["completed"] = True
        self.store.save()
        self.refresh_ui()

    def move_task(self, task: dict, dest: str) -> None:
        task["date"] = dest
        self.store.save()
        self.refresh_ui()

    def delete_task(self, task: dict) -> None:
        self.store.tasks().remove(task)
        self.store.save()
        self.refresh_ui()

    def total_planned_minutes(self, date_str: str) -> int:
        return sum((t.get("planned_minutes") or 0) for t in self.tasks_for_date(date_str))

    def total_actual_minutes(self, date_str: str) -> int:
        return sum(self.actual_minutes(t) for t in self.tasks_for_date(date_str))

    def archive_completed_today(self) -> None:
        today = today_str()
        completed = [t for t in self.tasks_for_date(today) if t.get("completed")]
        if completed:
            self.store.data["archive"].extend(completed)
        self.store.data["tasks"] = [t for t in self.store.tasks() if not (t.get("date") == today and t.get("completed"))]
        self.store.save()

    def focus_task(self) -> dict | None:
        return self.running_task() or self.selected_task()

    def action_view_today(self) -> None:
        self.current_view = "today"
        self.refresh_ui()

    def action_view_tomorrow(self) -> None:
        self.current_view = "tomorrow"
        self.refresh_ui()

    def action_view_backlog(self) -> None:
        self.current_view = "backlog"
        self.refresh_ui()

    def action_focus_mode(self) -> None:
        self.push_screen(FocusScreen(self))

    def action_plan_day(self) -> None:
        self.push_screen(PlanWizard(self))

    def action_shutdown_day(self) -> None:
        self.push_screen(ShutdownWizard(self))

    def action_add_task(self) -> None:
        default_date = today_str()
        if self.current_view == "tomorrow":
            default_date = tomorrow_str()
        if self.current_view == "backlog":
            default_date = "backlog"
        self.add_task_flow(default_date)

    def action_complete_task(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.complete_task(task)

    def action_toggle_timer(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.toggle_timer(task)
        self.refresh_ui()

    def action_move_task(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.push_screen(MoveTaskScreen(task, lambda dest: self.move_task(task, dest)))

    def action_edit_task(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.edit_task_flow(task)

    def action_delete_task(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.delete_task(task)

    def action_subtasks(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.push_screen(SubtaskScreen(task, lambda: self.store.save()))

    def action_note(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.push_screen(NoteScreen(task, lambda note: self._save_note(task, note)))

    def _save_note(self, task: dict, note: str) -> None:
        task["note"] = note
        self.store.save()
        self.refresh_ui()

    def action_detail(self) -> None:
        task = self.selected_task()
        if not task:
            return
        self.push_screen(DetailScreen(task))

    def action_back(self) -> None:
        if len(self.screen_stack) > 1:
            self.pop_screen()

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_toggle_auto_focus(self) -> None:
        settings = self.store.settings()
        settings["focus_auto_enter"] = not settings.get("focus_auto_enter", False)
        self.store.save()
        self.refresh_ui()

    def maybe_autostart_plan(self) -> None:
        settings = self.store.settings()
        if not settings.get("auto_plan_on_launch", True):
            return
        if self.tasks_for_date(today_str()):
            return
        self.call_later(lambda: self.push_screen(PlanWizard(self)))

    def action_down(self) -> None:
        if not self.task_list or not self.task_list.children:
            return
        index = self.task_list.index or 0
        self.task_list.index = min(index + 1, len(self.task_list.children) - 1)

    def action_up(self) -> None:
        if not self.task_list or not self.task_list.children:
            return
        index = self.task_list.index or 0
        self.task_list.index = max(index - 1, 0)


def main() -> None:
    args = [arg for arg in sys.argv[1:] if arg]
    if args and args[0] in {"--reset", "reset"}:
        force = "--yes" in args or "-y" in args
        if not force:
            print("This will delete all today data. Continue? (y/n): ", end="")
            choice = sys.stdin.readline().strip().lower()
            if choice not in {"y", "yes"}:
                print("Cancelled.")
                return
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        shutil.rmtree(LEGACY_DATA_DIR, ignore_errors=True)
        print("Reset complete.")
        return
    SunsamaApp().run()


if __name__ == "__main__":
    main()
