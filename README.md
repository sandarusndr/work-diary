# Work Diary

Offline daily diary, task manager and habit tracker for Ubuntu.
No `sudo`, no internet, no `pip` packages — Python standard library plus
Ubuntu's pre-installed GTK 3 bindings (`python3-gi`).

## Install / uninstall

```bash
cd work-diary
./install.sh                    # asks whether to enable background reminders
./install.sh --with-reminders   # or: --no-reminders
./uninstall.sh                  # keeps your notes/database unless you confirm
./uninstall.sh --purge-data     # remove everything, including your data
```

Then open **Work Diary** from the app grid (right-click → *Add to Favorites* to pin it),
or run `~/.local/bin/work-diary`.

## Where things live

| What | Path |
| :-- | :-- |
| Application code | `~/.local/share/work-diary/app/` |
| Database | `~/.local/share/work-diary/data/tasks.db` (chmod 600) |
| Daily notes | `~/.local/share/work-diary/data/notes/YYYY-MM-DD.md` |
| Launcher | `~/.local/bin/work-diary` |
| Desktop entry / icon | `~/.local/share/applications/`, `~/.local/share/icons/` |
| Reminder timer | `~/.config/systemd/user/work-diary-reminder.{service,timer}` |

The data folder is `chmod 700`. Do not store passwords, API keys or credentials in notes.

## Tabs

* **Today** – Previous / Today / Next, calendar jump, tasks for the day (overdue ones stay visible),
  ongoing tasks, tri-state habits (`[ ]` Pending, `[x]` Done, `[-]` Didn't do) and an auto-saving notes editor.
* **Upcoming** – schedule tasks for future dates; they roll into that day's view automatically.
* **To-Do** – undated backlog; one click to move an item to Today or Ongoing.
* **Ongoing** – multi-day tasks that stay visible until completed (completion date is logged).
* **Daily Habits** – define habits once (optional reminder time), pause/resume/delete,
  7-day history, and the optional auto "Didn't do" on day rollover (on by default).

## Reminders

* GUI open: the clock/reminder check runs every 30 seconds.
* GUI closed: a `systemd --user` timer runs `work-diary --check-reminders` every minute
  (exits immediately; no daemon). Reminders fire within 15 minutes after their time and
  at most once per day per item, even if both the GUI and the timer are running.
* Test notifications: `work-diary --test-notification`.

## Notes

* Check with your IT/manager that custom user-space utilities are allowed on your company laptop.
* If the dock shows a generic icon on some Wayland setups, launch it once from the app grid
  and pin it from there.
