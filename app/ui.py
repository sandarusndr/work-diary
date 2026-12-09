"""GTK 3 user interface for Work Diary (PyGObject, pre-installed on Ubuntu Desktop).

Tabs: Today | Upcoming | To-Do | Ongoing | Daily Habits
"""

import os
import sys
from datetime import date, datetime, timedelta

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

import db as dbmod  # noqa: E402
import notifier  # noqa: E402

APP_ID = "org.local.WorkDiary"
AUTOSAVE_DELAY_MS = 1000
REMINDER_POLL_SECONDS = 30

CSS = b"""
.section-title { font-weight: bold; font-size: 110%; }
.overdue { color: #c0392b; }
.muted { opacity: 0.6; }
"""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def esc(text):
    return GLib.markup_escape_text(text)


def clear(container):
    for child in container.get_children():
        container.remove(child)


def relative_day(day, today):
    delta = (day - today).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Tomorrow"
    if delta == -1:
        return "Yesterday"
    if delta > 0:
        return "in %d days" % delta
    return "%d days ago" % -delta


def section_title(text):
    label = Gtk.Label(label=text, xalign=0)
    label.get_style_context().add_class("section-title")
    return label


def scrolled(child, hscroll=False):
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.AUTOMATIC if hscroll else Gtk.PolicyType.NEVER,
                  Gtk.PolicyType.AUTOMATIC)
    sw.set_hexpand(True)
    sw.set_vexpand(True)
    sw.add(child)
    return sw


def framed(child):
    frame = Gtk.Frame()
    frame.add(child)
    return frame


def new_listbox(placeholder):
    listbox = Gtk.ListBox()
    listbox.set_selection_mode(Gtk.SelectionMode.NONE)
    ph = Gtk.Label(label=placeholder)
    ph.get_style_context().add_class("muted")
    ph.set_margin_top(12)
    ph.set_margin_bottom(12)
    ph.show()
    listbox.set_placeholder(ph)
    listbox.placeholder_label = ph
    return listbox


def new_page():
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_border_width(10)
    return box


