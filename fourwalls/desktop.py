"""The Mac window, the app icon in the Dock, and starting at login."""
import json
import os
import plistlib
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT, HERE = Path(__file__).parent.parent, Path(__file__).parent
LABEL = "app.fourwalls.background"
AGENT = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _command(folder, port, *extra):
    return [sys.executable, "-m", "fourwalls", "--data", str(Path(folder).resolve()), "--port", str(port), *extra]


def at_login():
    return AGENT.exists()


def set_login(on, folder, port):
    if not on:
        # Unloading would stop this very program if it was started at login, so it simply does not come back next time
        AGENT.unlink(missing_ok=True)
        return
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    # If a window already runs Fourwalls the port is taken; launchd then tries again until the window closes
    AGENT.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": _command(folder, port, "--serve"), "WorkingDirectory": str(ROOT), "RunAtLoad": True,
                                      "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30, "LimitLoadToSessionType": "Aqua"}))
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(AGENT)], capture_output=True, timeout=10)


def write_session(folder, token):
    """Lets a new window join a Fourwalls that is already running. Readable by this Mac user only."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    p = folder / "session"
    p.unlink(missing_ok=True)
    with os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"token": token}, f)


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


def running(folder, port):
    """The private link to a Fourwalls already running on this data folder, or None."""
    try:
        url = f"http://127.0.0.1:{port}/?t=" + json.loads((Path(folder) / "session").read_text())["token"]
        urllib.request.build_opener(_Stay).open(url, timeout=3)
    except urllib.error.HTTPError as e:
        return url if e.code == 303 else None
    except (OSError, ValueError, KeyError):
        return None


def window(url):
    import webview
    from AppKit import NSApplication, NSImage
    from PyObjCTools import AppHelper
    webview.settings["ALLOW_DOWNLOADS"] = True  # the Excel file for a CA; macOS asks where to save it
    w = webview.create_window("Fourwalls", url, width=1320, height=880, min_size=(420, 560))

    def icon():
        AppHelper.callAfter(lambda: NSApplication.sharedApplication().setApplicationIconImage_(NSImage.alloc().initWithContentsOfFile_(str(HERE / "static/logo.svg"))))
    w.events.shown += icon

    def closed():  # also when Fourwalls itself runs in the background, not in this program
        if (w.get_current_url() or "").endswith("/settings/close"):
            w.destroy()
    w.events.loaded += closed
    webview.start()


def close_window():
    import webview
    for w in webview.windows:
        w.destroy()


def start_again(folder, port, token, window=False):
    """Runs Fourwalls afresh, with any new code. The private link stays the same, so windows that are already open can carry on."""
    env = {**os.environ, "FOURWALLS_TOKEN": token}
    if window:  # a process that has shown a window cannot safely be replaced in place
        subprocess.Popen(_command(folder, port), cwd=ROOT, env=env, start_new_session=True)
    else:  # in place, so launchd still sees the program it started
        os.chdir(ROOT)
        os.execve(sys.executable, _command(folder, port, "--serve"), env)


def make_app(folder, port, where=ROOT):
    """A double-click Fourwalls.app that points at this folder."""
    import shlex

    from AppKit import NSImage, NSWorkspace
    app = Path(where) / "Fourwalls.app"
    (app / "Contents/MacOS").mkdir(parents=True, exist_ok=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleName": "Fourwalls", "CFBundleIdentifier": "app.fourwalls.window", "CFBundleExecutable": "Fourwalls",
                                                             "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "0.2", "NSHighResolutionCapable": True}))
    run = app / "Contents/MacOS/Fourwalls"
    run.write_text(f"#!/bin/sh\ncd {shlex.quote(str(ROOT))} && exec {shlex.join(_command(folder, port))}\n")
    run.chmod(0o755)
    NSWorkspace.sharedWorkspace().setIcon_forFile_options_(NSImage.alloc().initWithContentsOfFile_(str(HERE / "static/logo.svg")), str(app), 0)
    return app
