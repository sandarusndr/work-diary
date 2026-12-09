#!/usr/bin/env bash
# Work Diary - clean uninstaller (no sudo).
#
# Removes the launcher, .desktop entry, icons, reminder timer and app code.
# Your notes and database are KEPT unless you confirm (or pass --purge-data).
#
# Usage: ./uninstall.sh [--keep-data | --purge-data]
set -euo pipefail

APP_NAME="work-diary"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
BIN_DIR="$HOME/.local/bin"
APP_ROOT="$DATA_HOME/$APP_NAME"
APP_DIR="$APP_ROOT/app"
USER_DATA_DIR="$APP_ROOT/data"
SYSTEMD_USER_DIR="$CONFIG_HOME/systemd/user"

DATA_MODE="ask"
for arg in "$@"; do
    case "$arg" in
        --keep-data)  DATA_MODE="keep" ;;
        --purge-data) DATA_MODE="purge" ;;
        -h|--help)
            sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

if [ "$(id -u)" -eq 0 ]; then
    echo "Do not run this as root; it only touches your home directory." >&2
    exit 1
fi

# Refuse to delete anything outside the user's own directories.
safe_rm_dir() {
    case "$1" in
        "$HOME"/?*) rm -rf -- "$1" ;;
        *) echo "Refusing to remove unexpected path: $1" >&2; exit 1 ;;
    esac
}

# ---- reminder timer ----------------------------------------------------------
if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    info "Stopping reminder timer"
    systemctl --user disable --now work-diary-reminder.timer >/dev/null 2>&1 || true
    systemctl --user stop work-diary-reminder.service >/dev/null 2>&1 || true
fi
rm -f "$SYSTEMD_USER_DIR/work-diary-reminder.timer" "$SYSTEMD_USER_DIR/work-diary-reminder.service"
if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
fi

# ---- launcher, desktop entry, icons -----------------------------------------------
info "Removing launcher, desktop entry and icons"
rm -f "$BIN_DIR/$APP_NAME"
rm -f "$DATA_HOME/applications/work-diary.desktop"
rm -f "$DATA_HOME/icons/work-diary.svg" "$DATA_HOME/icons/hicolor/scalable/apps/work-diary.svg"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1 && [ -d "$DATA_HOME/icons/hicolor" ]; then
    gtk-update-icon-cache -q -t -f "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

# ---- application code -----------------------------------------------------------------
info "Removing application code"
[ -d "$APP_DIR" ] && safe_rm_dir "$APP_DIR"

# ---- user data (prompt first) --------------------------------------------------------------
if [ -d "$USER_DATA_DIR" ]; then
    if [ "$DATA_MODE" = "ask" ]; then
        if [ -t 0 ]; then
            printf 'Also delete your notes and task database in %s ? [y/N] ' "$USER_DATA_DIR"
            read -r answer || answer=""
            case "$answer" in
                [yY]|[yY][eE][sS]) DATA_MODE="purge" ;;
                *)                 DATA_MODE="keep" ;;
            esac
        else
            DATA_MODE="keep"
        fi
    fi
    if [ "$DATA_MODE" = "purge" ]; then
        info "Deleting user data"
        safe_rm_dir "$USER_DATA_DIR"
    else
        info "Keeping your data in $USER_DATA_DIR"
    fi
fi
rmdir "$APP_ROOT" 2>/dev/null || true

info "Work Diary has been uninstalled."