"""Local desktop notifications for Work Diary.

Uses `notify-send` (libnotify, pre-installed on Ubuntu Desktop).  When the GUI
is running and notify-send is missing, falls back to Gio.Notification.
Everything is local D-Bus; nothing touches the network.
"""

import shutil
import subprocess
import sys
from datetime import datetime

APP_LABEL = "Work Diary"
ICON_NAME = "work-diary"


def _notify_send(title, body, urgency="normal"):
    exe = shutil.which("notify-send")
    if not exe:
        return False
    cmd = [exe, "-a", APP_LABEL, "-i", ICON_NAME, "-u", urgency, "--", title, body]
    try:
        result = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _gio_notify(app, title, body, notification_id):
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio

        note = Gio.Notification.new(title)
        note.set_body(body)
        app.send_notification(notification_id, note)
        return True
    except Exception:  # noqa: BLE001 - notifications must never crash the app
        return False


def send(title, body="", app=None, notification_id=None, urgency="normal"):
    """Show a desktop notification.  Returns True if one was handed to the desktop."""
    if _notify_send(title, body, urgency):
        return True
    if app is not None:
        return _gio_notify(app, title, body, notification_id)
    return False


def check_reminders(store, now=None, app=None):
    """Fire every reminder that is due and not yet shown today.

    Shared by the GUI (every 30 s) and the headless `--check-reminders` mode
    run by the systemd user timer.  Returns the number of notifications sent.
    """
    now = now or datetime.now()
    today = now.date().isoformat()
    sent = 0
    for item in store.due_reminders(now):
        if not store.claim_reminder(item["kind"], item["ref_id"], today):
            continue  # already notified today (by the GUI or by the timer)
        heading = "Habit reminder" if item["kind"] == "habit" else "Task reminder"
        body = "%s  %s" % (item["time"], item["title"])
        ok = send(
            "%s — %s" % (APP_LABEL, heading),
            body,
            app=app,
            notification_id="%s-%s-%s" % (item["kind"], item["ref_id"], today),
        )
        if ok:
            sent += 1
        else:
            store.release_reminder(item["kind"], item["ref_id"], today)  # retry next tick
            print("work-diary: could not show notification: %s" % body, file=sys.stderr)
    store.prune_reminder_log(now.date())
    return sent