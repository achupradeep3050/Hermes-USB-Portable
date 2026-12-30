#!/usr/bin/env python3
"""Hermes Portable - compatibility patches for the pinned hermes-agent source.

Why: the portable drive is exFAT so one stick works on macOS, Linux and
Windows. exFAT cannot hold Unix-domain socket nodes - bind() fails with
EOPNOTSUPP ("[Errno 45] Operation not supported" on macOS) or EPERM (Linux).
Hermes Agent v0.22 made the gateway's control socket mandatory ("gateway
session bootstrap control listener unavailable") and binds it at
$HERMES_HOME/gateway.sock - on the drive - so every chat died before a single
message was sent. Hermes already knows how to put that socket in the temp dir
behind a private $HERMES_HOME/gateway.sock.path pointer (it does so when the
home path is too long for sun_path); these patches take the same, already
supported route when the home directory cannot hold a socket.

Patches (each carries a "hermes-portable patch:" marker in the patched file):
  exfat-control-socket  gateway/control_socket.py   resolve_server_socket_path()
  exfat-control-fallback gateway/control_socket.py  the temp-dir fallback skips a temp
                                                     dir that cannot hold sockets either
                                                     (v1.1.x points TMPDIR at data/cache/
                                                     scratch, i.e. back onto the drive)
  exfat-loop-tick       gateway/shutdown_watchdog.py loop-tick witness falls back
                                                     to loopback TCP (as on Windows)
  appledouble-tools     tools/registry.py           tool discovery skips the binary
                                                     "._<name>" twins macOS writes on
                                                     exFAT (UnicodeDecodeError otherwise).
                                                     Reported "not needed" on releases
                                                     that import a fixed module list
                                                     (hermes-agent v1.0.x _TOOL_MODULES).
  exfat-browser-profiles browser/launcher.py        Chromium's throwaway profiles move to
                                                     $HERMES_PORTABLE_BROWSER_ROOT (local
                                                     disk, set by launch.sh when the drive
                                                     cannot hold symlinks): the profile lock
                                                     SingletonLock is a symlink, so Chromium
                                                     exits 21 on a Linux exFAT drive.
  exfat-pm-runtime      pm/runtime.py               PM's isolated runtime venv moves to
                                                     $HERMES_PORTABLE_PM_RUNTIME (local disk,
                                                     same rule): `uv venv` symlinks bin/python,
                                                     so every lazy PM install (Chromium,
                                                     ffmpeg ...) failed on Linux exFAT.
  exfat-uv-cache        pm/packages.py              PM's uv cache moves to
                                                     $HERMES_PORTABLE_UV_CACHE (local disk):
                                                     uv's cache links wheels to archive-v0/
                                                     with symlinks.
  exfat-npm-wrappers    pm/packages.py              npm's self-install links bin/npm with
  (+ -shebang)                                       symlinks: unpack + /bin/sh wrappers
                                                     instead (as pm does on Termux) while
                                                     HERMES_PORTABLE_PM_RUNTIME is set.

Idempotent: a patch whose marker is already present is skipped, so launch.sh
runs this on every start (two small file reads). Windows uses named pipes and
never reaches these code paths, so the patched tree is safe there too.

Usage: apply-patches.py [--quiet] [--check] <src/hermes-agent>
Exit:  0 all patches present - 1 usage/IO error - 2 an anchor was not found
       (the pinned release changed: refresh the patch, or drop it if upstream
       fixed the issue).
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PATCHES: list[dict[str, Any]] = [
    {
        "id": "exfat-control-socket",
        "file": "gateway/control_socket.py",
        "old": '''def resolve_server_socket_path(home: Path) -> tuple[Path, Optional[Path]]:
    """Return ``(bind_path, pointer_file)``; pointer_file is set only for the temp-dir fallback."""
    direct = Path(home) / _SOCKET_FILENAME
    return (direct, None) if _fits_sun_path(direct) else (_fallback_socket_path(home), Path(home) / _POINTER_FILENAME)
''',
        "new": '''def _dir_holds_unix_sockets(directory: Path) -> bool:  # hermes-portable patch: exfat-control-socket
    """False when ``directory`` sits on a filesystem that cannot create socket nodes (exFAT/FAT USB
    drives: bind() fails with EOPNOTSUPP on macOS, EPERM on Linux). Probes with a PID-named socket
    no longer than ``gateway.sock`` (so it fits wherever the direct path fits) and removes it."""
    probe = Path(directory) / f".gwp{os.getpid()}"
    if not _fits_sun_path(probe):
        return True  # the caller's own sun_path check decides
    with contextlib.suppress(OSError):
        probe.unlink()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.bind(str(probe))
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            probe.unlink()
    return True


def resolve_server_socket_path(home: Path) -> tuple[Path, Optional[Path]]:
    """Return ``(bind_path, pointer_file)``; pointer_file is set only for the temp-dir fallback
    (home path too long for sun_path, or home on a filesystem without socket nodes)."""
    direct = Path(home) / _SOCKET_FILENAME
    if _fits_sun_path(direct) and _dir_holds_unix_sockets(Path(home)):
        return (direct, None)
    return (_fallback_socket_path(home), Path(home) / _POINTER_FILENAME)
''',
    },
    {
        "id": "exfat-control-fallback",
        "file": "gateway/control_socket.py",
        "old": '''    name = f"hermes-gw-{_home_hash(home)}/control.sock"
    runtime = _private_runtime_dir()
    candidates = ([runtime / name] if runtime else []) + [Path(tempfile.gettempdir()) / name] + (
        [] if _IS_WINDOWS else [Path("/tmp") / name])  # no-tmp: ok — AF_UNIX 104-byte path limit needs the short /tmp candidate
    return next((c for c in candidates if _fits_sun_path(c)), candidates[0])
''',
        "new": '''    name = f"hermes-gw-{_home_hash(home)}/control.sock"
    runtime = _private_runtime_dir()
    candidates = ([runtime / name] if runtime else []) + [Path(tempfile.gettempdir()) / name] + (
        [] if _IS_WINDOWS else [Path("/tmp") / name])  # no-tmp: ok — AF_UNIX 104-byte path limit needs the short /tmp candidate
    # hermes-portable patch: exfat-control-fallback - Hermes points TMPDIR at HERMES_HOME/cache/scratch, and on
    # the exFAT stick that directory cannot hold a socket either (EPERM on Linux, EOPNOTSUPP on macOS), so the
    # fallback must skip a temp dir whose filesystem refuses AF_UNIX nodes and use the next one (/tmp).
    def _portable_holds_sockets(directory: Path) -> bool:
        probe = Path(directory) / f".gwf{os.getpid()}"
        if not _fits_sun_path(probe) or not Path(directory).is_dir():
            return False
        with contextlib.suppress(OSError):
            probe.unlink()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.bind(str(probe))
        except OSError:
            return False
        finally:
            with contextlib.suppress(OSError):
                probe.unlink()
        return True
    if not _IS_WINDOWS:
        usable = [c for c in candidates if _fits_sun_path(c) and _portable_holds_sockets(c.parent.parent)]
        if usable:
            return usable[0]
    return next((c for c in candidates if _fits_sun_path(c)), candidates[0])
''',
    },
    {
        "id": "exfat-loop-tick",
        "file": "gateway/shutdown_watchdog.py",
        "old": '''            _sweep_stale_tick_sockets(tick_socket_path)
            tick_server = await asyncio.start_unix_server(_tick_socket_handler,
                                                          path=str(tick_socket_path))
        else:
            tick_server = await asyncio.start_server(_tick_socket_handler, host="127.0.0.1", port=0)
''',
        "new": '''            _sweep_stale_tick_sockets(tick_socket_path)
            try:  # hermes-portable patch: exfat-loop-tick
                tick_server = await asyncio.start_unix_server(_tick_socket_handler,
                                                              path=str(tick_socket_path))
            except OSError:  # HERMES_HOME on exFAT/FAT (no socket nodes): use loopback below
                tick_server = tick_socket_path = None
        if tick_server is None:
            tick_server = await asyncio.start_server(_tick_socket_handler, host="127.0.0.1", port=0)
''',
    },
    {
        "id": "appledouble-tools",
        "file": "tools/registry.py",
        # hermes-agent v1.0.x imports a fixed module list instead of globbing tools/*.py,
        # so the binary "._<name>" twins can no longer reach tool discovery.
        "not_needed_if": "_TOOL_MODULES: tuple[str, ...] = (",
        "not_needed_why": "imports a fixed module list (_TOOL_MODULES), no tools/*.py glob",
        "old": '''    candidates = list(tools_path.glob("*.py")) + list(tools_path.glob("*/tool.py"))
    return sorted(candidates)
''',
        "new": '''    candidates = list(tools_path.glob("*.py")) + list(tools_path.glob("*/tool.py"))
    # hermes-portable patch: appledouble-tools - macOS keeps extended attributes on exFAT/FAT
    # drives in binary "._<name>" twins; reading tools/._foo.py as source crashed tool discovery.
    return sorted(p for p in candidates if not p.name.startswith("._"))
''',
    },
    {
        "id": "exfat-browser-profiles",
        "file": "browser/launcher.py",
        # browser/launcher.py arrived with hermes-agent v1.1.x; older pins have no such file.
        "optional_file": True,
        "old": '''def _ephemeral_root(home: str) -> Path:
    """Where ``home``'s throwaway profiles live; the reaper deletes nothing outside it."""
    return Path(home) / "cache" / "browser" / "chromium"
