#!/usr/bin/env python3
"""Unit tests for the USB Chrome launcher's save path (no Chrome, no real notifications).

usage: python3 chrome-launcher/tests/test_save_order.py [path to launch-chrome.py]   (default: ../launch-chrome.py)
 1. order: the "saving" mark is written and flushed before any profile file changes; the files are
    flushed before the save is marked done; that is flushed before the working copy is deleted.
 2. a saver killed mid-save, or a failed save, leaves the mark (generation unchanged) and the working
    copy; the next finalize completes it and the stick then matches the working copy byte for byte.
 3. a slow save shows "saving..." (kept) and the result replaces it; a fast save shows only "saved".
 4. --status: "saving to the stick now" while a save holds the lock; "did not finish" after a crash.
 5. a launch waiting for the lock says why, then gets it; a free lock says nothing.
 6. notify(): -p / -t 0 / -r with libnotify >= 0.7.9, a plain call on an old notify-send (fake binary).
"""
import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True   # run from the drive: no __pycache__ on the stick
LAUNCHER = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[1] / 'launch-chrome.py')
spec = importlib.util.spec_from_file_location('lc', LAUNCHER)
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)

RES = {'pass': 0, 'fail': 0}


def check(ok, what):
    RES['pass' if ok else 'fail'] += 1
    print(('PASS ' if ok else 'FAIL ') + what, flush=True)


REAL = {k: getattr(lc, k) for k in ('save_back', 'sync_disks', 'write_json', 'notify', 'copy_file')}


def restore():
    for k, v in REAL.items():
        setattr(lc, k, v)
    lc.SLOW_SAVE_NOTICE = 5.0


def setup(tmp, nfiles=6):
    usb_dir = tmp / 'STICK' / 'chrome-profile' / lc.OS_KEY
    usb_udd = usb_dir / 'User Data'
    (usb_udd / 'Default').mkdir(parents=True)
    pid = 'utest' + uuid.uuid4().hex[:7]
    lc.write_json(usb_dir / lc.META_FILE, {'profile_id': pid, 'generation': 0})
    work = tmp / lc.work_name(pid)
    wudd = work / 'User Data'
    (wudd / 'Default').mkdir(parents=True)
    lc.write_json(work / 'manifest.json', lc.copy_in(usb_udd, wudd))
    for i in range(nfiles):                      # what "Chrome" changed this session
        (wudd / 'Default' / ('file%d' % i)).write_bytes(os.urandom(2048))
    (wudd / 'Local State').write_text('{}')
    state = {'session': 's1', 'usb_dir': str(usb_dir), 'profile_id': pid, 'base_generation': 0, 'label': 'STICK'}
    lc.write_json(work / 'state.json', state)
    return usb_dir, work, state


def meta(usb_dir):
    return lc.read_json(usb_dir / lc.META_FILE)


def snapshot(udd):
    files, _ = lc.scan(udd)
    return {r: (udd / r).read_bytes() for r in files}


def quiet(fn, *a, **k):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        r = fn(*a, **k)
    return r, out.getvalue()


def t_order():
    with tempfile.TemporaryDirectory() as t:
        usb_dir, work, state = setup(Path(t))
        ev = []

        def wj(path, data):
            if Path(path).name == lc.META_FILE:
                ev.append(('mark' if data.get('saving') else 'done', data.get('generation')))
            REAL['write_json'](path, data)

        def sb(*a):
            m = meta(usb_dir)
            ev.append(('files', bool(m.get('saving')), m.get('generation')))
            return REAL['save_back'](*a)

        lc.write_json, lc.save_back = wj, sb
        lc.sync_disks = lambda: ev.append(('flush', work.exists()))
        try:
            ok, _ = quiet(lc.finalize, work, state, False)
        finally:
            restore()
        want = [('mark', 0), ('flush', True), ('files', True, 0), ('flush', True), ('done', 1), ('flush', True)]
        check(ok is True, 'order: the save completes')
        check(ev == want, 'order: mark > flush > files > flush > done > flush, copy kept until then (%s)' % ev)
        m = meta(usb_dir)
        check(m.get('generation') == 1 and 'saving' not in m and bool(m.get('saved_at')),
              'order: the stick says generation 1, no saving mark, saved_at set')
        check(not work.exists(), 'order: the working copy is deleted after the last flush')


class Killed(BaseException):
    pass


