#!/bin/bash
# $BROWSER for the portable Hermes on Linux (launch.sh sets it before Hermes opens a page): opens a
# URL or file:// page in this computer's default browser as the user. With the drive's HOME
# (.cache/unix-home) xdg-open finds no default browser and takes the system one (Firefox on
# Fedora/XFCE) with a new profile on the stick, and a TMPDIR on the exFAT stick cannot hold a
# browser's sockets. Detached, because Python's webbrowser waits for this command to exit.
root="$(cd "$(dirname "$0")/.." && pwd)"
[ -n "${1:-}" ] || exit 2
if [ -n "${HERMES_PORTABLE_HOST_HOME:-}" ]; then export HOME="$HERMES_PORTABLE_HOST_HOME"; fi
case "${TMPDIR:-}" in "$root"/*) unset TMPDIR ;; esac
for v in XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME XDG_STATE_HOME; do
    case "${!v:-}" in "$root"/*) unset "$v" ;; esac
done
command -v xdg-open >/dev/null 2>&1 || exit 1
setsid xdg-open "$@" > /dev/null 2>&1 < /dev/null &
exit 0