# --------------------------------------------------------------------------
# Calendar popover button
# --------------------------------------------------------------------------
class DatePickerButton(Gtk.MenuButton):
    """A button that opens a calendar popover.  Calls on_pick(date) when the
    user double-clicks a day or presses 'Use this date'."""

    def __init__(self, on_pick, label="Pick date..."):
        super().__init__()
        self._on_pick = on_pick
        self.set_label(label)
        self._cal = Gtk.Calendar()
        self._cal.connect("day-selected-double-click", self._apply)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(8)
        box.pack_start(self._cal, False, False, 0)
        go = Gtk.Button(label="Use this date")
        go.connect("clicked", self._apply)
        box.pack_start(go, False, False, 0)
        box.show_all()

        self._popover = Gtk.Popover()
        self._popover.add(box)
        self.set_popover(self._popover)

    def set_date(self, day):
        self._cal.select_month(day.month - 1, day.year)  # GTK months are 0-based
        self._cal.select_day(day.day)

    def get_date(self):
        year, month0, day = self._cal.get_date()
        return date(year, month0 + 1, day)

    def _apply(self, *_args):
        self._popover.popdown()
        self._on_pick(self.get_date())


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------
class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, store):
        super().__init__(application=app, title="Work Diary")
        self.store = store
        self.today = date.today()
        self.view_date = self.today
        self._upcoming_date = self.today + timedelta(days=1)

        self._note_date = None
        self._note_dirty = False
        self._loading_note = False
        self._save_source = None

        self.set_default_size(1120, 720)
        self._build_header()

        self.notebook = Gtk.Notebook()
        self.add(self.notebook)
        self._build_today_tab()
        self._build_upcoming_tab()
        self._build_todo_tab()
        self._build_ongoing_tab()
        self._build_habits_tab()
        self.show_all()

        self.goto_date(self.today)
        self.refresh_all()

        # Real-time clock (display) + clock/reminder check (spec: every 30 s).
        self._tick_clock()
        GLib.timeout_add_seconds(1, self._tick_clock)
        GLib.timeout_add_seconds(REMINDER_POLL_SECONDS, self._check_clock_and_reminders)
        GLib.timeout_add_seconds(2, self._first_check)

        self.connect("delete-event", self._on_delete)

    # ---- generic helpers --------------------------------------------------
    def _later(self, func):
        """Run func on the next idle tick (never rebuild widgets inside their
        own signal handler)."""
        def runner():
            func()
            return False
        GLib.idle_add(runner)

    def _error(self, message):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK, text=message,
        )
        dialog.run()
        dialog.destroy()

    def _confirm(self, message):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO, text=message,
        )
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.YES

    def _fill(self, listbox, rows):
        clear(listbox)
        for row in rows:
            listbox.add(row)
        listbox.show_all()

    def _read_time(self, time_entry):
        """Returns (ok, 'HH:MM' | None)."""
        if time_entry is None:
            return True, None
        try:
            return True, dbmod.normalize_time(time_entry.get_text())
        except ValueError as exc:
            self._error(str(exc))
            return False, None

    def _add_bar(self, placeholder, on_add, with_time=False, button_label="Add"):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        entry = Gtk.Entry()
        entry.set_placeholder_text(placeholder)
        entry.set_hexpand(True)
        box.pack_start(entry, True, True, 0)

        time_entry = None
        if with_time:
            time_entry = Gtk.Entry()
            time_entry.set_placeholder_text("HH:MM")
            time_entry.set_width_chars(6)
            time_entry.set_max_length(5)
            time_entry.set_tooltip_text("Optional reminder time, 24-hour HH:MM")
            box.pack_start(time_entry, False, False, 0)

        button = Gtk.Button(label=button_label)
        box.pack_start(button, False, False, 0)

        def handler(*_args):
            on_add(entry, time_entry)

        entry.connect("activate", handler)
        button.connect("clicked", handler)
        if time_entry is not None:
            time_entry.connect("activate", handler)
        return box, entry, time_entry

    def _task_row(self, task, extra="", actions=(), overdue=False):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_border_width(6)

        check = Gtk.CheckButton()
        check.set_active(task["status"] == "done")
        check.set_tooltip_text("Mark as done")
        check.connect("toggled", self._on_task_check, task["id"])

        title = esc(task["title"])
        if task["status"] in ("done", "missed"):
            title = "<s>%s</s>" % title
        if task["status"] == "missed":
            title += "  <i>(missed)</i>"
        prefix = "<b>%s</b>  " % esc(task["reminder_time"]) if task.get("reminder_time") else ""
        meta = "\n<small>%s</small>" % esc(extra) if extra else ""

        label = Gtk.Label(xalign=0)
        label.set_markup(prefix + title + meta)
        label.set_line_wrap(True)
        label.set_hexpand(True)
        ctx = label.get_style_context()
        if task["status"] != "pending":
            ctx.add_class("muted")
        if overdue:
            ctx.add_class("overdue")

        box.pack_start(check, False, False, 0)
        box.pack_start(label, True, True, 0)
        for text, callback in actions:
            button = Gtk.Button(label=text)
            button.connect("clicked", lambda _b, cb=callback, tid=task["id"]: cb(tid))
            box.pack_start(button, False, False, 0)
        row.add(box)
        return row

    # ---- header / clock ---------------------------------------------------
    def _build_header(self):
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_title("Work Diary")
        self.clock_label = Gtk.Label()
        header.pack_end(self.clock_label)
        self.set_titlebar(header)

    def _tick_clock(self):
        self.clock_label.set_text(datetime.now().strftime("%a %d %b %Y   %H:%M:%S"))
        return True

    def _first_check(self):
        self._check_clock_and_reminders()
        return False

    def _check_clock_and_reminders(self):
        try:
            now = datetime.now()
            if now.date() != self.today:  # midnight passed while the app was open
                was_on_today = self.view_date == self.today
                self.today = now.date()
                self.store.rollover(self.today)
                if self._upcoming_date <= self.today:
                    self._upcoming_date = self.today + timedelta(days=1)
                    self.upcoming_picker.set_label(self._upcoming_date.isoformat())
                if was_on_today:
                    self.goto_date(self.today)
                self.refresh_all()
            notifier.check_reminders(self.store, now, app=self.get_application())
        except Exception as exc:  # noqa: BLE001 - keep the timer alive
            print("work-diary: clock check failed: %s" % exc, file=sys.stderr)
        return True

    # ---- TODAY tab ----------------------------------------------------------
    def _build_today_tab(self):
        page = new_page()

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        prev_btn = Gtk.Button(label="◀ Previous day")
        prev_btn.connect("clicked", lambda *_: self.goto_date(self.view_date - timedelta(days=1)))
        today_btn = Gtk.Button(label="Today")
        today_btn.connect("clicked", lambda *_: self.goto_date(self.today))
        next_btn = Gtk.Button(label="Next day ▶")
        next_btn.connect("clicked", lambda *_: self.goto_date(self.view_date + timedelta(days=1)))
        self.day_picker = DatePickerButton(self.goto_date, label="Calendar...")
        self.day_picker.set_tooltip_text("Jump to any past or future date")
        self.day_label = Gtk.Label(xalign=0)
        self.day_label.set_hexpand(True)
        self.day_label.set_margin_start(12)
        for widget in (prev_btn, today_btn, next_btn, self.day_picker):
            nav.pack_start(widget, False, False, 0)
        nav.pack_start(self.day_label, True, True, 0)
        page.pack_start(nav, False, False, 0)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left.set_border_width(4)
        left.pack_start(section_title("Tasks for this day"), False, False, 0)
        self.day_tasks_list = new_listbox("No tasks for this day.")
        left.pack_start(framed(self.day_tasks_list), False, False, 0)
        add_bar, self.day_entry, self.day_time = self._add_bar(
            "Add a task for this day...", self._on_add_day_task, with_time=True)
        left.pack_start(add_bar, False, False, 0)

        left.pack_start(section_title("Ongoing tasks"), False, False, 6)
        self.day_ongoing_list = new_listbox("No ongoing tasks.")
        left.pack_start(framed(self.day_ongoing_list), False, False, 0)

        left.pack_start(section_title("Daily habits"), False, False, 6)
        self.day_habits_list = new_listbox("No daily habits yet — add some in the Daily Habits tab.")
        left.pack_start(framed(self.day_habits_list), False, False, 0)

        paned.pack1(scrolled(left), True, False)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right.set_border_width(4)
        right.pack_start(section_title("Daily notes (plain text / Markdown, auto-saved)"), False, False, 0)
        self.note_view = Gtk.TextView()
        self.note_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.note_view.set_monospace(True)
        self.note_view.set_left_margin(8)
        self.note_view.set_right_margin(8)
        self.note_view.set_top_margin(6)
        self.note_view.set_bottom_margin(6)
        self.note_buffer = self.note_view.get_buffer()
        self.note_buffer.connect("changed", self._on_note_changed)
        sw = scrolled(self.note_view)
        sw.set_shadow_type(Gtk.ShadowType.IN)
        right.pack_start(sw, True, True, 0)
        self.note_status = Gtk.Label(xalign=0)
        self.note_status.get_style_context().add_class("muted")
        right.pack_start(self.note_status, False, False, 0)
        paned.pack2(right, True, False)
        paned.set_position(520)

        page.pack_start(paned, True, True, 0)
        self.notebook.append_page(page, Gtk.Label(label="Today"))

    def goto_date(self, day):
        self._flush_note()
        self.view_date = day
        self.day_picker.set_date(day)
        self._load_note()
        self.refresh_day()

    def refresh_day(self):
        day = self.view_date
        iso, today_iso = day.isoformat(), self.today.isoformat()

        self.day_label.set_markup(
            "<span size='x-large' weight='bold'>%s</span>   <span alpha='60%%'>(%s)</span>"
            % (esc(day.strftime("%A, %d %B %Y")), relative_day(day, self.today))
        )

        # Scheduled tasks for the day (+ overdue ones when viewing today).
        rows = []
        for task in self.store.tasks_for_day(iso, today_iso):
            overdue = task["due_date"] < iso
            extra = "Overdue — was due %s" % task["due_date"] if overdue else ""
            if task["status"] == "pending":
                actions = [("Missed", self._act_missed)]
            elif task["status"] == "missed":
                actions = [("Reopen", self._act_reopen)]
            else:
                actions = []
            actions.append(("Delete", self._act_delete))
            rows.append(self._task_row(task, extra, actions, overdue=overdue))
        self._fill(self.day_tasks_list, rows)

        # Ongoing tasks stay visible every day until completed.
        rows = []
        for task in self.store.ongoing_tasks():
            started = date.fromisoformat(task["created_at"][:10])
            extra = "Started %s" % started.isoformat()
            rows.append(self._task_row(task, extra))
        self._fill(self.day_ongoing_list, rows)

        # Daily habits: tri-state per day.
        if day > self.today:
            self.day_habits_list.placeholder_label.set_text("Habits appear when the day arrives.")
            self._fill(self.day_habits_list, [])
        else:
            self.day_habits_list.placeholder_label.set_text(
                "No daily habits yet — add some in the Daily Habits tab.")
            self.store.ensure_logs(iso)
            self._fill(self.day_habits_list,
                       [self._habit_row(log) for log in self.store.logs_for_date(iso)])

    def _habit_row(self, log):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_border_width(6)

        prefix = "<b>%s</b>  " % esc(log["reminder_time"]) if log["reminder_time"] else ""
        label = Gtk.Label(xalign=0)
        label.set_markup(prefix + esc(log["title"]))
        label.set_line_wrap(True)
        label.set_hexpand(True)
        box.pack_start(label, True, True, 0)

        segmented = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        segmented.get_style_context().add_class("linked")
        group = None
        for status, text in (("pending", "[ ] Pending"),
                             ("done", "[x] Done"),
                             ("didnt_do", "[-] Didn't do")):
            button = Gtk.RadioButton.new_with_label_from_widget(group, text)
            button.set_mode(False)  # draw as a toggle button
            if group is None:
                group = button
            if log["status"] == status:
                button.set_active(True)
            button.connect("toggled", self._on_habit_toggled, log["id"], status)
            segmented.pack_start(button, False, False, 0)
        box.pack_start(segmented, False, False, 0)
        row.add(box)
        return row

    # ---- notes (auto-save) ----------------------------------------------------
    def _load_note(self):
        iso = self.view_date.isoformat()
        self._loading_note = True
        try:
            self.note_buffer.set_text(self.store.read_note(iso))
            self.note_buffer.place_cursor(self.note_buffer.get_start_iter())
        finally:
            self._loading_note = False
        self._note_date = iso
        self._note_dirty = False
        self.note_status.set_text("Notes file: %s" % self.store.note_path(iso))

    def _on_note_changed(self, _buffer):
        if self._loading_note or self._note_date is None:
            return
        self._note_dirty = True
        self.note_status.set_text("Unsaved changes...")
        if self._save_source is not None:
            GLib.source_remove(self._save_source)
        self._save_source = GLib.timeout_add(AUTOSAVE_DELAY_MS, self._autosave_fire)

    def _autosave_fire(self):
        self._save_source = None
        self._flush_note()
        return False

    def _flush_note(self):
        if self._save_source is not None:
            GLib.source_remove(self._save_source)
            self._save_source = None
        if not self._note_dirty or self._note_date is None:
            return
        start, end = self.note_buffer.get_bounds()
        text = self.note_buffer.get_text(start, end, True)
        try:
            self.store.write_note(self._note_date, text)
        except OSError as exc:
            self.note_status.set_text("Could not save note: %s" % exc)
            return
        self._note_dirty = False
        self.note_status.set_text("Saved at %s" % datetime.now().strftime("%H:%M:%S"))

    def _on_delete(self, _window, _event):
        self._flush_note()
        return False

    def shutdown(self):
        self._flush_note()

    # ---- UPCOMING tab -----------------------------------------------------------
    def _build_upcoming_tab(self):
        page = new_page()
        page.pack_start(section_title("Schedule a task for a future date"), False, False, 0)
        bar, self.up_entry, self.up_time = self._add_bar(
            "Task title...", self._on_add_upcoming, with_time=True, button_label="Schedule")
        self.upcoming_picker = DatePickerButton(self._on_upcoming_date, label=self._upcoming_date.isoformat())
        self.upcoming_picker.set_tooltip_text("Choose the date the task should appear")
        self.upcoming_picker.set_date(self._upcoming_date)
        bar.pack_start(self.upcoming_picker, False, False, 0)
        bar.reorder_child(self.upcoming_picker, 1)
        page.pack_start(bar, False, False, 0)
        self.up_status = Gtk.Label(xalign=0)
        self.up_status.get_style_context().add_class("muted")
        page.pack_start(self.up_status, False, False, 0)

        page.pack_start(section_title("Upcoming (chronological)"), False, False, 0)
        self.upcoming_list = new_listbox("Nothing scheduled. Pick a date above and add a task.")
        page.pack_start(scrolled(framed(self.upcoming_list)), True, True, 0)
        self.notebook.append_page(page, Gtk.Label(label="Upcoming"))

    def _on_upcoming_date(self, day):
        self._upcoming_date = day
        self.upcoming_picker.set_label(day.isoformat())

    def refresh_upcoming(self):
        rows = []
        current = None
        for task in self.store.upcoming_tasks(self.today.isoformat()):
            if task["due_date"] != current:
                current = task["due_date"]
                day = date.fromisoformat(current)
                header = Gtk.ListBoxRow()
                header.set_selectable(False)
                header.set_activatable(False)
                label = Gtk.Label(xalign=0)
                label.set_markup("<b>%s</b>  <small>(%s)</small>" % (
                    esc(day.strftime("%a %d %b %Y")), relative_day(day, self.today)))
                label.set_margin_top(6)
                label.set_margin_bottom(6)
                label.set_margin_start(6)
                header.add(label)
                rows.append(header)
            rows.append(self._task_row(task, "", [
                ("Move to today", self._act_to_today), ("Delete", self._act_delete)]))
        self._fill(self.upcoming_list, rows)

    # ---- TO-DO tab --------------------------------------------------------------
    def _build_todo_tab(self):
        page = new_page()
        page.pack_start(section_title("General to-do list (no date)"), False, False, 0)
        bar, self.todo_entry, _ = self._add_bar("Add a to-do...", self._on_add_todo)
        clear_btn = Gtk.Button(label="Clear completed")
        clear_btn.connect("clicked", self._on_clear_todos)
        bar.pack_start(clear_btn, False, False, 0)
        page.pack_start(bar, False, False, 0)
        self.todo_list = new_listbox("Your backlog is empty.")
        page.pack_start(scrolled(framed(self.todo_list)), True, True, 0)
        self.notebook.append_page(page, Gtk.Label(label="To-Do"))

    def refresh_todo(self):
        rows = []
        for task in self.store.todo_tasks():
            if task["status"] == "done":
                actions = [("Delete", self._act_delete)]
                extra = "Completed %s" % (task["completed_at"] or "")[:10]
            else:
                actions = [("→ Today", self._act_to_today),
                           ("→ Ongoing", self._act_to_ongoing),
                           ("Delete", self._act_delete)]
                extra = ""
            rows.append(self._task_row(task, extra, actions))
        self._fill(self.todo_list, rows)

    def _on_clear_todos(self, *_args):
        if self._confirm("Delete all completed to-dos?"):
            self.store.clear_completed_todos()
            self.refresh_todo()

    # ---- ONGOING tab -------------------------------------------------------------
    def _build_ongoing_tab(self):
        page = new_page()
        page.pack_start(section_title("Multi-day tasks — visible every day until completed"),
                        False, False, 0)
        bar, self.ongoing_entry, _ = self._add_bar("Add an ongoing task...", self._on_add_ongoing)
        page.pack_start(bar, False, False, 0)
        self.show_completed = Gtk.CheckButton(label="Show completed")
        self.show_completed.connect("toggled", lambda *_: self.refresh_ongoing())
        page.pack_start(self.show_completed, False, False, 0)
        self.ongoing_list = new_listbox("No ongoing tasks.")
        page.pack_start(scrolled(framed(self.ongoing_list)), True, True, 0)
        self.notebook.append_page(page, Gtk.Label(label="Ongoing"))

    def refresh_ongoing(self):
        rows = []
        for task in self.store.ongoing_tasks():
            started = date.fromisoformat(task["created_at"][:10])
            day_no = (self.today - started).days + 1
            extra = "Started %s  ·  day %d" % (started.isoformat(), max(day_no, 1))
            rows.append(self._task_row(task, extra, [("Delete", self._act_delete)]))
        if self.show_completed.get_active():
            for task in self.store.ongoing_tasks(completed=True):
                extra = "Completed %s" % (task["completed_at"] or "")[:10]
                rows.append(self._task_row(task, extra, [("Delete", self._act_delete)]))
        self._fill(self.ongoing_list, rows)

    # ---- HABITS tab ---------------------------------------------------------------
    def _build_habits_tab(self):
        page = new_page()
        page.pack_start(section_title("Recurring daily habits"), False, False, 0)
        bar, self.habit_entry, self.habit_time = self._add_bar(
            "Define a habit, e.g. Morning exercise...", self._on_add_habit,
            with_time=True, button_label="Add habit")
        page.pack_start(bar, False, False, 0)

        self.auto_missed = Gtk.CheckButton(
            label="Automatically record Pending habits as \"Didn't do\" when a day rolls over")
        self.auto_missed.set_active(self.store.get_setting_bool("auto_missed", True))
        self.auto_missed.connect(
            "toggled", lambda b: self.store.set_setting_bool("auto_missed", b.get_active()))
        page.pack_start(self.auto_missed, False, False, 0)

        self.habit_list = new_listbox("No habits defined yet.")
        page.pack_start(framed(self.habit_list), False, False, 0)

        page.pack_start(section_title("Last 7 days"), False, False, 6)
        self.history_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        history_frame = framed(self.history_box)
        page.pack_start(scrolled(history_frame, hscroll=True), True, True, 0)
        self.notebook.append_page(page, Gtk.Label(label="Daily Habits"))

    def refresh_habits(self):
        rows = []
        for tpl in self.store.list_templates():
            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_border_width(6)
            prefix = "<b>%s</b>  " % esc(tpl["reminder_time"]) if tpl["reminder_time"] else ""
            suffix = "" if tpl["active"] else "  <i>(paused)</i>"
            label = Gtk.Label(xalign=0)
            label.set_markup(prefix + esc(tpl["title"]) + suffix)
            label.set_hexpand(True)
            if not tpl["active"]:
                label.get_style_context().add_class("muted")
            box.pack_start(label, True, True, 0)
            toggle = Gtk.Button(label="Pause" if tpl["active"] else "Resume")
            toggle.connect("clicked", self._on_toggle_template, tpl["id"], not tpl["active"])
            delete = Gtk.Button(label="Delete")
            delete.connect("clicked", self._on_delete_template, tpl["id"])
            box.pack_start(toggle, False, False, 0)
            box.pack_start(delete, False, False, 0)
            row.add(box)
            rows.append(row)
        self._fill(self.habit_list, rows)

        clear(self.history_box)
        dates, templates, mapping = self.store.habit_history(self.today, 7)
        if not templates:
            note = Gtk.Label(label="History appears once you add a habit.")
            note.set_margin_top(12)
            note.set_margin_bottom(12)
            note.set_margin_start(12)
            note.set_margin_end(12)
            self.history_box.pack_start(note, False, False, 0)
        else:
            grid = Gtk.Grid(column_spacing=18, row_spacing=6)
            grid.set_border_width(10)
            for col, day in enumerate(dates, start=1):
                head = Gtk.Label()
                head.set_markup("<small>%s\n%s</small>" % (day.strftime("%a"), day.strftime("%d")))
                grid.attach(head, col, 0, 1, 1)
            symbols = {
                "done": "<span foreground='#27ae60'>✓</span>",
                "didnt_do": "<span foreground='#c0392b'>✗</span>",
                "pending": "<span foreground='#888888'>…</span>",
            }
            for row_idx, tpl in enumerate(templates, start=1):
                name = Gtk.Label(label=tpl["title"], xalign=0)
                name.set_hexpand(True)
                grid.attach(name, 0, row_idx, 1, 1)
                for col, day in enumerate(dates, start=1):
                    status = mapping.get((tpl["id"], day.isoformat()))
                    cell = Gtk.Label()
                    cell.set_markup(symbols.get(status, "·"))
                    grid.attach(cell, col, row_idx, 1, 1)
            legend = Gtk.Label(xalign=0)
            legend.set_markup("<small>✓ done   ✗ didn't do   … pending   · no entry</small>")
            legend.set_margin_start(10)
            self.history_box.pack_start(grid, False, False, 0)
            self.history_box.pack_start(legend, False, False, 6)
        self.history_box.show_all()

    # ---- refresh everything ------------------------------------------------------------
    def refresh_all(self):
        self.refresh_day()
        self.refresh_upcoming()
        self.refresh_todo()
        self.refresh_ongoing()
        self.refresh_habits()

    # ---- signal handlers: adding --------------------------------------------------------
    def _on_add_day_task(self, entry, time_entry):
        title = entry.get_text().strip()
        if not title:
            return
        ok, hhmm = self._read_time(time_entry)
        if not ok:
            return
        self.store.add_task(title, "scheduled", self.view_date.isoformat(), hhmm)
        entry.set_text("")
        time_entry.set_text("")
        self.refresh_all()

    def _on_add_upcoming(self, entry, time_entry):
        title = entry.get_text().strip()
        if not title:
            return
        ok, hhmm = self._read_time(time_entry)
        if not ok:
            return
        due = self._upcoming_date
        self.store.add_task(title, "scheduled", due.isoformat(), hhmm)
        entry.set_text("")
        time_entry.set_text("")
        if due <= self.today:
            self.up_status.set_text("Scheduled for %s — find it in the Today tab." % due.isoformat())
        else:
            self.up_status.set_text("Scheduled for %s." % due.isoformat())
        self.refresh_all()

    def _on_add_todo(self, entry, _time_entry):
        title = entry.get_text().strip()
        if title:
            self.store.add_task(title, "todo")
            entry.set_text("")
            self.refresh_all()

    def _on_add_ongoing(self, entry, _time_entry):
        title = entry.get_text().strip()
        if title:
            self.store.add_task(title, "ongoing")
            entry.set_text("")
            self.refresh_all()

    def _on_add_habit(self, entry, time_entry):
        title = entry.get_text().strip()
        if not title:
            return
        ok, hhmm = self._read_time(time_entry)
        if not ok:
            return
        self.store.add_template(title, hhmm)
        self.store.ensure_logs(self.today.isoformat())
        entry.set_text("")
        time_entry.set_text("")
        self.refresh_all()

    # ---- signal handlers: changing ------------------------------------------------------
    def _on_task_check(self, button, task_id):
        self.store.set_task_status(task_id, "done" if button.get_active() else "pending")
        self._later(self.refresh_all)

    def _on_habit_toggled(self, button, log_id, status):
        if not button.get_active():
            return
        self.store.set_log_status(log_id, status)
        self._later(self.refresh_all)

    def _act_missed(self, task_id):
        self.store.set_task_status(task_id, "missed")
        self._later(self.refresh_all)

    def _act_reopen(self, task_id):
        self.store.set_task_status(task_id, "pending")
        self._later(self.refresh_all)

    def _act_to_today(self, task_id):
        self.store.promote_to_today(task_id, self.today.isoformat())
        self._later(self.refresh_all)

    def _act_to_ongoing(self, task_id):
        self.store.promote_to_ongoing(task_id)
        self._later(self.refresh_all)

    def _act_delete(self, task_id):
        task = self.store.get_task(task_id)
        if task and self._confirm("Delete \"%s\"?" % task["title"]):
            self.store.delete_task(task_id)
            self._later(self.refresh_all)

    def _on_toggle_template(self, _button, template_id, active):
        self.store.set_template_active(template_id, active)
        if active:
            self.store.ensure_logs(self.today.isoformat())
        self._later(self.refresh_all)

    def _on_delete_template(self, _button, template_id):
        if self._confirm("Delete this habit and all of its history?"):
            self.store.delete_template(template_id)
            self._later(self.refresh_all)


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------
class DiaryApp(Gtk.Application):
    def __init__(self, store):
        flags = Gio.ApplicationFlags.FLAGS_NONE
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            flags = Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        self.store = store
        self.window = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.Window.set_default_icon_name("work-diary")

    def do_activate(self):
        if self.window is None:
            self.store.rollover(date.today())
            self.window = MainWindow(self, self.store)
        self.window.present()

    def do_shutdown(self):
        if self.window is not None:
            self.window.shutdown()
        Gtk.Application.do_shutdown(self)


def run(store):
    GLib.set_prgname("work-diary")
    GLib.set_application_name("Work Diary")
    app = DiaryApp(store)
    return app.run(sys.argv[:1])