#!/usr/bin/env python3
"""Tests for scripts/safe-eject.sh on a FAKE drive root (never a real stick; --dry-run, nothing is ejected).

usage: python3 scripts/tests/test_safe_eject.py
 - the USB Chrome open / starting / saving: refused with exit 10 before anything is stopped or written;
   interactively the reason stays on screen until Enter (the menu clears the screen on return)
 - an unsaved leftover: warned, the eject goes on
 - the dashboard is stopped BEFORE the gateway, both with HERMES_HOME pinned to the drive's data/ even when the
   caller's HERMES_HOME points elsewhere (a bare `hermes` outside the launcher is the host's)
 - a dashboard that cannot be stopped: warned, the eject goes on
 - with the REAL chrome-launcher: no profile -> goes on; a save in progress (lock held + saving mark) -> refused
"""
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True   # run from the drive: no __pycache__ on the stick
REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'safe-eject.sh'
LAUNCHER = REPO / 'chrome-launcher' / 'launch-chrome.py'
BASH = os.environ.get('TEST_BASH', 'bash')
RES = {'pass': 0, 'fail': 0}

FAKE_LAUNCHER = """#!/usr/bin/env python3
import os
print('Profile:   /x (exists)')
if os.environ.get('FAKE_USE'):
    print('In use:    ' + os.environ['FAKE_USE'])
print('Log:       /x.log')
"""
FAKE_HERMES = """#!/bin/sh
printf '%s|%s\\n' "$HERMES_HOME" "$*" >> "$FAKE_REC"
case "$*" in "dashboard --stop") exit "${FAKE_DASH_RC:-0}";; esac
exit 0
"""


def check(ok, what):
    RES['pass' if ok else 'fail'] += 1
    print(('PASS ' if ok else 'FAIL ') + what, flush=True)


def make_root(tmp, real_launcher=False):
    root = tmp / 'DRIVE'
    (root / 'scripts').mkdir(parents=True)
    shutil.copy(str(SCRIPT), str(root / 'scripts' / 'safe-eject.sh'))
    (root / 'chrome-launcher').mkdir()
    lp = root / 'chrome-launcher' / 'launch-chrome.py'
    if real_launcher:
        shutil.copy(str(LAUNCHER), str(lp))
    else:
        lp.write_text(FAKE_LAUNCHER)
    (root / 'Brain').mkdir()
    (root / 'Brain' / 'log.md').write_text('# log\n')
    (root / 'Brain' / 'a.md').write_text('see [[log]]\n')
    (root / 'data').mkdir()
    fb = tmp / 'bin'
    fb.mkdir()
    (fb / 'hermes').write_text(FAKE_HERMES)
    (fb / 'hermes').chmod(0o755)
    return root, fb


def env_for(tmp, fb, **extra):
    env = {'PATH': '%s:/usr/bin:/bin:/usr/sbin:/sbin' % fb, 'HOME': str(tmp), 'LANG': 'C',
           'HERMES_HOME': '/somewhere/else', 'FAKE_REC': str(tmp / 'rec.txt')}
    env.update(extra)
    return env


