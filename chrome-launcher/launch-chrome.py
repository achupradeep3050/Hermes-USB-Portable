#!/usr/bin/env python3
"""
Portable Chrome Launcher for the Hermes USB.

Runs this computer's own Google Chrome (or Chromium) with a Chrome profile kept
on the USB stick, so bookmarks, extensions, history, settings and (within one
OS family) your logins travel with the stick. Downloads go to chrome-downloads/
on the stick.

Usage
    Linux / macOS:  ./chrome-launcher/launch-chrome.py [URL]
    Windows:        chrome-launcher\\chrome.bat [URL]
                    (or: python chrome-launcher\\launch-chrome.py [URL])

    --import        copy this computer's own Chrome profile (Default) to the stick
    --force         with --import: replace the profile already on the stick
    --wait          stay in this terminal until Chrome closes
    --chrome PATH   use this Chrome/Chromium executable (or set HERMES_CHROME)
    --status        show the stick's profile and whether it is in use

One profile per OS family: chrome-profile/<linux|macos|windows>/User Data.
Chrome encrypts logins and cookies with an OS-specific key, so one profile can
not carry logins between Windows, macOS and Linux; separate profiles keep each
OS's logins intact.

  * Linux and macOS: Chrome runs on a private working copy in this computer's
    temp space and the changed files are saved back to the stick when Chrome
    closes. On Linux Chrome cannot run a profile stored on the exFAT stick: its
    profile lock (SingletonLock) is a symlink, exFAT cannot hold one, and Chrome
    exits with code 21 ("Failed to create a ProcessSingleton").
    Logins use Chrome's built-in key (--password-store=basic on Linux,
    --use-mock-keychain on macOS) instead of this computer's keyring, so they
    still open on the next Linux PC / Mac. Anyone holding the stick can read
    them: keep it safe.
  * Windows: Chrome runs the profile on the stick directly. Windows ties saved
    logins to the PC and user account: expect to sign in again on another PC.

Close Chrome before you unplug the stick. If Chrome did not close normally
(stick pulled, session killed), the working copy stays on that computer until
it reboots and the next launch there saves it to the stick first.
"""
import argparse
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

IS_WIN = sys.platform.startswith('win')
IS_MAC = sys.platform == 'darwin'
IS_LINUX = sys.platform.startswith('linux')
OS_KEY = 'windows' if IS_WIN else ('macos' if IS_MAC else 'linux')
WORKING_COPY = not IS_WIN   # Linux + macOS run Chrome on a local working copy

META_FILE = 'hermes-profile.json'   # beside "User Data" in chrome-profile/<os>/
PART_SUFFIX = '.hermes-part'
DISK_CACHE_BYTES = 256 * 1024 * 1024
WORK_HEADROOM = 1024 * 1024 * 1024   # temp space wanted beyond the profile itself

# Pure caches: never copied to or from the stick (any depth inside a profile).
CACHE_DIRS = {
    'Cache', 'Code Cache', 'GPUCache', 'DawnCache', 'DawnGraphiteCache', 'DawnWebGPUCache',
    'GrShaderCache', 'GraphiteDawnCache', 'ShaderCache', 'CacheStorage', 'blob_storage',
}
# Top-level files of "User Data" worth keeping. Everything else at that level is
# component data Chrome fetches again by itself (Safe Browsing lists, on-device
# models, crash reports, metrics), so it never goes onto the stick.
ROOT_FILES = {'Local State', 'First Run', 'Last Version', 'Last Browser'}

DEVNULL = subprocess.DEVNULL


def say(msg=''):
    print(msg, flush=True)


def stamp():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def usb_root():
    """The stick's root: this script lives in <root>/chrome-launcher/."""
    return Path(__file__).resolve().parent.parent


def real_home():
    """The user's real home (the portable Hermes points HOME at the stick)."""
    if IS_WIN:
        return Path(os.environ.get('USERPROFILE') or Path.home())
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def is_under(path, root):
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def home_cwd():
    """Working directory for Chrome: the real home (never the stick, so it can be ejected)."""
    home = str(real_home())
    return home if os.path.isdir(home) else None


# --------------------------------------------------------------------------- Chrome