''',
        "new": '''def _ephemeral_root(home: str) -> Path:
    """Where ``home``'s throwaway profiles live; the reaper deletes nothing outside it."""
    # hermes-portable patch: exfat-browser-profiles - Chromium's profile lock (SingletonLock) is a symlink,
    # which a Linux exFAT drive cannot store (Chromium exits 21). The portable launcher then names a private
    # local directory in HERMES_PORTABLE_BROWSER_ROOT; every Hermes home gets its own subfolder there.
    portable_root = os.environ.get("HERMES_PORTABLE_BROWSER_ROOT", "").strip()
    if portable_root:
        return Path(portable_root) / hashlib.sha256(str(home).encode()).hexdigest()[:12] / "chromium"
    return Path(home) / "cache" / "browser" / "chromium"
''',
    },
    {
        "id": "exfat-pm-runtime",
        "file": "pm/runtime.py",
        # pm/runtime.py (PM's own isolated runtime) arrived with hermes-agent v1.x.
        "optional_file": True,
        "old": '''    project = project or Path(__file__).resolve().parent
    identity = _inputs(project, python)
    env = runtime_environment()
''',
        "new": '''    project = project or Path(__file__).resolve().parent
    # hermes-portable patch: exfat-pm-runtime - `uv venv` links bin/python to the interpreter with a symlink,
    # which a Linux exFAT drive refuses ("failed to symlink file ... Operation not permitted"), so every lazy
    # PM install (Chromium for the browser tool, ffmpeg, ...) failed before it started. The portable launcher
    # then names a private local folder in HERMES_PORTABLE_PM_RUNTIME; the tools themselves stay on the drive.
    portable_runtime = os.environ.get("HERMES_PORTABLE_PM_RUNTIME", "").strip()
    if portable_runtime and os.path.isabs(portable_runtime):
        root = Path(portable_runtime)
    identity = _inputs(project, python)
    env = runtime_environment()
