import argparse
import os
import secrets
import socket
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from . import desktop
from .web import create_app

p = argparse.ArgumentParser(prog="fourwalls", description="Private family finance. Everything stays on this computer.")
p.add_argument("--data", default=str(Path(__file__).parent.parent / "data"), help="folder for the encrypted database")
p.add_argument("--port", type=int, default=8484)
how = p.add_mutually_exclusive_group()
how.add_argument("--browser", action="store_true", help="open in the browser instead of a window")
how.add_argument("--serve", action="store_true", help="run in the background with no window")
how.add_argument("--make-app", action="store_true", help="create Fourwalls.app in this folder")
a = p.parse_args()

if a.make_app:
    raise SystemExit(f"Created {desktop.make_app(a.data, a.port)}")

url = desktop.running(a.data, a.port)
if url and a.serve:
    raise SystemExit("Fourwalls is already running.")
if not url:
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", a.port)) == 0:
            raise SystemExit(f"Another program is using port {a.port}. Try --port {a.port + 10}.")
    token = os.environ.pop("FOURWALLS_TOKEN", "") or secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{a.port}/?t={token}"
    desktop.write_session(a.data, token)
    # The access log would record the private link, so it is off
    app, again = create_app(a.data, token, a.port), threading.Event()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=a.port, access_log=False, log_level="warning", proxy_headers=False))

    def stop():
        server.should_exit = True
        if not (a.serve or a.browser):
            desktop.close_window()

    def restart():
        again.set()
        stop()
    app.state.stop, app.state.restart = stop, restart
    if a.serve or a.browser:
        if a.browser:
            threading.Timer(1, webbrowser.open, [url]).start()
        server.run()
        if again.is_set():
            desktop.start_again(a.data, a.port, token)
        raise SystemExit
    t = threading.Thread(target=server.run)
    t.start()
    while not server.started and t.is_alive():
        time.sleep(0.05)
    try:
        desktop.window(url)
    finally:
        server.should_exit = True
        t.join(10)
    if again.is_set():
        desktop.start_again(a.data, a.port, token, window=True)
elif a.browser:
    webbrowser.open(url)
else:
    desktop.window(url)
