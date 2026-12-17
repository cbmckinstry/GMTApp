# GMTCrewManager (desktop)

GMTCrewManager as a standalone desktop app for macOS, Windows and Linux. Everything runs on the
user's computer: no internet connection, no account and nothing else to install. It is separate from the web
version and shares no data with it.

## Install or update

Download it from the [download page](https://cbmckinstry.github.io/GMTDownload/) (`index.html` in the public
GMTDownload repository), which offers the one file for your system: a zip holding the app, which holds everything
it needs. Saved results are kept outside the app, so they survive updates.

After that the app updates itself (`updates.py`; built apps only). When it opens it checks for a newer release and
downloads it in the background; then offers **Install** or **Later**. Install puts the
update in place and reopens the app; with Later it goes in place when the app quits. Either way it goes in the same
spot, so a Dock or taskbar shortcut keeps working. If the app cannot update itself (for example its folder is not
writable) it shows nothing, except on a Mac opened straight from Downloads, where it says to move it to Applications.
On Mac you can move the app to **Applications**. On Windows the app unpacks itself each time it starts, so it
takes a few seconds to open.

First launch: the app is not signed with a paid developer certificate, so the system asks once.
- **Mac:** right-click the app, choose **Open**, then **Open** again.
- **Windows:** on "Windows protected your PC", choose **More info**, then **Run anyway**.

Saved results are kept in:
- Mac: `~/Library/Application Support/GMTCrewManager`
- Windows: `%APPDATA%\GMTCrewManager`
- Linux: `~/.local/share/GMTCrewManager`

## Publishing a new version

1. Change what you need.
2. Commit and push.
3. Tag the commit with the new version number and push the tag; the tag sets the version:
   ```
   git tag v1.1.0
   git push origin v1.1.0
   ```
4. The **Build and release** workflow builds every system and publishes one zip per system,
   `GMTCrewManager-<version>-<mac-arm64|mac-x64|windows|linux>.zip`, as a release on GMTDownload (about 15
   minutes). The download page offers them, and installed apps update themselves from them. This needs a
   `RELEASE_TOKEN` secret here: a fine-grained token with Contents read and write on GMTDownload.

To build without publishing, open the **Actions** tab, choose **Build and release**, then **Run workflow**; the
zips, and one zip of every system together, are attached to that run.

## The shared core

`core/` is a git submodule: the same solver and page the web app uses, from the GMTCore repository.
Clone this repository with `git clone --recurse-submodules`, or run `git submodule update --init` after cloning.
When the core changes, `git status` here shows `core` as changed; commit and push it to ship that change in the
desktop app. If the core repository is private, the release workflow needs a `CORE_TOKEN` secret that can read it.

## Running from this folder

To try a change without building, with Python 3.12, a JDK 17 or newer and the packages in `requirements.txt`:

```
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python run_local.py                   # Windows: .venv\Scripts\python run_local.py
```

It compiles the solver in `core/` whenever the core has changed, fetches the OR-Tools jars into `ortools/` the first
time, and opens the app window. Saved results go to the same folder as the installed app's.

On Windows, make the environment with `py -3.12 -m venv .venv`. On Linux pywebview also needs Qt to draw the window:
`.venv/bin/pip install "pywebview[qt]"` (the release workflow lists the system libraries Qt uses, if any are missing).

## Building on your own computer

Needs Python 3.12 (what the release workflow uses) and a JDK 17 or newer (`javac`, `jar`, `jdeps`, `jlink`).

```
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python packaging/build.py
```

The result is in `dist/GMTCrewManager-<version>/`, in the subfolder for the system you built on. A build only
runs on the kind of system it was made on.

## What is in here

| File | Purpose |
|---|---|
| `main.py` | Starts the solver and the page server on free local ports and opens the app window |
| `run_local.py` | Compiles the solver if needed and runs `main.py`, for trying changes without building |
| `app.py` | The calculator, crew-matrices and clustering tabs |
| `core/` | The shared code (solver, helpers, page), a git submodule of the GMTCore repository |
| `packaging/build.py` | Builds the app for the current system |
| `packaging/app-icon.png` | The app icon; replace it with a square 1024 x 1024 PNG for a sharp icon |
| `.github/workflows/release.yml` | Builds every system and publishes releases |
| `updates.py` | Updates the app: finds, downloads, checks and installs a newer release |
