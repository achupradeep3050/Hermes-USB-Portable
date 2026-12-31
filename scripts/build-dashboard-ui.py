#!/usr/bin/env python3
"""Build the Hermes dashboard web UI off the drive, then install the finished static files on it.

`hermes dashboard` builds its UI on first use with pnpm inside src/hermes-agent/node_modules, and
pnpm lays node_modules out as symlinks. A Linux exFAT stick cannot hold symlinks ("Failed to create
symlink ... Operation not permitted"), so the first dashboard start failed there and the launcher
gave up after 120 s. This helper copies only what the web build reads into a private temp dir on
local disk, runs Hermes' own two build steps there (pnpm's store too, so nothing heavy is written
to the stick) and installs hermes_cli/web_dist (a few MB of static files, used by every OS
afterwards) on the drive.

Run it with the portable venv's Python and HERMES_HOME=data, as launch.sh does:
    python scripts/build-dashboard-ui.py <drive root> [--force]
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

# What scripts/build/node-deps.mjs and web.mjs read: the root manifests and lockfile (every
# top-level file), pm/lock.json (the pnpm pin), the build scripts and the two frontends with their
# workspace packages (web -> apps/shared; ui-tui -> ui-tui/packages/*, apps/shared).
FULL_DIRS = ('pm', 'scripts', 'web', 'ui-tui', 'apps/shared')
# The other workspace members: pnpm checks their manifests against the lockfile.
MANIFEST_ONLY = ('apps/bootstrap-installer', 'apps/desktop', 'tests-js')
SKIP_DIRS = {'node_modules', '__pycache__', '.cache'}
NEED_FREE = 3 * 1024 ** 3   # node_modules + pnpm store + build output, with room to spare


def say(msg):
    print(msg, flush=True)


def copy_tree(src, dst):
    """Plain-file copy (no symlinks, no metadata: exFAT refuses chmod)."""
    n = 0
    for cur, dirs, files in os.walk(str(src)):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(cur, d))]
        rel = os.path.relpath(cur, str(src))
        out = Path(dst) if rel == '.' else Path(dst) / rel
        out.mkdir(parents=True, exist_ok=True)
        for f in files:
            p = os.path.join(cur, f)
            if os.path.isfile(p) and not os.path.islink(p):
                shutil.copyfile(p, str(out / f))
                n += 1
    return n


def stage_sources(src, stage):
    n = 0
    for p in src.iterdir():
        if p.is_file() and not p.is_symlink():
            shutil.copyfile(str(p), str(stage / p.name))
            n += 1
    for d in FULL_DIRS:
        if (src / d).is_dir():
            n += copy_tree(src / d, stage / d)
    for d in MANIFEST_ONLY:
        if (src / d / 'package.json').is_file():
            (stage / d).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(src / d / 'package.json'), str(stage / d / 'package.json'))
            n += 1
    (stage / 'hermes_cli').mkdir(exist_ok=True)
    return n


def local_temp(root):
    """The writable temp dir with the most room, never one on the drive itself."""
    best, best_free = None, -1
    for c in (os.environ.get('HERMES_PORTABLE_BUILD_TMP'), '/tmp', os.environ.get('TMPDIR'),
              tempfile.gettempdir()):
        if not c or not os.path.isdir(c) or not os.access(c, os.W_OK):
            continue
        rc = Path(c).resolve()
        if rc == root or root in rc.parents:
            continue
        st = os.statvfs(c)
        free = st.f_bavail * st.f_frsize
        if free > best_free:
            best, best_free = c, free
    if best is None or best_free < NEED_FREE:
        raise RuntimeError('no local temp dir with %d GB free for the build' % (NEED_FREE >> 30))
    return best


def install(built, dist):
    """Copy the built UI onto the drive beside the old one, then swap it in."""
    tmp = dist.with_name(dist.name + '.partial')
    old = dist.with_name(dist.name + '.old')
    shutil.rmtree(str(tmp), ignore_errors=True)
    n = copy_tree(built, tmp)
    shutil.rmtree(str(old), ignore_errors=True)
    if dist.exists():
        os.replace(str(dist), str(old))
    os.replace(str(tmp), str(dist))
    shutil.rmtree(str(old), ignore_errors=True)
    if hasattr(os, 'sync'):
        os.sync()
    return n


def main(argv):
    args = [a for a in argv if not a.startswith('--')]
    if len(args) != 1:
        say(__doc__)
        return 2
    root = Path(args[0]).resolve()
    src = root / 'src' / 'hermes-agent'
    dist = src / 'hermes_cli' / 'web_dist'
    if (dist / 'index.html').is_file() and '--force' not in argv:
        say('Dashboard UI already built: %s' % dist)
        return 0
    if not (src / 'web' / 'package.json').is_file():
        say('No Hermes source with a web UI at %s' % src)
        return 1
    t0 = time.time()
    stage = None
    try:
        stage = Path(tempfile.mkdtemp(prefix='hermes-dashboard-build-', dir=local_temp(root)))
        n = stage_sources(src, stage)
        say('  staged %d source files in %s (%.0f s)' % (n, stage, time.time() - t0))
        from hermes_cli.source_build import build_source_web, prepare_launch_dependencies, source_build_env
        env = source_build_env()
        for name in ('store', 'cache', 'state'):
            env['pnpm_config_%s_dir' % name] = str(stage / '.pnpm' / name)
        prepare_launch_dependencies(stage, env=env)
        build_source_web(stage, env=env)
        built = stage / 'hermes_cli' / 'web_dist'
        if not (built / 'index.html').is_file():
            raise RuntimeError('the build finished without hermes_cli/web_dist/index.html')
        n = install(built, dist)
        size = sum(f.stat().st_size for f in dist.rglob('*') if f.is_file())
        say('Dashboard UI installed on the drive: %d files, %.1f MB (%.0f s in all)'
            % (n, size / 1048576.0, time.time() - t0))
        return 0
    except Exception as e:   # noqa: BLE001 - every failure is reported as a failed build
        say('Dashboard UI build failed: %s' % e)
        return 1
    finally:
        if stage is not None:
            shutil.rmtree(str(stage), ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