def _executable(p):
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def _is_snap(p):
    """Snap browsers cannot see the working copy (snap confinement): skip them."""
    real = os.path.realpath(p)
    if real.startswith('/snap/'):
        return True
    try:
        if os.path.getsize(real) < 16384:
            with open(real, 'rb') as fh:
                return b'/snap/bin/' in fh.read()
    except OSError:
        pass
    return False


def find_chrome(root, override=None):
    wanted = override or os.environ.get('HERMES_CHROME')
    if wanted:
        p = shutil.which(wanted) or wanted
        if _executable(p):
            return p
        raise FileNotFoundError('Chrome executable not found: %s' % wanted)
    cands = []
    if IS_WIN:
        roots = [os.environ.get(k) for k in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432')]
        roots += [r'C:\Program Files', r'C:\Program Files (x86)', str(real_home() / 'AppData' / 'Local')]
        cands += [os.path.join(r, 'Google', 'Chrome', 'Application', 'chrome.exe') for r in roots if r]
        try:
            import winreg
            key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe'
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, key) as k:
                        cands.append(winreg.QueryValue(k, None))
                except OSError:
                    pass
        except ImportError:
            pass
        cands.append(shutil.which('chrome'))
    elif IS_MAC:
        for app in ('Google Chrome.app/Contents/MacOS/Google Chrome', 'Chromium.app/Contents/MacOS/Chromium'):
            cands += ['/Applications/' + app, str(real_home() / 'Applications' / app)]
    else:
        for name in ('google-chrome-stable', 'google-chrome', 'chromium', 'chromium-browser'):
            cands.append(shutil.which(name))
        cands += ['/opt/google/chrome/chrome', '/usr/lib/chromium/chromium',
                  '/usr/lib64/chromium-browser/chromium-browser']
        # Last resort: the Chromium the portable Hermes keeps on the stick (x86_64 build).
        cands += sorted(str(p) for p in root.glob('data/tools/chromium-*/chrome-linux*/chrome'))
    seen = set()
    for c in cands:
        if not c or c in seen:
            continue
        seen.add(c)
        if _executable(c) and not (IS_LINUX and _is_snap(c)):
            return c
    raise FileNotFoundError(
        'No Google Chrome or Chromium found on this computer. Install Google Chrome, or point '
        'the launcher at one: --chrome /path/to/chrome (or HERMES_CHROME=/path/to/chrome).')


def chrome_env(root):
    """Chrome gets the real home/app-data dirs even when started inside the portable Hermes."""
    env = os.environ.copy()
    home = real_home()
    if IS_WIN:
        for k, v in (('LOCALAPPDATA', home / 'AppData' / 'Local'), ('APPDATA', home / 'AppData' / 'Roaming')):
            if is_under(env.get(k, ''), root):
                env[k] = str(v)
        if is_under(env.get('HOME', ''), root):
            env.pop('HOME', None)
        return env
    if is_under(env.get('HOME', ''), root):
        env['HOME'] = str(home)
    for k in ('TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        if is_under(env.get(k, ''), root):
            env.pop(k, None)
    return env


def chrome_cmd(chrome, udd, url, extra):
    cmd = [chrome, '--user-data-dir=%s' % udd, '--no-first-run', '--no-default-browser-check']
    if IS_LINUX:
        cmd += ['--password-store=basic', '--disk-cache-size=%d' % DISK_CACHE_BYTES]
    elif IS_MAC:
        cmd += ['--use-mock-keychain', '--disk-cache-size=%d' % DISK_CACHE_BYTES]
    cmd += list(extra or [])
    if url:
        cmd.append(url)
    return cmd


def check_display(extra):
    if not IS_LINUX or os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
        return
    if any(a.startswith('--headless') or a == '--ozone-platform=headless' for a in extra):
        return
    raise RuntimeError(
        'This terminal has no graphical display (DISPLAY and WAYLAND_DISPLAY are unset), so Chrome '
        'cannot open a window. Run it from a terminal on the desktop, or: '
        'DISPLAY=:0 ./chrome-launcher/launch-chrome.py')


def notify(title, body):
    try:
        if IS_LINUX and shutil.which('notify-send'):
            subprocess.run(['notify-send', '-a', 'USB Chrome', '-i', 'google-chrome', title, body],
                           timeout=10, stdout=DEVNULL, stderr=DEVNULL)
        elif IS_MAC:
            subprocess.run(['osascript', '-e', 'display notification %s with title %s'
                            % (json.dumps(body), json.dumps(title))],
                           timeout=10, stdout=DEVNULL, stderr=DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


# --------------------------------------------------------------------------- profile files

def os_dir(root):
    return root / 'chrome-profile' / OS_KEY


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + PART_SUFFIX)
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def ensure_meta(d):
    meta = read_json(d / META_FILE)
    if not meta.get('profile_id'):
        meta = {'profile_id': uuid.uuid4().hex[:12], 'generation': 0, 'os': OS_KEY,
                'created_on': socket.gethostname(), 'created_at': stamp()}
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / META_FILE, meta)
    return meta


