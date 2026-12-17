"""Keeps the built app up to date.

At startup the app asks GitHub for the latest release in the public download repository. If it is newer than this
version, it downloads that release's build for this system in the background, checks it against the SHA-256 GitHub
reports for that file and unpacks it into the data folder. The page then offers Install (now, reopening the app) or Later (it
is put in place when the app quits). A small helper does the swap once the app has exited: the new app goes exactly where the
old one was, so a Dock or taskbar shortcut keeps working, and saved results (kept outside the app) are untouched.

If the update cannot be installed this way (the app's folder is not writable, macOS runs it from a read-only copy,
the release has no build for this system, or the download fails its check), the page shows nothing, except that an app
running from macOS's read-only copy says to move it to Applications. Nothing ever opens in the browser, and any
failure leaves the installed app as it is.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

APP_NAME = "GMTCrewManager"
REPOSITORY = "cbmckinstry/GMTDownload"
LATEST_RELEASE = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPOSITORY}/releases/latest"
DOWNLOADS = f"https://github.com/{REPOSITORY}/releases/download/"   # every file we fetch must come from here
CHECKSUMS = "SHA256SUMS.txt"
TIMEOUT = 30    # seconds without data before a request gives up


def parse(version: str) -> tuple[int, ...] | None:
    """A version such as "v2.1.0" or "2.1" as numbers, or None if it is not one."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", version.strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def newer(latest: str, current: str) -> bool:
    a, b = parse(latest), parse(current)
    if a is None or b is None:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def _context() -> ssl.SSLContext:
    """Certificates from certifi, bundled with the app, since a built app may not find the system's own."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 - fall back to the system's certificates
        return ssl.create_default_context()


def _open(url: str, accept: str = "application/octet-stream"):
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": APP_NAME})
    return urllib.request.urlopen(request, timeout=TIMEOUT, context=_context())


# --- this system's build ---

def system_key() -> str:
    """Which build this is, as named in the release's files (the build that is running, also under Rosetta)."""
    if sys.platform == "darwin":
        return "mac-arm64" if platform.machine().lower() == "arm64" else "mac-x64"
    return "windows" if sys.platform == "win32" else "linux"


def asset_name(version: str) -> str:
    return f"{APP_NAME}-{version}-{system_key()}.zip"


def item_name() -> str:
    """What the zip for this system holds: the app the user opens."""
    if sys.platform == "darwin":
        return f"{APP_NAME}.app"
    return f"{APP_NAME}.exe" if sys.platform == "win32" else APP_NAME


def installed_app() -> Path | None:
    """The running app (the .app on macOS, the program elsewhere) if it can be replaced in place, else None."""
    exe = Path(sys.executable).resolve()
    target = exe.parents[2] if sys.platform == "darwin" and len(exe.parents) > 2 else exe
    if target.name != item_name() or not target.exists():
        return None
    if "/AppTranslocation/" in str(target):     # macOS runs it from a read-only copy (opened from Downloads)
        return None
    if not (os.access(target.parent, os.W_OK) and os.access(target, os.W_OK)):
        return None
    return target


# --- the latest release ---

def latest_release() -> dict | None:
    """The latest release: version, page, and each file's URL, size and SHA-256 (if GitHub gives it) by name.
    None if unknown."""
    try:
        with _open(LATEST_RELEASE, "application/vnd.github+json") as response:
            release = json.load(response)
        tag, page = release["tag_name"], release.get("html_url") or RELEASES_PAGE
        if not isinstance(tag, str) or not str(page).startswith("https://github.com/"):
            return None
        files = {}
        for a in release.get("assets", []):
            if str(a.get("browser_download_url", "")).startswith(DOWNLOADS):
                digest = str(a.get("digest") or "")
                sha256 = digest[7:] if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) else None
                files[a["name"]] = (a["browser_download_url"], int(a["size"]), sha256)
        return {"version": tag.lstrip("v"), "page": page, "files": files}
    except Exception:  # noqa: BLE001 - never let the check disturb the app
        return None


