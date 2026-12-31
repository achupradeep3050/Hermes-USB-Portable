# Portable Chrome Launcher

Runs the computer's own Google Chrome with a Chrome profile kept on this USB stick: bookmarks, extensions,
history, settings and (within one OS family) your logins travel with the stick. Downloads go to
`chrome-downloads/` on the stick.

## Start Chrome

| Computer | Run (from the stick's root) |
|---|---|
| Hermes launcher menu (`./launch.sh`) | press **`7`** (Launch Chrome) |
| Linux, macOS | `./chrome-launcher/launch-chrome.py [URL]` in a terminal on the desktop |
| Windows | double-click `chrome-launcher\chrome.bat`, or `python chrome-launcher\launch-chrome.py [URL]` |

`chrome.bat` is a Windows batch file; bash cannot run it.

The first start creates an empty profile on the stick: sign in to your Google account and your sites once and
they stay signed in the next time you plug the stick into a computer of the same OS family.

**Close Chrome before you unplug the stick.** On Linux and macOS the profile is saved back to the stick when
Chrome closes. A save that takes more than a few seconds shows **"saving to the stick… don't unplug"**: a first
save of a big profile on a USB 2 port takes minutes (688 MB took 3½). Wait until that turns into **"profile
saved – safe to unplug"**. A stick pulled out early anyway is still marked "save in progress", never complete:
the next start on that computer finishes the save, and any other computer warns that the last save did not
finish. Starting the launcher again while the USB Chrome is open just opens a new window in it; while a save is
still running, it waits for the save first.

## Options

| Option | What it does |
|---|---|
| `URL` | page to open |
| `--import` | copy this computer's own Chrome profile (`Default`) to the stick, once |
| `--import --force` | replace the profile already on the stick with this computer's |
| `--wait` | stay in the terminal until Chrome closes and the profile is saved |
| `--status` | where the profile is, its size, when it was last saved, whether it is in use or being saved right now |
| `--chrome PATH` | use this Chrome/Chromium executable (or set `HERMES_CHROME`) |

## How it works

- **One profile per OS family**: `chrome-profile/linux/`, `chrome-profile/macos/`, `chrome-profile/windows/`
  (each holds `User Data/` and `hermes-profile.json`). Chrome encrypts logins and cookies with an OS-specific
  key, so one profile cannot carry logins between Windows, macOS and Linux; keeping them apart stops one OS
  from wiping the others' logins.
- **Linux and macOS** run Chrome on a private working copy in the computer's temp space (whichever private area
  has the most room: `/tmp` or `/run/user/<uid>`, both RAM on Fedora; the per-user temp folder on macOS), never on the
  stick itself, and write
  the changed files back when Chrome closes. On Linux Chrome cannot use a profile stored on the exFAT stick:
  its profile lock (`SingletonLock`) is a symlink, exFAT cannot hold symlinks, and Chrome quits with exit
  code 21 ("Failed to create a ProcessSingleton").
- **Logins**: on Linux the profile uses Chrome's built-in key (`--password-store=basic`) and on macOS a fixed
  test keychain (`--use-mock-keychain`) instead of the computer's own keyring, so they open on every Linux PC
  or Mac. It also means anyone holding the stick can read them: keep the stick safe. Windows ties logins to
  the PC and user account, so expect to sign in again on another Windows PC (bookmarks, extensions and
  history still come along).
- **Never copied to the stick**: caches (`Cache`, `Code Cache`, GPU/shader caches, Service Worker
  `CacheStorage`) and the component data Chrome downloads by itself (Safe Browsing lists, on-device models,
  crash reports).
- **Interrupted sessions**: if Chrome did not close normally (stick pulled, session killed), the working copy
  stays on that computer until it reboots and the next launch there saves it to the stick first. A save is
  refused if the stick's profile changed elsewhere in the meantime (the older session is kept aside as
  `<working copy>.stale` instead of overwriting newer data).
- **Which Chrome**: Google Chrome or Chromium installed on the computer (`google-chrome-stable`,
  `/opt/google/chrome`, `/Applications`, Program Files or a per-user install on Windows). On Linux it falls
  back to the Chromium the portable Hermes keeps in `data/tools/`. Snap browsers are skipped: snap
  confinement hides the working copy from them.
- **`--import`** brings bookmarks, extensions, history, settings and site storage. Saved logins are encrypted
  with a key of the computer they come from, so most sites ask you to sign in once in the USB Chrome.
- **Tests**: `python3 chrome-launcher/tests/test_save_order.py` checks the save path without Chrome: the order
  of the saving mark and the flushes, killed and failed saves, the notices, `--status` and the lock wait.