''',
    },
    {
        "id": "exfat-uv-cache",
        "file": "pm/packages.py",
        "optional_file": True,
        "old": '''    from hermes_constants import get_default_hermes_root

    return get_default_hermes_root() / "cache" / "uv"
''',
        "new": '''    from hermes_constants import get_default_hermes_root

    # hermes-portable patch: exfat-uv-cache - uv's cache links every wheels-v*/ entry to archive-v0/ with a
    # symlink, which a Linux exFAT drive refuses ("Failed to write to the distribution cache ... failed to
    # symlink"), so PM could not install anything there. The portable launcher then names a local-disk cache in
    # HERMES_PORTABLE_UV_CACHE (the same one its own setup uses).
    portable_cache = os.environ.get("HERMES_PORTABLE_UV_CACHE", "").strip()
    if portable_cache and os.path.isabs(portable_cache):
        return Path(portable_cache)
    return get_default_hermes_root() / "cache" / "uv"
''',
    },
    {
        "id": "exfat-npm-wrappers",
        "file": "pm/packages.py",
        "optional_file": True,
        "old": '''        if target == "linux-arm64-bionic":
            from pm.store import extract
''',
        "new": '''        # hermes-portable patch: exfat-npm-wrappers - `npm install --global` links bin/npm and bin/npx to the
        # cli with symlinks, which a Linux exFAT drive refuses (self-install exits 255, EPERM). The portable
        # launcher sets HERMES_PORTABLE_PM_RUNTIME exactly then: unpack + shell wrappers, as the Termux build does.
        portable_no_links = bool(os.environ.get("HERMES_PORTABLE_PM_RUNTIME", "").strip())
        if target == "linux-arm64-bionic" or (portable_no_links and not target.startswith("win32")):
            from pm.store import extract