def run(root, env, *args):
    p = subprocess.run([BASH, str(root / 'scripts' / 'safe-eject.sh')] + list(args), env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout + p.stderr


def calls(tmp):
    f = tmp / 'rec.txt'
    return f.read_text().splitlines() if f.exists() else []


def case(use, **extra):
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, fb = make_root(tmp)
        rc, out = run(root, env_for(tmp, fb, FAKE_USE=use, **extra), '--dry-run', '--yes')
        return rc, out, calls(tmp), (root / 'Brain' / 'log.md').read_text(), str(root / 'data')


for use, label in (('yes, Chrome running (working copy /tmp/w)', 'open'),
                   ('starting (copying the profile from the stick; working copy /tmp/w)', 'starting'),
                   ('saving to the stick now (since 2026-12-31 20:15:00) - do not unplug it (working copy /tmp/w)', 'saving')):
    rc, out, c, log, _ = case(use)
    check(rc == 10 and not c and log == '# log\n' and 'eject again' in out,
          'USB Chrome %s: refused (rc %d), nothing stopped or written, says why' % (label, rc))

rc, out, c, log, data = case('no - unsaved leftover, the next launch saves it (working copy /tmp/w)')
check(rc == 0 and 'not on the stick yet' in out and len(c) == 2, 'unsaved leftover: warned, the eject goes on (rc %d)' % rc)

rc, out, c, log, data = case('no')
check(rc == 0 and c == ['%s|dashboard --stop' % data, '%s|gateway stop' % data],
      'dashboard stopped before the gateway, both pinned to the drive data/ (%s)' % c)
check('Safe-eject' in log and 'DRY RUN complete' in out, 'then the usual save + organise + dry-run steps run')

rc, out, c, log, data = case('', FAKE_DASH_RC='1')
check(rc == 0 and 'Could not stop the dashboard' in out and c[-1] == '%s|gateway stop' % data,
      'no "In use" line + a dashboard that will not stop: warned, the eject goes on')

# interactive: the refusal stays on screen until Enter
with tempfile.TemporaryDirectory() as t:
    tmp = Path(t)
    root, fb = make_root(tmp)
    import pty
    master, slave = pty.openpty()
    p = subprocess.Popen([BASH, str(root / 'scripts' / 'safe-eject.sh')], stdin=slave, stdout=slave, stderr=slave,
                         env=env_for(tmp, fb, FAKE_USE='yes, Chrome running (working copy /tmp/w)'), close_fds=True)
    os.close(slave)
    buf, sent, t0 = b'', False, time.time()
    while time.time() - t0 < 60:
        r, _, _ = select.select([master], [], [], 0.3)
        if r:
            try:
                buf += os.read(master, 4096)
            except OSError:
                break
        if not sent and b'Press Enter to return to the menu' in buf:
            waited_alive = p.poll() is None
            os.write(master, b'\n')
            sent = True
        if p.poll() is not None and not r:
            break
    try:
        rc = p.wait(10)
    except subprocess.TimeoutExpired:   # e.g. sitting at "Proceed? [y/N]" instead of refusing
        p.kill()
        p.wait()
        rc = None
    os.close(master)
    check(sent and waited_alive and rc == 10 and b'The USB Chrome is open' in buf,
          'interactive refusal: the reason waits for Enter, then rc 10 back to the menu')

# the REAL launcher's --status strings drive the same decisions
sys.path.insert(0, str(LAUNCHER.parent))
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location('lc', str(LAUNCHER))
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)
with tempfile.TemporaryDirectory() as t:
    tmp = Path(t)
    root, fb = make_root(tmp, real_launcher=True)
    rc, out = run(root, env_for(tmp, fb), '--dry-run', '--yes')
    check(rc == 0 and len(calls(tmp)) == 2, 'real launcher, no USB Chrome profile yet: the eject goes on (rc %d)' % rc)
if lc.WORKING_COPY:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        root, fb = make_root(tmp, real_launcher=True)
        pid = 'ejtest' + uuid.uuid4().hex[:6]
        d = lc.os_dir(root)
        (d / 'User Data' / 'Default').mkdir(parents=True)
        (d / lc.META_FILE).write_text(json.dumps({'profile_id': pid, 'generation': 0,
                                                  'saving': {'host': 'pc', 'since': '2026-12-31 20:15:00'}}))
        base = lc.runtime_dirs()[0]
        work = lc.private_dir(base / lc.work_name(pid))
        (work / 'User Data').mkdir()
        (work / 'state.json').write_text('{"session": "x"}')
        lock = base / (lc.work_name(pid) + '.lock')
        holder = subprocess.Popen([sys.executable, '-c', 'import fcntl, os, sys, time\n'
                                   'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n'
                                   'fcntl.flock(fd, fcntl.LOCK_EX); print("held", flush=True); time.sleep(60)',
                                   str(lock)], stdout=subprocess.PIPE, text=True)
        try:
            holder.stdout.readline()
            rc, out = run(root, env_for(tmp, fb), '--dry-run', '--yes')
            check(rc == 10 and not calls(tmp) and 'still saving' in out,
                  'real launcher during a save (lock held + saving mark): refused (rc %d)' % rc)
        finally:
            holder.kill()
            holder.wait()
            shutil.rmtree(str(work), ignore_errors=True)
            for f in (lock,):
                try:
                    f.unlink()
                except OSError:
                    pass

