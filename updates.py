"""Tells the user when a newer version of the app has been released.

At startup the built app asks GitHub for the latest release in the public download repository. If it is newer than
this version, every page shows a small notice with a button that opens the release page in the browser, until the
user closes it. Nothing is downloaded or installed: the user replaces the app as before. Any failure (offline, rate
limited, an unexpected answer) leaves the app as it is, silently.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import urllib.request
import webbrowser

LATEST_RELEASE = "https://api.github.com/repos/cbmckinstry/GMTDownload/releases/latest"
RELEASES_PAGE = "https://github.com/cbmckinstry/GMTDownload/releases/latest"
TIMEOUT = 10    # seconds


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


def latest_release() -> tuple[str, str] | None:
    """(version, page URL) of the latest release, or None if it cannot be found out."""
    try:
        request = urllib.request.Request(LATEST_RELEASE, headers={"Accept": "application/vnd.github+json",
                                                                  "User-Agent": "GMTCrewManager"})
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=_context()) as response:
            release = json.load(response)
        tag, page = release["tag_name"], release.get("html_url") or RELEASES_PAGE
        if not isinstance(tag, str) or not str(page).startswith("https://github.com/"):
            return None
        return tag.lstrip("v"), page
    except Exception:  # noqa: BLE001 - never let the check disturb the app
        return None


NOTICE = """(function () {
  if (document.getElementById('gmt-update')) return;
  var box = document.createElement('div');
  box.id = 'gmt-update';
  box.setAttribute('role', 'status');
  box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;max-width:320px;padding:12px 14px;'
    + 'background:#fff;color:#222;border:1px solid #ccc;border-radius:8px;box-shadow:0 4px 16px rgba(0,0,0,.15);'
    + 'font:14px -apple-system,"Segoe UI",sans-serif;line-height:1.4';
  var text = document.createElement('div');
  text.textContent = 'Version ' + %(latest)s + ' is available. You have ' + %(current)s + '.';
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
  button('Later', false, function () { box.remove(); window.pywebview.api.dismiss(); });
  button('Download', true, function () { window.pywebview.api.download(); });
  box.appendChild(text);
  box.appendChild(row);
  document.body.appendChild(box);
})();"""


class UpdateNotice:
    """Checks for a newer release in the background, and shows the notice on each page while there is one.

    Its public methods are what the page can call, as window.pywebview.api (pass it as the window's js_api).
    """

    def __init__(self, current: str):
        self._current = current
        self._latest: tuple[str, str] | None = None
        self._dismissed = False
        self._window = None

    def attach(self, window) -> None:
        """Shows the notice on every page the window loads, once the check has found a newer release."""
        self._window = window
        window.events.loaded += self._show
        threading.Thread(target=self._check, name="update-check", daemon=True).start()

    def _check(self) -> None:
        release = latest_release()
        if release and newer(release[0], self._current):
            self._latest = release
            self._show()

    def _show(self, *_) -> None:
        if self._latest is None or self._dismissed or self._window is None:
            return
        try:
            url = self._window.get_current_url() or ""
            if url.startswith("http://127.0.0.1:"):     # the app's own pages, not the starting screen
                self._window.evaluate_js(NOTICE % {"latest": json.dumps(self._latest[0]),
                                                   "current": json.dumps(self._current)})
        except Exception:  # noqa: BLE001 - a notice that cannot be shown is simply not shown
            pass

    def download(self) -> None:
        if self._latest:
            webbrowser.open(self._latest[1])

    def dismiss(self) -> None:
        self._dismissed = True