def t_interrupted():
    with tempfile.TemporaryDirectory() as t:
        usb_dir, work, state = setup(Path(t), nfiles=8)
        before = snapshot(work / 'User Data')
        n = {'c': 0}

        def cf(src, dst):
            n['c'] += 1
            if n['c'] == 4:
                raise Killed()
            REAL['copy_file'](src, dst)

        lc.copy_file = cf
        try:
            quiet(lc.finalize, work, state, False)
            killed = False
        except Killed:
            killed = True
        finally:
            restore()
        m = meta(usb_dir)
        check(killed and bool(m.get('saving')) and m.get('generation') == 0,
              'killed mid-save: the stick keeps the saving mark and generation 0')
        check(work.exists(), 'killed mid-save: the working copy is kept')
        ok, _ = quiet(lc.finalize, work, state, False)
        m = meta(usb_dir)
        check(ok is True and m.get('generation') == 1 and 'saving' not in m,
              'next launch: the leftover is saved (generation 1, mark cleared)')
        check(snapshot(usb_dir / 'User Data') == before, 'next launch: the stick matches the working copy byte for byte')

    with tempfile.TemporaryDirectory() as t:
        usb_dir, work, state = setup(Path(t))

        def cf(src, dst):
            if src.name == 'file2':
                raise OSError(28, 'No space left on device')
            REAL['copy_file'](src, dst)

        lc.copy_file = cf
        try:
            ok, out = quiet(lc.finalize, work, state, False)
        finally:
            restore()
        m = meta(usb_dir)
        check(ok is False and bool(m.get('saving')) and m.get('generation') == 0 and work.exists()
              and 'did not complete' in out, 'a file that cannot be written: not marked done, copy kept')
        ok, _ = quiet(lc.finalize, work, state, False)
        check(ok is True and meta(usb_dir).get('generation') == 1, 'and the next launch completes that save')


def t_notices():
    calls = []

    def fake(title, body, replace=None, keep=False):
        calls.append((title, replace, keep))
        return '42'

    def slow_save_back(*a):
        time.sleep(0.6)
        return REAL['save_back'](*a)

    with tempfile.TemporaryDirectory() as t:
        usb_dir, work, state = setup(Path(t))
        lc.notify, lc.save_back, lc.SLOW_SAVE_NOTICE = fake, slow_save_back, 0.2
        try:
            ok, out = quiet(lc.finalize, work, state, True)
        finally:
            restore()
        check(ok and calls == [('USB Chrome: saving to the stick...', None, True), ('USB Chrome: profile saved', '42', False)],
              'slow save: "saving..." stays up, then "profile saved" replaces it (%s)' % calls)
        check('still saving' in out and 'do not unplug' in out, 'slow save: the log says it is still saving')
    del calls[:]
    with tempfile.TemporaryDirectory() as t:
        usb_dir, work, state = setup(Path(t))
        lc.notify = fake
        try:
            ok, out = quiet(lc.finalize, work, state, True)
        finally:
            restore()
        check(ok and calls == [('USB Chrome: profile saved', None, False)] and 'still saving' not in out,
              'fast save: only "profile saved" (%s)' % calls)
    del calls[:]
    with tempfile.TemporaryDirectory() as t:
        usb_dir, work, state = setup(Path(t))

        def broken(*a):
            time.sleep(0.6)
            raise OSError(5, 'Input/output error')

        lc.notify, lc.save_back, lc.SLOW_SAVE_NOTICE = fake, broken, 0.2
        try:
            ok, out = quiet(lc.finalize, work, state, True)
        finally:
            restore()
        check(ok is False and calls == [('USB Chrome: saving to the stick...', None, True),
                                        ('USB Chrome: profile NOT fully saved', '42', False)]
              and bool(meta(usb_dir).get('saving')) and work.exists() and 'the save stopped' in out,
              'failed slow save: "NOT fully saved" replaces "saving...", mark and copy kept (%s)' % calls)