# ---------------------------------------------------------------- the real eject path, with fake eject tools
FAKE_EJECT_TOOL = """#!/bin/sh
# fake udisksctl / diskutil: busy while $FAKE_BUSY exists; records each call and whether the launcher menu still runs
la=gone
[ -n "$FAKE_LAUNCHER_PID" ] && kill -0 "$FAKE_LAUNCHER_PID" 2>/dev/null && la=alive
echo "$(basename "$0") $1 launcher=$la" >> "$FAKE_REC_EJECT"
case "$1" in
    unmount|eject) [ -e "$FAKE_BUSY" ] && exit 1; exit 0 ;;
    *) exit 0 ;;
esac
"""
FAKE_NOTIFIER = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_REC_NOTIFY"
exit 0
"""
FAKE_LAUNCH_SH = """#!/bin/bash
# stands in for the launcher menu: runs the eject, then (like menu_eject) says goodbye and exits a moment later
export FAKE_LAUNCHER_PID=$$
bash "$(dirname "$0")/scripts/safe-eject.sh" --yes
echo "Goodbye!"
sleep 3
"""
TOOL = 'diskutil' if sys.platform == 'darwin' else 'udisksctl'
NOTIFIER = 'osascript' if sys.platform == 'darwin' else 'notify-send'


def real_eject(tmp, wait, free_after=None, via_launcher=True, tmpdir_on_drive=False):
    root, fb = make_root(tmp)
    for name, body in ((TOOL, FAKE_EJECT_TOOL), (NOTIFIER, FAKE_NOTIFIER)):
        (fb / name).write_text(body)
        (fb / name).chmod(0o755)
    (root / 'launch.sh').write_text(FAKE_LAUNCH_SH)
    (root / 'launch.sh').chmod(0o755)
    td = (root / 'data' / 'cache') if tmpdir_on_drive else (tmp / 'tmpdir')
    td.mkdir(parents=True)
    busy = tmp / 'busy'
    busy.write_text('x')
    env = env_for(tmp, fb, TMPDIR=str(td), HERMES_EJECT_WAIT=str(wait), FAKE_BUSY=str(busy),
                  FAKE_REC_EJECT=str(tmp / 'eject.txt'), FAKE_REC_NOTIFY=str(tmp / 'notify.txt'))
    if shutil.which(TOOL, path=env['PATH']) != str(fb / TOOL):   # never let a test reach the real eject tool
        raise SystemExit('the fake %s does not shadow the real one: refusing to run' % TOOL)
    cmd = [BASH, str(root / 'launch.sh')] if via_launcher else [BASH, str(root / 'scripts' / 'safe-eject.sh'), '--yes']
    t0 = time.time()
    p = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if free_after is not None:
        time.sleep(max(0.0, free_after - (time.time() - t0)))
        busy.unlink()
    where = Path('/tmp') if tmpdir_on_drive else td
    deadline = time.time() + wait + 40
    while time.time() < deadline and list(where.glob('hermes-eject.*/eject.sh')):
        time.sleep(0.5)
    logs = sorted(where.glob('hermes-eject.*/eject.log'), key=lambda f: f.stat().st_mtime)
    log = logs[-1].read_text() if logs else ''
    rec = (tmp / 'eject.txt').read_text().splitlines() if (tmp / 'eject.txt').exists() else []
    notes = (tmp / 'notify.txt').read_text().splitlines() if (tmp / 'notify.txt').exists() else []
    on_drive = list((root / 'data' / 'cache').glob('hermes-eject.*')) if tmpdir_on_drive else []
    if tmpdir_on_drive:   # only what this test made: a real eject's log in /tmp must survive
        for d in logs:
            if d.stat().st_mtime >= t0 - 1:
                shutil.rmtree(str(d.parent), ignore_errors=True)
    return p.returncode, p.stdout + p.stderr, rec, notes, log, on_drive


with tempfile.TemporaryDirectory() as t:
    rc, out, rec, notes, log, _ = real_eject(Path(t), wait=40, free_after=8)
    tries = [r for r in rec if r.split()[1] in ('unmount', 'eject')]
    check(bool(tries) and all(r.endswith('launcher=gone') for r in tries),
          'real eject: no unmount try while the launcher menu still runs (%s)' % tries[:2])
    check(len(tries) >= 2 and 'ejected' in ' '.join(notes) and ('Safe to remove' in log or 'ejected' in log)
          and (TOOL == 'diskutil' or any(r.split()[1] == 'power-off' for r in rec)),
          'real eject: retries while busy, then ejects (+ power-off) and notifies "ejected" (%d tries)' % len(tries))
    check(rc == 0 and 'ejects by itself' in out and 'notification' in out,
          'real eject: tells the user to close what still uses the stick and to wait for the notification')
with tempfile.TemporaryDirectory() as t:
    rc, out, rec, notes, log, _ = real_eject(Path(t), wait=3, via_launcher=False)
    check('NOT ejected' in ' '.join(notes) and 'Could not eject' in log,
          'still busy after HERMES_EJECT_WAIT: "NOT ejected" notification + log (%s)' % notes)
    if TOOL == 'udisksctl':
        check(len(log.strip().splitlines()) >= 2, 'Linux: the log lists what still uses the stick')
with tempfile.TemporaryDirectory() as t:
    rc, out, rec, notes, log, on_drive = real_eject(Path(t), wait=10, free_after=1, via_launcher=False,
                                                    tmpdir_on_drive=True)
    check(not on_drive and 'ejected' in ' '.join(notes),
          'TMPDIR on the drive: the helper still goes to /tmp (on the drive it would hold it)')
print('RESULT pass=%d fail=%d' % (RES['pass'], RES['fail']))
sys.exit(1 if RES['fail'] else 0)