def _download(url: str, size: int, to: Path) -> str:
    """Downloads url to `to` and returns its SHA-256; raises if it is not `size` bytes."""
    digest = hashlib.sha256()
    part = to.with_name(to.name + ".part")
    with _open(url) as response, open(part, "wb") as out:
        while chunk := response.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if part.stat().st_size != size:
        raise ValueError(f"{to.name}: {part.stat().st_size} bytes, expected {size}")
    part.replace(to)
    return digest.hexdigest()


def _checksum(release: dict, name: str) -> str:
    """The SHA-256 of one of the release's files: as GitHub reports it, else from the release's SHA256SUMS.txt (as
    releases had before GitHub reported it)."""
    sha256 = release["files"][name][2]
    if sha256:
        return sha256
    if CHECKSUMS not in release["files"]:
        raise ValueError(f"no checksum for {name}")
    url, size, _ = release["files"][CHECKSUMS]
    if size > 1 << 16:
        raise ValueError("checksum file too large")
    with _open(url) as response:
        text = response.read(1 << 16).decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    raise ValueError(f"{name} is not in {CHECKSUMS}")


def _unpack(archive: Path, into: Path) -> Path:
    """Unpacks the zip and returns the app in it, checked as far as this system allows."""
    if sys.platform == "darwin":
        # ditto keeps the links and permissions inside the .app, which zipfile would lose.
        subprocess.run(["ditto", "-x", "-k", str(archive), str(into)], check=True, capture_output=True)
    else:
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                if member.startswith(("/", "\\")) or ".." in Path(member).parts:
                    raise ValueError(f"unsafe path in update: {member}")
            z.extractall(into)
    app = into / item_name()
    if not app.exists():
        raise ValueError(f"the update has no {item_name()}")
    if sys.platform == "darwin":
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True, capture_output=True)
    else:
        app.chmod(0o755)
    return app


def prepare(release: dict, folder: Path) -> Path:
    """Downloads, checks and unpacks the release's build for this system under `folder`; returns the new app."""
    version = release["version"]
    name = asset_name(version)
    if name not in release["files"]:
        raise ValueError(f"the release has no {name}")
    staging = folder / version
    app = staging / "app" / item_name()
    ready = staging / "ready"
    if ready.exists() and app.exists():     # downloaded on an earlier run
        return app
    if (staging / "failed").exists():       # it could not be put in place before: update by hand instead
        raise ValueError(f"version {version} could not be installed")
    shutil.rmtree(staging, ignore_errors=True)
    (staging / "app").mkdir(parents=True)
    expected = _checksum(release, name)
    url, size, _ = release["files"][name]
    archive = staging / name
    if _download(url, size, archive) != expected:
        raise ValueError(f"{name} does not match its checksum")
    app = _unpack(archive, staging / "app")
    archive.unlink()
    ready.write_text(version)
    return app


def staged(folder: Path, current: str) -> Path | None:
    """The newest update downloaded on an earlier run and newer than this version, if there is one."""
    best: tuple[tuple[int, ...], Path] | None = None
    try:
        for staging in folder.iterdir():
            app = staging / "app" / item_name()
            if (staging / "ready").exists() and app.exists() and newer(staging.name, current):
                key = parse(staging.name)
                if best is None or key > best[0]:
                    best = (key, app)
    except OSError:
        return None
    return best[1] if best else None


def clean(folder: Path, current: str) -> None:
    """Removes downloads for this version or older, and what an update on Windows left behind."""
    try:
        for staged in folder.iterdir():
            if not newer(staged.name, current):
                shutil.rmtree(staged, ignore_errors=True)
    except OSError:
        pass
    if sys.platform == "win32":
        installed = Path(sys.executable).resolve()
        for old in installed.parent.glob(installed.name + ".old*"):
            try:
                old.unlink()
            except OSError:
                pass


# --- putting it in place ---

SWAP_SH = r"""#!/bin/sh
# Puts the new app where the old one is once the app has exited, then optionally starts whichever is in place.
# If the swap fails, the old app stays, and its download is marked so that it is not tried again.
pid="$1"; new="$2"; target="$3"; relaunch="$4"
staging="$(dirname "$(dirname "$new")")"
start() {
  [ "$relaunch" = 1 ] || return 0
  if [ "$(uname)" = Darwin ]; then open "$target"; else nohup "$target" >/dev/null 2>&1 & fi
}
fail() { rm -f "$staging/ready"; touch "$staging/failed"; start; exit 1; }
i=0
while kill -0 "$pid" 2>/dev/null; do     # the app still running is not a failed update: try again next time
  sleep 0.5; i=$((i + 1)); [ "$i" -gt 240 ] && { start; exit 1; }
done
old="$target.old-$$"
mv "$target" "$old" || fail
if mv "$new" "$target"; then
  rm -rf "$old"
else
  mv "$old" "$target"; fail
fi
rm -rf "$staging"
start
"""