''',
    },
    {
        "id": "exfat-npm-wrapper-shebang",
        "file": "pm/packages.py",
        "optional_file": True,
        "old": '''                wrapper.write_text(
                    "#!/data/data/com.termux/files/usr/bin/sh\\n"
''',
        "new": '''                wrapper.write_text(  # hermes-portable patch: exfat-npm-wrapper-shebang - /bin/sh off Termux
                    ("#!/data/data/com.termux/files/usr/bin/sh\\n" if target == "linux-arm64-bionic" else "#!/bin/sh\\n") +
''',
    },
]

MARKER = "hermes-portable patch: "


def _write_atomic(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Hermes Portable compatibility patches (idempotent).")
    parser.add_argument("src", help="path to src/hermes-agent")
    parser.add_argument("--quiet", action="store_true", help="print only changes and problems")
    parser.add_argument("--check", action="store_true", help="report only; change nothing (exit 2 if any patch is missing)")
    args = parser.parse_args()

    src = Path(args.src)
    if not (src / "pyproject.toml").is_file():
        print(f"[ERROR] Not a hermes-agent source tree: {src}")
        return 1

    status = 0
    for patch in PATCHES:
        target = src / str(patch["file"])
        tag = MARKER + str(patch["id"])
        if patch.get("optional_file") and not target.is_file():
            if not args.quiet:
                print(f"[OK]    {patch['id']}: not needed - this release has no {patch['file']}")
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[ERROR] {patch['id']}: cannot read {patch['file']}: {exc}")
            return 1
        if tag in text:
            if not args.quiet:
                print(f"[OK]    {patch['id']}: already applied")
            continue
        gone = patch.get("not_needed_if")
        if gone and gone in text:
            if not args.quiet:
                print(f"[OK]    {patch['id']}: not needed - {patch['file']} "
                      f"{patch.get('not_needed_why', 'changed upstream')}")
            continue
        if text.count(patch["old"]) != 1:
            print(f"[WARN]  {patch['id']}: anchor not found in {patch['file']} - this Hermes release "
                  f"changed that code; refresh scripts/apply-patches.py (or drop the patch if upstream fixed it).")
            status = 2
            continue
        if args.check:
            print(f"[INFO]  {patch['id']}: not applied yet")
            status = 2
            continue
        _write_atomic(target, text.replace(patch["old"], patch["new"], 1))
        # macOS writes an AppleDouble "._<name>" twin next to files it creates on exFAT; drop it.
        try:
            (target.parent / ("._" + target.name)).unlink()
        except OSError:
            pass
        print(f"[OK]    {patch['id']}: applied to {patch['file']}")
    return status


if __name__ == "__main__":
    sys.exit(main())