def keep(parts, is_dir):
    """Does this path (relative to "User Data") travel with the stick?"""
    name = parts[-1]
    if name.startswith('._') or name == '.DS_Store' or name.endswith(PART_SUFFIX):
        return False
    top = parts[0]
    if len(parts) == 1 and not is_dir:
        return top in ROOT_FILES
    if top != 'Default' and not top.startswith('Profile '):
        return False
    return not any(p in CACHE_DIRS for p in parts[1:])


def scan(udd, only=None):
    """Regular files ({rel: [size, mtime_ns]}) and dirs of a profile tree that travel with the stick."""
    files, dirs = {}, set()
    base = str(udd)
    start = os.path.join(base, only) if only else base
    if not os.path.isdir(start):
        return files, dirs
    if only:
        dirs.add(only)
    for cur, dnames, fnames in os.walk(start):
        rel = os.path.relpath(cur, base)
        parts = () if rel == '.' else tuple(rel.split(os.sep))
        kept = []
        for d in dnames:
            sub = parts + (d,)
            if not os.path.islink(os.path.join(cur, d)) and keep(sub, True):
                kept.append(d)
                dirs.add('/'.join(sub))
        dnames[:] = kept
        for f in fnames:
            sub = parts + (f,)
            if not keep(sub, False):
                continue
            try:
                st = os.lstat(os.path.join(cur, f))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                files['/'.join(sub)] = [st.st_size, st.st_mtime_ns]
    return files, dirs


def copy_file(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + PART_SUFFIX)
    shutil.copyfile(src, tmp)
    st = os.stat(src)
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, dst)


def copy_in(src_udd, work_udd):
    """Copy the stick's profile to the working copy; return the working copy's manifest."""
    files, dirs = scan(src_udd)
    work_udd.mkdir(parents=True, exist_ok=True)
    for d in sorted(dirs):
        (work_udd / d).mkdir(parents=True, exist_ok=True)
    for rel in files:
        copy_file(src_udd / rel, work_udd / rel)
    wfiles, wdirs = scan(work_udd)
    return {'files': wfiles, 'dirs': sorted(wdirs)}


def save_back(work_udd, usb_udd, manifest):
    """Write what Chrome changed in the working copy (vs. its manifest) back to the stick."""
    now_files, now_dirs = scan(work_udd)
    old = manifest.get('files', {})
    changed = [r for r, sig in now_files.items() if old.get(r) != sig]
    removed = [r for r in old if r not in now_files]
    gone_dirs = [d for d in manifest.get('dirs', []) if d not in now_dirs]
    errors = []
    for r in removed:
        try:
            (usb_udd / r).unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            errors.append('%s: %s' % (r, e))
    for d in sorted(gone_dirs, key=len, reverse=True):
        shutil.rmtree(usb_udd / d, ignore_errors=True)
    for d in sorted(now_dirs):
        try:
            (usb_udd / d).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            errors.append('%s: %s' % (d, e))
    nbytes = 0
    for r in changed:
        try:
            copy_file(work_udd / r, usb_udd / r)
            nbytes += now_files[r][0]
        except OSError as e:
            errors.append('%s: %s' % (r, e))
    return len(changed), len(removed), nbytes, errors


