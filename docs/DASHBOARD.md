# Hermes Dashboard (web UI)

A browser dashboard for managing Hermes — model/provider config, API keys,
sessions, and an in-browser chat — served locally by hermes-agent (FastAPI
backend + a pre-built Vite/React single-page app).

## How to open it

1. Launch Hermes (`./launch.sh`).
2. Press **`D`** → **Open Dashboard**.
3. **First time with a Hermes release only:** the launcher builds the dashboard UI
   (~2 minutes; it downloads its web packages). See below for why this happens off the drive.
4. The launcher starts the server in the background, **waits until it answers**
   (a cold start off the USB takes ~30-90 s) and opens it **signed in** in this
   computer's default browser. If the server stops while starting, the launcher
   says so at once and shows the last lines of `data/logs/dashboard.log`.
5. The server keeps running in the background: press **`D`** again to open another
   signed-in tab, stop it with **`hermes dashboard --stop`**.

### Signed in through a one-use link

Hermes v1.1.x serves no credential in its pages: the plain address
`http://127.0.0.1:9139` only shows "Open Hermes from your terminal". Running
`hermes dashboard` while the server runs attaches to it, mints a **one-use launch
link** and opens it through a user-only page in `data/webapp/`, so the link never
appears in a process list. The launcher does exactly that; by hand:

```sh
hermes dashboard --skip-build --port 9139    # attaches to the running server and opens a signed-in tab
```

On Linux the launcher hands the page to `scripts/host-browser.sh`, which opens it
with the user's own `HOME`: with the drive's `HOME` (`.cache/unix-home`) `xdg-open`
finds no default browser and falls back to the system one (Firefox on Fedora/XFCE)
with a fresh profile on the stick.

Equivalent CLI: `hermes dashboard --skip-build --no-open` (start in the background),
`hermes dashboard --stop` (stop), `hermes dashboard --status` (list running).

## What runs, and where it lives on the drive

| Piece | Location | Persisted on USB? |
|-------|----------|-------------------|
| Frontend (built SPA, ~7 MB) | `src/hermes-agent/hermes_cli/web_dist/` | ✅ yes (gitignored) |
| Frontend build (deps, pnpm store) | a temp dir on the computer's local disk | ❌ removed after the build |
| Backend (`fastapi`/`uvicorn`) | the venv, via `hermes-agent[all]` | ✅ reinstalled on every venv rebuild |

The launcher always serves the pre-built SPA with **`--skip-build`**. When it is
missing (a new Hermes release, a fresh drive), it runs
`scripts/build-dashboard-ui.py` first. That script copies only what the web build
reads into a private temp dir on local disk, runs Hermes' own two build steps
there and installs `hermes_cli/web_dist` on the drive. It builds off the drive
because pnpm lays `node_modules` out as symlinks, which a Linux exFAT stick cannot
hold: Hermes' in-place build failed with `Failed to create symlink ... Operation
not permitted`, and the server never came up.

### Rebuilding the frontend (after a hermes-agent sync)

```sh
python scripts/build-dashboard-ui.py "$PWD" --force    # from the drive root, inside ./launch.sh's environment
```

Or delete `src/hermes-agent/hermes_cli/web_dist/` and press **`D`**.
Do not run plain `hermes dashboard` (without `--skip-build`) from the drive on
Linux: it tries the in-place build again.

## Security

- Bound to **`127.0.0.1` only** — never reachable from the network by default.
- Pages carry no credential; a browser tab signs in once through a one-use launch
  link (above), and every sensitive `/api/*` call is checked against that session.
- Do **not** pass `--insecure` (binds to non-loopback) on an untrusted network —
  it would expose your API keys.

## Port

Default **9139** on the drive (Hermes itself defaults to 9119; the portable stays off it so it never collides with a Hermes installed on the host). Set `HERMES_PORTABLE_DASHBOARD_PORT` to change it. Override with `hermes dashboard --port <n>` (and update the
launcher call in `menu_dashboard()` in `launch.sh` if you want a different
default).

## Troubleshooting

- **"Open Hermes from your terminal"** — the tab was opened at the plain address:
  press **`D`** again (or run the attach command above) for a signed-in tab.
- **Blank page / 404s** — the dist is missing; rebuild (see above).
- **Port already in use** — `hermes dashboard --stop` to kill a stale instance,
  or start on another port with `--port`.
- **Logs** — `data/logs/dashboard.log`.