SWAP_PS1 = r"""# Puts the new app where the old one is once the app has exited, then optionally starts whichever is in place.
# If the swap fails, the old app stays, and its download is marked so that it is not tried again.
param([int]$AppPid, [string]$New, [string]$Target, [string]$Relaunch)
$staging = Split-Path (Split-Path $New)
function Start-App { if ($Relaunch -eq "1") { Start-Process -FilePath $Target } }
function Fail {
  Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $staging "ready")
  New-Item -ItemType File -Force (Join-Path $staging "failed") | Out-Null
  Start-App; exit 1
}
try { Wait-Process -Id $AppPid -Timeout 120 -ErrorAction SilentlyContinue } catch {}
if (Get-Process -Id $AppPid -ErrorAction SilentlyContinue) { Start-App; exit 1 }  # still running: try again next time
$old = "$Target.old"
for ($i = 0; $i -lt 60; $i++) {
  try { if (Test-Path $old) { Remove-Item -Force $old }; Move-Item -Force $Target $old; break }
  catch { Start-Sleep -Milliseconds 500 }
}
if (Test-Path $Target) { Fail }
try { Move-Item -Force $New $Target } catch { Move-Item -Force $old $Target; Fail }
for ($i = 0; $i -lt 20; $i++) { try { Remove-Item -Force $old; break } catch { Start-Sleep -Milliseconds 500 } }
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $staging
Start-App
"""


def swap(new: Path, target: Path, relaunch: bool) -> None:
    """Starts the helper that replaces target with new once this process has exited."""
    folder = Path(tempfile.mkdtemp(prefix="gmt-update-"))
    if sys.platform == "win32":
        script = folder / "swap.ps1"
        script.write_text(SWAP_PS1, encoding="utf-8")
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                          "-File", str(script), str(os.getpid()), str(new), str(target), "1" if relaunch else "0"],
                         creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
    else:
        script = folder / "swap.sh"
        script.write_text(SWAP_SH)
        subprocess.Popen(["/bin/sh", str(script), str(os.getpid()), str(new), str(target), "1" if relaunch else "0"],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)


# --- the notice on the page ---

NOTICE = """(function () {
  var old = document.getElementById('gmt-update');
  if (old) old.remove();
  var box = document.createElement('div');
  box.id = 'gmt-update';
  box.setAttribute('role', 'status');
  box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;max-width:320px;padding:12px 14px;'
    + 'background:#fff;color:#222;border:1px solid #ccc;border-radius:8px;box-shadow:0 4px 16px rgba(0,0,0,.15);'
    + 'font:14px -apple-system,"Segoe UI",sans-serif;line-height:1.4';
  var text = document.createElement('div');
  text.textContent = %(text)s;
  var row = document.createElement('div');
  row.style.cssText = 'margin-top:8px;display:flex;gap:8px;justify-content:flex-end';
  function button(label, primary, action) {
    var b = document.createElement('button');
    b.type = 'button';
    b.textContent = label;
    b.style.cssText = 'padding:5px 12px;border-radius:5px;cursor:pointer;font:inherit;border:1px solid '
      + (primary ? '#2563eb;background:#2563eb;color:#fff' : '#bbb;background:#fff;color:#222');
    b.onclick = action;
    row.appendChild(b);
  }
  button(%(close)s, false, function () { box.remove(); window.pywebview.api.dismiss(); });
  if (%(action)s) button(%(primary)s, true, function () { window.pywebview.api[%(action)s](); });
  box.appendChild(text);
  box.appendChild(row);
  document.body.appendChild(box);
})();"""