def t_status():
    base = lc.runtime_dirs()[0]
    pid = 'utest' + uuid.uuid4().hex[:7]
    work = base / lc.work_name(pid)
    with tempfile.TemporaryDirectory() as t:
        root = Path(t) / 'STICK'
        usb_dir = lc.os_dir(root)
        (usb_dir / 'User Data' / 'Default').mkdir(parents=True)
        lc.write_json(usb_dir / lc.META_FILE, {'profile_id': pid, 'generation': 0,
                                               'saving': {'host': 'pc1', 'since': '2026-12-31 20:15:00'}})
        lc.private_dir(work)
        (work / 'User Data').mkdir()
        lc.write_json(work / 'state.json', {'session': 'x'})
        try:
            with lc.ProfileLock(pid):
                _, out = quiet(lc.status, root)
            check('In use:    saving to the stick now (since 2026-12-31 20:15:00) - do not unplug it' in out,
                  'status during a save: "saving to the stick now - do not unplug it"')
            _, out = quiet(lc.status, root)
            check('unsaved leftover' in out and 'did not finish; the next launch on this computer finishes it' in out,
                  'status after a killed save: leftover + "did not finish" note')
            m = lc.read_json(usb_dir / lc.META_FILE)
            m.pop('saving')
            lc.write_json(usb_dir / lc.META_FILE, m)
            with lc.ProfileLock(pid):
                _, out = quiet(lc.status, root)
            check('In use:    starting' in out, 'status while a launch copies in: "starting"')
        finally:
            shutil.rmtree(str(work), ignore_errors=True)
            with contextlib.suppress(OSError):
                (base / (lc.work_name(pid) + '.lock')).unlink()


def t_wait():
    base = lc.runtime_dirs()[0]
    pid = 'utest' + uuid.uuid4().hex[:7]
    got, held = {}, threading.Event()

    def holder():
        with lc.ProfileLock(pid):
            held.set()
            time.sleep(0.8)
            got['releasing'] = time.time()

    th = threading.Thread(target=holder)
    th.start()
    held.wait(5)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        with lc.ProfileLock(pid, wait_msg='WAITING-FOR-SAVE'):
            got['acquired'] = time.time()
    th.join()
    check('WAITING-FOR-SAVE' in out.getvalue() and got['acquired'] >= got['releasing'],
          'a launch blocked by a save says why it waits, and goes on once the save lets go')
    _, txt = quiet(lambda: lc.ProfileLock(pid, wait_msg='WAITING-FOR-SAVE').__enter__().__exit__())
    check('WAITING' not in txt, 'a free lock: no waiting message')
    with contextlib.suppress(OSError):
        (base / (lc.work_name(pid) + '.lock')).unlink()


def t_notify_send():
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        rec = d / 'rec.txt'
        fake = d / 'notify-send'
        fake.write_text('#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s"\n'
                        'if [ -n "$FAKE_OLD" ]; then case " $* " in *" -p "*) echo "Unknown option -p" >&2; exit 1;; esac; fi\n'
                        'case " $* " in *" -p "*) echo 17;; esac\nexit 0\n' % rec)
        fake.chmod(0o755)
        old_path = os.environ['PATH']
        os.environ['PATH'] = '%s:%s' % (d, old_path)
        saved = (lc.IS_LINUX, lc.IS_MAC)
        lc.IS_LINUX, lc.IS_MAC = True, False
        try:
            a = lc.notify('T1', 'B1', keep=True)
            b = lc.notify('T2', 'B2', replace=a)
            os.environ['FAKE_OLD'] = '1'
            c = lc.notify('T3', 'B3', replace='17')
        finally:
            os.environ['PATH'] = old_path
            os.environ.pop('FAKE_OLD', None)
            lc.IS_LINUX, lc.IS_MAC = saved
        lines = rec.read_text().splitlines()
        check(a == '17' and '-p' in lines[0].split() and '-t 0' in lines[0] and '-r' not in lines[0].split(),
              'notify-send: "saving..." asks for an id and no expiry (%s)' % lines[0])
        check(b == '17' and '-r 17' in lines[1] and '-t' not in lines[1].split(),
              'notify-send: "saved" replaces that id and expires normally (%s)' % lines[1])
        check(c is None and len(lines) == 4 and '-p' not in lines[3].split() and lines[3].endswith('T3 B3'),
              'old notify-send without -p/-r: a plain notification (%s)' % lines[2:])


for test in (t_order, t_interrupted, t_notices, t_status, t_wait, t_notify_send):
    try:
        test()
    except Exception as e:   # noqa: BLE001
        check(False, '%s crashed: %r' % (test.__name__, e))
        restore()
left = list(lc.runtime_dirs()[0].glob('hermes-usb-chrome-utest*'))
check(not left, 'no test leftovers in %s' % lc.runtime_dirs()[0])
print('RESULT pass=%d fail=%d' % (RES['pass'], RES['fail']))
sys.exit(1 if RES['fail'] else 0)
