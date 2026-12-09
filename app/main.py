#!/usr/bin/env python3
"""Work Diary - offline daily diary, task manager and habit tracker.

Usage:
    work-diary                    open the GUI
    work-diary --check-reminders  headless: fire due reminders and exit
                                  (used by the systemd --user timer)
    work-diary --test-notification  show a sample desktop notification
"""

import argparse
import sys
from datetime import date

VERSION = "1.0.0"


def build_parser():
    parser = argparse.ArgumentParser(
        prog="work-diary",
        description="Offline daily diary, task manager and habit tracker.",
    )
    parser.add_argument(
        "--check-reminders",
        action="store_true",
        help="run headless: show any due reminders, update habit logs, then exit",
    )
    parser.add_argument(
        "--test-notification",
        action="store_true",
        help="show a test desktop notification and exit",
    )
    parser.add_argument("--version", action="version", version="work-diary " + VERSION)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    import db
    import notifier

    if args.test_notification:
        ok = notifier.send("Work Diary", "Notifications are working.")
        print("Notification sent." if ok else "Could not show a notification (is notify-send installed?).")
        return 0 if ok else 1

    store = db.Store()

    if args.check_reminders:
        # Headless mode never imports GTK, so it starts fast and idles at ~0 MB.
        try:
            store.rollover(date.today())  # habit logs + optional auto-missed
            notifier.check_reminders(store)
        finally:
            store.close()
        return 0

    try:
        import ui
    except (ImportError, ValueError) as exc:
        print(
            "Work Diary needs the GTK 3 Python bindings (python3-gi, gir1.2-gtk-3.0),\n"
            "which ship with Ubuntu Desktop.  Import failed: %s" % exc,
            file=sys.stderr,
        )
        return 1
    return ui.run(store)


if __name__ == "__main__":
    sys.exit(main())