class UpdateNotice:
    """Finds, downloads and installs a newer release, and shows the notice on each page while there is one.

    Its public methods are what the page can call, as window.pywebview.api (pass it as the window's js_api).
    """

    def __init__(self, current: str, folder: Path):
        self._current = current
        self._folder = folder           # where updates are downloaded to, in the user's data folder
        self._release: dict | None = None
        self._ready: Path | None = None     # the new app, downloaded and checked
        self._target: Path | None = None    # the installed app it replaces
        self._dismissed = False
        self._hint = ""     # why it cannot update itself, if the user can fix that
        self._started = False
        self._lock = threading.Lock()
        self._window = None

    def install_staged(self) -> bool:
        """Called as the app starts, before its window: if an earlier run downloaded an update, starts installing
        it and returns True, and the app should then exit at once (the new version opens in its place)."""
        target = installed_app()
        app = staged(self._folder, self._current) if target is not None else None
        if app is None:
            return False
        self._ready, self._target = app, target
        return self._install(relaunch=True)

    def attach(self, window) -> None:
        """Shows the notice on every page the window loads, once there is something to show."""
        self._window = window
        window.events.loaded += self._show
        # However the app is quit, its window closes first. On macOS quitting ends the process from Cocoa, so code
        # after webview.start() never runs: start installing here. "closing" waits for this, unlike "closed",
        # whose handlers run on a thread the exit may not wait for. It returns None, so it never cancels the close.
        window.events.closing += self.install_on_exit
        threading.Thread(target=self._check, name="update-check", daemon=True).start()

    def _check(self) -> None:
        clean(self._folder, self._current)
        release = latest_release()
        if not release or not newer(release["version"], self._current):
            return
        target = installed_app()
        if target is None and "/AppTranslocation/" in str(Path(sys.executable).resolve()):
            self._hint = "Move GMTCrewManager to Applications and open it from there, and it will update itself."
        if target is not None:
            try:
                self._ready = prepare(release, self._folder)
                self._target = target
            except Exception:  # noqa: BLE001 - say a newer version is available instead
                staging = self._folder / release["version"]
                if not (staging / "failed").exists():
                    shutil.rmtree(staging, ignore_errors=True)
        # Only now, once the download is done or has failed: a page loaded while it was under way would otherwise
        # show the notice for an app that cannot update itself.
        self._release = release
        self._show()

    def _show(self, *_) -> None:
        if self._release is None or self._dismissed or self._window is None:
            return
        version = self._release["version"]
        if self._ready:
            text = f"Version {version} is ready to install."
            close, primary, action = "Later", "Install", "restart"
        elif self._hint:    # it cannot update itself, for a reason the user can fix
            text = f"Version {version} is available. {self._hint}"
            close, primary, action = "OK", None, None
        else:               # it cannot update itself: nothing to offer, so nothing to show
            return
        try:
            url = self._window.get_current_url() or ""
            if url.startswith("http://127.0.0.1:"):     # the app's own pages, not the starting screen
                self._window.evaluate_js(NOTICE % {"text": json.dumps(text), "close": json.dumps(close),
                                                   "primary": json.dumps(primary), "action": json.dumps(action)})
        except Exception:  # noqa: BLE001 - a notice that cannot be shown is simply not shown
            pass

    def _install(self, relaunch: bool) -> bool:
        """Starts the swap, once. True if it started."""
        with self._lock:
            if self._started or not (self._ready and self._target):
                return False
            try:
                swap(self._ready, self._target, relaunch)
            except Exception:  # noqa: BLE001 - the installed app stays as it is
                return False
            self._started = True
            return True

    def dismiss(self) -> None:
        self._dismissed = True

    def restart(self) -> None:
        """Install: puts the update in place and opens it. The swap waits for this app to close, which it does now.

        The page calls this on a thread that, once it returns, hands the result back to the page and waits for the
        page to take it. Closing the window first would leave that thread waiting forever and the app unable to
        exit, so the window closes a moment after this returns."""
        if self._install(relaunch=True) and self._window is not None:
            closer = threading.Timer(0.5, self._window.destroy)
            closer.daemon = True
            closer.start()

    @property
    def installing(self) -> bool:
        """True once the swap has started: the app must then exit, for it to go ahead."""
        return self._started

    def install_on_exit(self) -> None:
        """Called as the app quits: puts a downloaded update in place, without starting it."""
        self._install(relaunch=False)