def set_download_dir(profile_dir, downloads):
    """Point Chrome's download + save-as folder at the stick."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    pref = profile_dir / 'Preferences'
    data = {}
    if pref.exists():
        data = read_json(pref)
        if not data:
            return   # unreadable: leave it to Chrome
    d = str(downloads)
    dl = data.get('download') if isinstance(data.get('download'), dict) else {}
    dl.update({'default_directory': d, 'directory_upgrade': True})
    sf = data.get('savefile') if isinstance(data.get('savefile'), dict) else {}
    sf['default_directory'] = d
    data['download'], data['savefile'] = dl, sf
    write_json(pref, data)


# --------------------------------------------------------------------------- working copy

def runtime_dirs():
    """Private temp locations for the working copy (pick_base takes the roomiest); the first one
    also holds the lock and the log, so it must not change between launches."""
    out = []
    if IS_LINUX:
        for d in (os.environ.get('XDG_RUNTIME_DIR'), '/run/user/%d' % os.getuid()):
            if d and d not in out and os.path.isdir(d) and os.access(d, os.W_OK):
                out.append(d)
    else:
        d = None
        try:
            d = os.confstr('CS_DARWIN_USER_TEMP_DIR')
        except (ValueError, OSError, AttributeError):   # older Pythons lack the name
            try:
                d = subprocess.run(['getconf', 'DARWIN_USER_TEMP_DIR'], stdout=subprocess.PIPE,
                                   stderr=DEVNULL, universal_newlines=True, timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                d = None
        if d and os.path.isdir(d):
            out.append(d.rstrip('/'))
    out.append('/tmp')
    return [Path(d) for d in out]


def private_dir(path):
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError('refusing to use %s: it is not a private folder of yours' % path)
    return path


def work_name(pid):
    return 'hermes-usb-chrome-%s' % pid


def find_work(pid):
    for b in runtime_dirs():
        w = b / work_name(pid)
        if (w / 'state.json').is_file():
            return w
    return None


def pick_base(need):
    """The private temp location with the MOST free space (at least `need`). On Fedora that is
    /tmp (RAM, ~half of memory) rather than /run/user/<uid> (RAM, only 10 % of it): a profile with
    synced extensions grows past 900 MB within the first half hour."""
    best, best_free = None, -1
    for b in runtime_dirs():
        try:
            st = os.statvfs(str(b))
        except OSError:
            continue
        free = st.f_bavail * st.f_frsize
        if free >= need and free > best_free:
            best, best_free = b, free
    if best is None:
        raise RuntimeError('not enough free temp space for the Chrome working copy (needs ~%d MB)' % (need >> 20))
    return best


def _has_arg(cmdline, arg):
    """Is `arg` one argument of this /proc cmdline? Chrome rewrites its process title (every
    process, the browser included, outside --headless), which joins the NUL-separated argv
    into ONE space-separated string, so match on argument boundaries in both forms."""
    data = cmdline.replace(b'\0', b' ')
    i = data.find(arg)
    while i != -1:
        end = i + len(arg)
        if (i == 0 or data[i - 1:i] == b' ') and (end == len(data) or data[end:end + 1] == b' '):
            return True
        i = data.find(arg, i + 1)
    return False


def chrome_pids(udd):
    """PIDs of Chrome processes running on this user-data-dir."""
    needle = '--user-data-dir=%s' % udd
    pids = []
    if IS_LINUX:
        raw = os.fsencode(needle)
        for name in os.listdir('/proc'):
            if not name.isdigit():
                continue
            try:
                with open('/proc/%s/cmdline' % name, 'rb') as fh:
                    data = fh.read()
            except OSError:
                continue
            if _has_arg(data, raw):
                pids.append(int(name))
    else:
        out = subprocess.run(['ps', '-axww', '-o', 'pid=,command='],
                             stdout=subprocess.PIPE, stderr=DEVNULL, universal_newlines=True).stdout
        for line in out.splitlines():
            pid, _, cmd = line.strip().partition(' ')
            if pid.isdigit() and needle in cmd:
                pids.append(int(pid))
    return [p for p in pids if p != os.getpid()]


class ProfileLock:
    """Serialises launches and saves of one stick profile on this computer."""

    def __init__(self, pid):
        self.path = runtime_dirs()[0] / ('%s.lock' % work_name(pid))

    def __enter__(self):
        import fcntl
        self.fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        import fcntl
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def log_path(pid):
    return runtime_dirs()[0] / ('%s.log' % work_name(pid))


def open_log(pid):
    p = log_path(pid)
    try:
        if p.stat().st_size > 2 * 1024 * 1024:
            p.unlink()
    except OSError:
        pass
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    return os.fdopen(fd, 'a', buffering=1)


def set_aside(work):
    stale = work.with_name(work.name + '.stale')
    shutil.rmtree(stale, ignore_errors=True)
    os.replace(work, stale)
    return stale


def finalize(work, state, notify_user):
    """Save a finished working copy back to the stick. True = saved and removed."""
    usb_dir = Path(state['usb_dir'])
    usb_udd = usb_dir / 'User Data'
    label = state.get('label') or 'the USB stick'
    if not usb_udd.is_dir():
        say('%s stick not found at %s: working copy kept at %s' % (stamp(), usb_dir, work))
        if notify_user:
            notify('USB Chrome: profile NOT saved',
                   'The stick is not at %s. Plug it back in and run the launcher again to save it.' % usb_dir)
        return False
    meta = read_json(usb_dir / META_FILE)
    if meta.get('profile_id') != state['profile_id'] or meta.get('generation', 0) != state['base_generation']:
        stale = set_aside(work)
        say('%s the profile on the stick changed elsewhere since this copy was taken; not overwriting it. '
            'This session was kept at %s' % (stamp(), stale))
        if notify_user:
            notify('USB Chrome: profile NOT saved',
                   'The stick\'s profile changed elsewhere meanwhile. This session is kept at %s' % stale)
        return False
    meta['saving'] = {'host': socket.gethostname(), 'since': stamp()}
    write_json(usb_dir / META_FILE, meta)
    manifest = read_json(work / 'manifest.json')
    t0 = time.time()
    n_changed, n_removed, nbytes, errors = save_back(work / 'User Data', usb_udd, manifest)
    if errors:
        os.sync()
        say('%s %d files could not be written to the stick (working copy kept at %s):' % (stamp(), len(errors), work))
        for e in errors[:10]:
            say('    ' + e)
        if notify_user:
            notify('USB Chrome: profile NOT fully saved',
                   '%d files could not be written. Run the launcher again with the stick plugged in.' % len(errors))
        return False
    meta.pop('saving', None)
    meta['generation'] = meta.get('generation', 0) + 1
    meta['saved_at'] = stamp()
    meta['saved_on'] = socket.gethostname()
    write_json(usb_dir / META_FILE, meta)
    os.sync()
    shutil.rmtree(work, ignore_errors=True)
    say('%s saved to the stick in %.1f s: %d files updated (%.1f MB), %d removed; generation %d'
        % (stamp(), time.time() - t0, n_changed, nbytes / 1048576.0, n_removed, meta['generation']))
    if notify_user:
        notify('USB Chrome: profile saved', 'Saved to %s. Safe to unplug the stick.' % label)
    return True


def watch(work, session, notify_user):
    """Wait for Chrome to close, then save the working copy back to the stick."""
    udd = work / 'User Data'
    state = read_json(work / 'state.json')
    if state.get('session') != session:
        return 0
    say('%s watching session %s' % (stamp(), session))
    while True:
        while chrome_pids(udd):
            time.sleep(2)
        time.sleep(2)
        if chrome_pids(udd):
            continue
        with ProfileLock(state['profile_id']):
            cur = read_json(work / 'state.json')
            if cur.get('session') != session:
                return 0   # saved by a later launch, or a later launch owns this copy now
            if chrome_pids(udd):
                continue
            say('%s Chrome closed; saving the profile back to the stick' % stamp())
            finalize(work, cur, notify_user)
            return 0


def launch_working_copy(root, chrome, args):
    usb_dir = os_dir(root)
    usb_udd = usb_dir / 'User Data'
    extra = args.chrome_arg
    check_display(extra)
    usb_udd.mkdir(parents=True, exist_ok=True)
    meta = ensure_meta(usb_dir)
    pid = meta['profile_id']
    downloads = root / 'chrome-downloads'
    downloads.mkdir(exist_ok=True)
    env = chrome_env(root)
    home = home_cwd()
    with ProfileLock(pid):
        work = find_work(pid)
        if work is not None:
            udd = work / 'User Data'
            if chrome_pids(udd):
                say('Chrome is already running from this stick: opening a new window in it.')
                return subprocess.run(chrome_cmd(chrome, udd, args.url, extra), env=env, cwd=home,
                                      stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL).returncode
            state = read_json(work / 'state.json')
            say('Saving the session left over from %s to the stick first...' % state.get('started_at', 'an earlier run'))
            if not finalize(work, state, notify_user=False) and work.exists():
                say('  could not save it; it was kept at %s' % set_aside(work))
            meta = read_json(usb_dir / META_FILE)
        saving = meta.get('saving')
        if saving:
            say('Note: the last save (from %s, %s) did not finish; some of that session may be missing.'
                % (saving.get('host'), saving.get('since')))
        files, _ = scan(usb_udd)
        size = sum(s for s, _ in files.values())
        work = private_dir(pick_base(size + WORK_HEADROOM) / work_name(pid))
        for child in work.iterdir():   # remains of an interrupted copy
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
        fresh = not files
        say('Copying the Chrome profile from the stick (%.0f MB)...' % (size / 1048576.0))
        t0 = time.time()
        manifest = copy_in(usb_udd, work / 'User Data')
        write_json(work / 'manifest.json', manifest)
        session = uuid.uuid4().hex[:8]
        state = {'session': session, 'usb_dir': str(usb_dir), 'profile_id': pid,
                 'base_generation': meta.get('generation', 0), 'started_at': stamp(),
                 'host': socket.gethostname(), 'label': root.name}
        write_json(work / 'state.json', state)
        udd = work / 'User Data'
        set_download_dir(udd / 'Default', downloads)
        logf = open_log(pid)
        cmd = chrome_cmd(chrome, udd, args.url, extra)
        logf.write('\n%s session %s (copy-in %.1f s): %s\n' % (stamp(), session, time.time() - t0, ' '.join(cmd)))
        proc = subprocess.Popen(cmd, env=env, cwd=home, stdin=DEVNULL, stdout=logf,
                                stderr=subprocess.STDOUT, start_new_session=True)
        rc = None
        for _ in range(40):
            rc = proc.poll()
            if rc is not None:
                break
            time.sleep(0.1)
    if rc is not None and not chrome_pids(udd):
        if rc:
            say('Chrome exited right away (exit code %d). Last lines of %s:' % (rc, log_path(pid)))
            try:
                for line in log_path(pid).read_text(errors='replace').splitlines()[-8:]:
                    say('    ' + line)
            except OSError:
                pass
        with ProfileLock(pid):
            if read_json(work / 'state.json').get('session') == session:
                finalize(work, state, notify_user=False)
        return rc or 0
    say('USB Chrome is open.')
    say('  Chrome:       %s' % chrome)
    say('  Profile:      %s%s' % (usb_dir, '  (new: sign in once, the logins stay on the stick)' if fresh else ''))
    say('  Working copy: %s' % work)
    say('  Downloads:    %s' % downloads)
    say('Close Chrome before you unplug the stick: the profile is saved back to it when Chrome closes'
        + (' (wait here).' if args.wait else ' (a "profile saved" notification appears).'))
    if args.wait:
        logf.close()
        return watch(work, session, not args.no_notify)
    cmd = [sys.executable, str(Path(__file__).resolve()), '--_watch', str(work), session]
    if args.no_notify:
        cmd.append('--no-notify')
    subprocess.Popen(cmd, cwd='/', stdin=DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                     start_new_session=True, close_fds=True)
    logf.close()
    return 0


def launch_direct(root, chrome, args):
    """Windows: Chrome runs the profile on the stick itself."""
    usb_dir = os_dir(root)
    udd = usb_dir / 'User Data'
    (udd / 'Default').mkdir(parents=True, exist_ok=True)
    ensure_meta(usb_dir)
    downloads = root / 'chrome-downloads'
    downloads.mkdir(exist_ok=True)
    set_download_dir(udd / 'Default', downloads)
    cmd = chrome_cmd(chrome, udd, args.url, args.chrome_arg)
    say('Launching Chrome...')
    say('  Chrome:    %s' % chrome)
    say('  Profile:   %s' % udd)
    say('  Downloads: %s' % downloads)
    proc = subprocess.Popen(cmd, env=chrome_env(root), cwd=home_cwd())
    return proc.wait() if args.wait else 0


# --------------------------------------------------------------------------- import / status

def host_profile():
    home = real_home()
    if IS_WIN:
        base = home / 'AppData' / 'Local' / 'Google' / 'Chrome' / 'User Data'
    elif IS_MAC:
        base = home / 'Library' / 'Application Support' / 'Google' / 'Chrome'
    else:
        base = home / '.config' / 'google-chrome'
    return base / 'Default'


def import_profile(root, force):
    src = host_profile()
    if not src.is_dir():
        raise FileNotFoundError('No Chrome profile on this computer at %s' % src)
    usb_dir = os_dir(root)
    dst = usb_dir / 'User Data' / 'Default'
    meta = ensure_meta(usb_dir)
    if WORKING_COPY and find_work(meta['profile_id']):
        raise RuntimeError('The USB Chrome is running or has an unsaved session on this computer: '
                           'close it, run the launcher once so it saves, then import.')
    if dst.exists() and any(dst.iterdir()):
        if not force:
            say('The stick already has a %s profile at %s. Use --import --force to replace it.' % (OS_KEY, dst))
            return 1
        say('Removing the old profile on the stick...')
        shutil.rmtree(dst)
    if not IS_WIN and os.path.lexists(str(src.parent / 'SingletonLock')):
        say('Note: Chrome is running on this computer; close it first for a clean copy.')
    say('Copying %s\n     -> %s' % (src, dst))
    files, dirs = scan(src.parent, only='Default')
    for d in sorted(dirs):
        (usb_dir / 'User Data' / d).mkdir(parents=True, exist_ok=True)
    copied, failed = 0, 0
    for rel in files:
        try:
            copy_file(src.parent / rel, usb_dir / 'User Data' / rel)
            copied += 1
        except OSError:
            failed += 1
    meta['generation'] = meta.get('generation', 0) + 1
    meta['imported_from'] = '%s (%s)' % (socket.gethostname(), stamp())
    write_json(usb_dir / META_FILE, meta)
    say('Done: %d files copied, %d could not be read (caches are never copied).' % (copied, failed))
    say('Bookmarks, extensions, history and settings come across. Saved logins are encrypted with a key '
        'of this computer, so most sites ask you to sign in once in the USB Chrome.')
    return 0


def status(root):
    usb_dir = os_dir(root)
    meta = read_json(usb_dir / META_FILE)
    files, _ = scan(usb_dir / 'User Data')
    say('Profile:   %s (%s)' % (usb_dir, 'exists' if files else
                                 'new: first saved there when the USB Chrome closes' if meta else 'not created yet'))
    if files:
        say('Size:      %.1f MB in %d files' % (sum(s for s, _ in files.values()) / 1048576.0, len(files)))
    for k in ('profile_id', 'generation', 'saved_at', 'saved_on', 'saving', 'imported_from'):
        if k in meta:
            say('%-10s %s' % (k + ':', meta[k]))
    if WORKING_COPY and meta.get('profile_id'):
        work = find_work(meta['profile_id'])
        if work is None:
            say('In use:    no')
        else:
            running = chrome_pids(work / 'User Data')
            say('In use:    %s (working copy %s)' % ('yes, Chrome running' if running else 'no - unsaved leftover, '
                                                       'the next launch saves it', work))
        say('Log:       %s' % log_path(meta['profile_id']))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description='Run Chrome with the profile kept on this USB stick.')
    p.add_argument('url', nargs='?', help='page to open (optional)')
    p.add_argument('--import', dest='import_profile', action='store_true',
                   help="copy this computer's own Chrome profile (Default) to the stick")
    p.add_argument('--force', action='store_true', help='with --import: replace the profile on the stick')
    p.add_argument('--wait', action='store_true', help='stay in this terminal until Chrome closes')
    p.add_argument('--chrome', metavar='PATH', help='Chrome/Chromium executable (default: the installed one)')
    p.add_argument('--status', action='store_true', help='show the profile on the stick and whether it is in use')
    p.add_argument('--chrome-arg', action='append', default=[], metavar='ARG', help=argparse.SUPPRESS)
    p.add_argument('--no-notify', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--_watch', nargs=2, metavar=('WORK', 'SESSION'), help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    if args._watch:
        return watch(Path(args._watch[0]), args._watch[1], not args.no_notify)
    root = usb_root()
    try:
        if args.status:
            return status(root)
        if args.import_profile:
            return import_profile(root, args.force)
        chrome = find_chrome(root, args.chrome)
        if WORKING_COPY:
            return launch_working_copy(root, chrome, args)
        return launch_direct(root, chrome, args)
    except (OSError, RuntimeError) as e:
        say('Error: %s' % e)
        return 1


if __name__ == '__main__':
    sys.exit(main())
