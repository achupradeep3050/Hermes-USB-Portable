#!/bin/bash
# ============================================================================
# Hermes Portable - exFAT guards for Hermes Agent v1.0.x (sourced by launch.sh)
# ============================================================================
# Hermes v1.0.x checks its control files strictly: the gateway.sock.path pointer
# and gateway.lock in HERMES_HOME (data/) must carry no group/other mode bits,
# and the pointer must name this machine's private temp-dir socket. On an exFAT
# stick both checks can fail for reasons that have nothing to do with Hermes:
#   1. exFAT has no per-file modes: every file shows the mount's fmask. A desktop
#      auto-mount on Linux (udisks, umask 022) shows 0755, so every chat stops with
#      "Gateway inaccessible: unsafe_control_pointer" - and data/.env / auth.json
#      are readable by every other account on that machine.
#   2. A gateway that was not shut down on the LAST machine leaves its pointer
#      (a /var/folders/... or /tmp/... path of that machine), its lock and its
#      state behind: "Gateway inaccessible: invalid_control_pointer".
# Both functions only ever print or move the stale files aside; they never stop a
# process and never delete anything.
# ============================================================================

# 1. Linux: warn when the stick is mounted with group/other access.
portable_mount_privacy_check() {
    local root="$1" mode dev
    [ "$(uname -s)" = "Linux" ] || return 0
    mode="$(stat -c %a "$root/VERSION" 2>/dev/null || echo 600)"
    case "$mode" in
        *00) return 0 ;;
    esac
    dev="$(findmnt -no SOURCE --target "$root" 2>/dev/null || echo /dev/sdX1)"
    echo ""
    echo "[WARN]  This drive is mounted with group/other access (files show mode $mode)."
    echo "        Hermes v1.0.x then refuses its control files (unsafe_control_pointer), and"
    echo "        data/.env + data/auth.json are readable by other accounts on this machine."
    echo "        Remount it private from a terminal that is NOT inside the drive:"
    echo "          cd ~ && udisksctl unmount -b $dev && udisksctl mount -b $dev -o fmask=0077,dmask=0077"
    echo ""
    return 0
}

# 2. Move a dead gateway's pointer/lock/state aside (written on another machine,
#    or by a gateway that is no longer running here). A live gateway's pointer
#    names a socket that exists on this machine, so it is never touched.
portable_stale_gateway_cleanup() {
    local home="$1" pointer target stash f
    pointer="$home/gateway.sock.path"
    [ -f "$pointer" ] || return 0
    target="$(head -c 4096 "$pointer" 2>/dev/null | tr -d '\r\n')"
    [ -n "$target" ] && [ -S "$target" ] && return 0
    stash="$home/backups/stale-gateway-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$stash" || return 0
    for f in gateway.sock.path gateway.lock gateway.pid gateway_state.json; do
        [ -e "$home/$f" ] && mv "$home/$f" "$stash/" 2>/dev/null
    done
    echo "[INFO]  Moved a stale gateway pointer/lock (socket ${target:-unknown} is not on this machine) to ${stash#"$home"/}."
    return 0
}
