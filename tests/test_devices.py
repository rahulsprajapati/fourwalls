import asyncio
import re
import socket
import ssl
from datetime import date

import keyring
import pytest
from fastapi.testclient import TestClient

from conftest import PASS, S, put
from fourwalls import db, desktop, ledger, net, remind, reports
from fourwalls.db import Store
from fourwalls.web import create_app

MAC, LAN = "http://127.0.0.1:8484", "https://home-mac.local:8485"
NET = {"id": "aa:bb:cc:dd:ee:ff", "ip": "192.168.1.5"}


@pytest.fixture(autouse=True)
def outside(monkeypatch):
    """No real network, notification, email or login item is ever touched."""
    async def sync(self, ip, cert=None, key=None):
        self.at = ip
    monkeypatch.setattr(net, "current", lambda: NET)
    monkeypatch.setattr(net, "hostname", lambda: "home-mac.local")
    monkeypatch.setattr(net.Lan, "sync", sync)
    monkeypatch.setattr(remind, "notify", lambda text: True)
    monkeypatch.setattr(desktop, "set_login", lambda *a: None)
    monkeypatch.setattr(remind, "email", lambda *a: pytest.fail("no email may be sent"))


@pytest.fixture
def app(family):
    family.set("remind_mac", "0")
    ledger.add_cash(family.c, family.ids["rohan"], "2026-11-16", 100, "Rohan secret snack", "out", "Food", receipt=b"\x89PNGsecret", receipt_type="image/png")
    ledger.add_cash(family.c, family.ids["kavya"], "2026-11-16", 200, "Kavya tea", "out", "Food")
    family.close()
    a = create_app(family.folder, "secret-token")
    with TestClient(a, base_url=MAC, headers={"origin": MAC}) as mac:
        mac.get("/?t=secret-token")
        mac.post("/unlock", data={"passphrase": PASS})
        mac.post("/devices/network", data={"name": "Home"})
        a.state.mac, a.state.ids = mac, family.ids
        yield a


def device(app, origin=LAN, base=LAN):
    return TestClient(app.state.lan_app, base_url=base, headers={"origin": origin})


def paired(app, who):
    app.state.mac.post("/devices/code", data={"name": "Phone", "who": str(who)})
    d = device(app)
    r = d.post("/pair", data={"code": app.state.pairing.now["code"]})
    assert r.status_code == 200
    return d


def every_path(app):
    ids = [r[0] for r in app.state.store.c.execute("SELECT id FROM tx")]
    for r in app.routes:
        for m in getattr(r, "methods", None) or ():
            if m in ("GET", "POST"):
                yield m, re.sub(r"\{\w+\}", str(ids[0]), r.path)


def test_unpaired_device_gets_nothing(app):
    d = device(app)
    for m, p in every_path(app):
        r = d.request(m, p, follow_redirects=False)
        if p == "/pair":
            continue
        assert (r.status_code, r.headers.get("location")) == (303, "/pair") if m == "GET" else r.status_code == 403, (m, p)
        assert not r.content or m == "POST"
    text = d.get("/pair").text
    assert "Mehta" not in text and "HDFC" not in text and "class=\"side\"" not in text
    # The Mac's own link and cookie mean nothing here
    assert "Connect this device" in d.get("/?t=secret-token").text
    d.cookies.set("fourwalls", "secret-token")
    assert "Connect this device" in d.get("/transactions").text


def test_person_sees_only_their_own(app):
    d, ids, c = paired(app, app.state.ids["kavya"]), app.state.ids, app.state.store.c
    theirs = [r["last4"] for r in c.execute("SELECT last4 FROM accounts WHERE entity_id<>? AND last4<>''", (ids["kavya"],))]
    others = "&".join(f"{k}={v}" for k, v in (("owner", ids["rohan"]), ("account", 1)))
    pages = ["/", "/import", "/cash", "/cash?m=2026-11"] + [f"{p}{q}" for p in ("/transactions?m=all", "/spending?by=month") for q in ("", "&" + others, f"&owner={ids['huf']}", "&account=1")]
    for p in pages:
        r = d.get(p)
        assert r.status_code == 200, p
        for secret in ["secret snack", "Digital Services", "HUF", "To do", *theirs]:
            assert secret not in r.text.replace("+", " "), (p, secret)
    assert "Kavya tea" in d.get("/cash?m=2026-11").text and "Kotak" in d.get("/transactions?m=all").text
    for t in c.execute("SELECT id, owner, receipt FROM v").fetchall():
        assert (d.get(f"/tx/{t['id']}").status_code == 200) == (t["owner"] == ids["kavya"])
        if t["receipt"]:
            assert d.get(f"/receipt/{t['id']}").status_code == 400


def test_person_is_refused_everything_else(app):
    d = paired(app, app.state.ids["kavya"])
    allowed = {"/", "/pair", "/import", "/transactions", "/spending", "/cash"}
    for m, p in every_path(app):
        if m == "GET" and p not in allowed and not re.match(r"/(tx|receipt|import|statements)/", p):
            assert d.get(p).status_code == 403, p
    for p in ("/tx/1", "/overview", "/more", "/people", "/business", "/attention", "/backup", "/restore", "/cash/1/move", "/accounts/1/limit", "/dues/3/paid", "/devices/access", "/settings/email", "/rules/1/delete"):
        assert d.post(p, data={}).status_code == 403, p


def test_person_cannot_change_others(app):
    d, ids, c = paired(app, app.state.ids["kavya"]), app.state.ids, app.state.store.c
    before = c.execute("SELECT count(*) FROM tx").fetchone()[0]
    snack = c.execute("SELECT id FROM tx WHERE descr LIKE '%snack'").fetchone()[0]
    assert d.post(f"/cash/{snack}/delete").status_code == 400
    assert d.post("/statements/1/undo").status_code == d.post("/statements/undo", data={"id": [1]}).status_code == 400
    assert d.get("/statements/1").status_code == d.post("/statements/1", data={"closing": "1"}).status_code == 400
    assert c.execute("SELECT count(*) FROM tx").fetchone()[0] == before
    d.post("/cash", data={"owner": ids["rohan"], "date": "2026-11-17", "amount": "50", "descr": "Pen"})
    assert c.execute("SELECT owner FROM v WHERE descr='Pen'").fetchone()[0] == ids["kavya"]
    # Rohan's own statement, uploaded from Kavya's phone, is refused and stays out of the Mac's waiting list
    up = d.post("/import", files={"files": ("a.csv", (S / "04_kotak_savings.csv").read_bytes() + b"\n")})
    form = {"bank": "HDFC", "kind": "savings", "last4": "1234", "owner": ids["rohan"]}
    r = d.post(up.url.path + "/save", data=form)
    assert r.status_code == 400 and "someone else" in r.text
    assert app.state.mac.get(up.url.path).status_code == 400
    assert d.post(up.url.path + "/save", data={**form, "last4": "9999"}).status_code == 200
    assert c.execute("SELECT entity_id FROM accounts WHERE last4='9999'").fetchone()[0] == ids["kavya"]


def test_saved_file_passwords_stay_on_the_mac(app):
    app.state.mac.post("/people", data={"name": "X", "kind": "person"})
    raw = (S / "07_sbi_credit_card.pdf").read_bytes() + b"\n"
    up = app.state.mac.post("/import", files={"files": ("sbi.pdf", raw)}).url.path
    app.state.mac.post(up + "/password", data={"password": "sample123", "remember": "on"})
    assert "File password" in paired(app, app.state.ids["kavya"]).post("/import", files={"files": ("sbi.pdf", raw + b"\n")}).text


def test_moved_cash_does_not_name_the_other_account(app):
    c = app.state.store.c
    m = c.execute("SELECT id FROM tx WHERE src='mirror'").fetchone()[0]
    app.state.mac.post(f"/cash/{m}/move", data={"owner": app.state.ids["kavya"]})
    text = paired(app, app.state.ids["kavya"]).get("/cash?m=2026-11").text
    assert "From Rohan Mehta" in text and "1234" not in text


def test_admin_device(app):
    d = paired(app, "admin")
    for p in ("/", "/overview", "/more", "/people", "/attention", "/business", "/charges"):
        assert d.get(p).status_code == 200
    assert "/backup" not in d.get("/").text
    for p in ("/backup", "/settings", "/devices", "/devices/qr.png", "/setup", "/unlock"):
        assert d.get(p).status_code == 403
    for p in ("/restore", "/devices/code", "/devices/access", "/settings/login"):
        assert d.post(p).status_code == 403


def test_pairing_code_limits(app, monkeypatch):
    code = lambda: app.state.pairing.now["code"]
    new = lambda: app.state.mac.post("/devices/code", data={"name": "P", "who": "admin"})
    d = device(app)
    assert d.post("/pair", data={"code": "000000"}).status_code == 400
    new()
    right = code()
    wrong = "111111" if right != "111111" else "222222"
    for _ in range(4):
        d.post("/pair", data={"code": wrong})
    assert app.state.pairing.active()
    d.post("/pair", data={"code": wrong})
    assert d.post("/pair", data={"code": right}).status_code == 400
    new()
    late = app.state.pairing.now["until"]
    monkeypatch.setattr(net.time, "time", lambda: late)
    assert d.post("/pair", data={"code": code()}).status_code == 400
    monkeypatch.undo


def test_code_works_once_and_removal_is_immediate(app):
    app.state.mac.post("/devices/code", data={"name": "P", "who": "admin"})
    code = app.state.pairing.now["code"]
    one, two = device(app), device(app)
    r = one.post("/pair", data={"code": code[:3] + " " + code[3:]}, follow_redirects=False)
    cookie = r.headers["set-cookie"]
    assert all(x in cookie for x in ("HttpOnly", "Secure", "SameSite=strict"))
    assert one.cookies["fourwalls_device"] not in str([tuple(x) for x in app.state.store.c.execute("SELECT * FROM devices")])
    assert two.post("/pair", data={"code": code}).status_code == 400
    assert one.get("/people").status_code == 200
    app.state.mac.post("/devices/1/remove")
    assert "Connect this device" in one.get("/people").text


def test_wrong_network_host_origin_and_size(app, monkeypatch):
    d = paired(app, "admin")
    assert d.get("/people", headers={"host": "evil.example:8485"}).status_code == 403
    assert d.post("/people", data={"name": "Z", "kind": "person"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert d.post("/import", headers={"content-length": str(200 * 1024 * 1024)}).status_code == 413
    assert device(app).post("/pair", data={"code": "1" * 2000}).status_code == 413
    monkeypatch.setattr(net, "current", lambda: {"id": "00:00:00:00:00:01", "ip": NET["ip"]})
    assert d.get("/people").status_code == 403
    monkeypatch.setattr(net, "current", lambda: None)
    assert d.get("/people").status_code == 403
    monkeypatch.setattr(net, "current", lambda: NET)
    assert d.get("/people").status_code == 200
    app.state.mac.post("/devices/access", data={"on": ""})
    assert d.get("/people").status_code == 403


def test_mac_pages(app):
    for p in ("/", "/settings", "/devices"):
        assert app.state.mac.get(p).status_code == 200
    app.state.mac.post("/devices/code", data={"name": "P", "who": "admin"})
    text = app.state.mac.get("/devices").text
    assert app.state.pairing.now["code"][:3] in text and LAN in text
    assert app.state.mac.get("/devices/qr.png").content[:4] == b"\x89PNG"


def test_restore_forgets_devices(app, tmp_path):
    d, out = paired(app, "admin"), tmp_path / "b"
    out.mkdir()
    raw = app.state.store.backup(out).read_bytes()
    app.state.mac.post("/restore", data={"passphrase": PASS}, files={"file": ("b", raw)})
    assert app.state.store.c.execute("SELECT count(*) FROM devices").fetchone()[0] == 0
    assert d.get("/people").status_code == 403


def test_real_encrypted_listener(monkeypatch):
    monkeypatch.undo()
    cert, key = net.make_certificate("home-mac.local")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def hello(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"hello"})

    async def go():
        lan = net.Lan(hello, port)
        await lan.sync("127.0.0.1", cert, key)
        for _ in range(100):
            if lan.server.started:
                break
            await asyncio.sleep(.02)
        trust = ssl.create_default_context(cadata=cert)
        r, w = await asyncio.open_connection("127.0.0.1", port, ssl=trust, server_hostname="home-mac.local")
        w.write(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        assert b"hello" in await r.read()
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        assert b"hello" not in await r.read()
        await lan.sync(None)
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", port)
    asyncio.run(go())


# ---------- reminders ----------

def test_reminder_days(family):
    c = family.c
    d = reports.dues(c, date(2026, 12, 1))[0]
    due = date.fromisoformat(d["due_date"])
    seen = lambda left: [k for k, _, _ in remind.messages(c, date.fromordinal(due.toordinal() - left), tax=False) if k.startswith(f"card-{d['id']}-")]
    steps = {left: seen(left) for left in (8, 7, 4, 3, 2, 1, 0, -1)}
    key = lambda n: [f"card-{d['id']}-{n}"]
    assert steps == {8: [], 7: key(7), 4: key(7), 3: key(3), 2: key(3), 1: key(1), 0: key(1), -1: []}


def test_tax_dates(store):
    keys = lambda *d: [k for k, _, _ in remind.messages(store.c, date(*d))]
    assert keys(2027, 2, 27) == [] and keys(2027, 2, 28) == ["tax-2027-03-15-15"]
    assert keys(2027, 3, 15) == ["tax-2027-03-15-1"] and keys(2027, 3, 16) == []
    assert keys(2026, 12, 31) == []


def test_due_is_cleared_by_payment_or_by_hand(family):
    c = family.c
    d = {x["last4"]: x for x in reports.dues(c, date(2026, 12, 1))}
    assert d and not any(x["paid"] for x in d.values())
    x = d["4417"]
    bank = c.execute("SELECT id FROM accounts WHERE last4='1234'").fetchone()[0]

    def pay(amount, day):
        c.execute("INSERT INTO tx(account_id,statement_id,date,amount,descr,kind,category) VALUES(?,1,?,?,'CC BILL','transfer','Card bill payment')", (bank, day, -amount))
    now = lambda: {x["last4"]: x["paid"] for x in reports.dues(c, date(2026, 12, 1))}
    pay(x["total_due"] - 1, x["due_date"])
    pay(x["total_due"], "2026-01-01")
    assert not now()["4417"]
    pay(x["total_due"], x["due_date"])
    assert now()["4417"] == x["due_date"] and sum(map(bool, now().values())) == 1
    c.execute("UPDATE statements SET paid_on='2026-12-02' WHERE id=?", (d["7781"]["id"],))
    assert now()["7781"] == "2026-12-02"


def test_each_reminder_once_and_failed_email_retried(app, monkeypatch):
    notes, mails, fail = [], [], [True]

    def mail(cfg, pw, lines):
        if fail[0]:
            raise ValueError("no server")
        mails.append((pw, lines))
    monkeypatch.setattr(remind, "messages", lambda c, d, tax: [("card-1-7", "HDFC card 4417: bill due.", 2576410)])
    monkeypatch.setattr(remind, "notify", lambda t: notes.append(t) or True)
    monkeypatch.setattr(remind, "email", mail)
    app.state.mac.post("/settings/reminders", data={"remind_mac": "on"})
    form = {"host": "smtp.example.com", "port": "587", "user": "a@example.com", "to": "b@example.com", "password": "pw-secret"}
    send = lambda: asyncio.run(app.state.send_reminders())
    app.state.mac.post("/settings/email", data=form)
    send()
    assert notes == ["HDFC card 4417: bill due."] and not mails
    app.state.mac.post("/settings/email", data={**form, "on": "on"})
    send()
    assert "no server" in app.state.mac.get("/settings").text
    fail[0] = False
    send(), send()
    assert mails == [("pw-secret", ["HDFC card 4417: bill due."])] and len(notes) == 1
    assert remind.lines([("k", "Due.", 2576410)], True) == ["Due. Total due: ₹25,764.10."]
    assert "pw-secret" not in app.state.store.get("email") + app.state.mac.get("/settings").text


def test_email_needs_encryption(monkeypatch):
    monkeypatch.undo()
    import smtplib

    class Plain:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self, context): raise smtplib.SMTPNotSupportedError("no")
        def login(self, *a): pytest.fail("password sent without encryption")
    monkeypatch.setattr(smtplib, "SMTP", Plain)
    with pytest.raises(ValueError, match="nothing was sent"):
        remind.email({"host": "h", "port": 587, "user": "a@b.c", "to": "a@b.c"}, "pw", ["x"])


# ---------- upgrade, session and login item ----------

def test_stage_one_data_and_backups_still_open(tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    c = db.connect(folder / "fourwalls.db", PASS)
    c.executescript(db.SCHEMA + "PRAGMA user_version=1;")
    c.execute("INSERT INTO entities(name,kind) VALUES('Asha','person')")
    c.commit(), c.close()
    raw = (folder / "fourwalls.db").read_bytes()
    for s in (Store(folder), Store(tmp_path / "new")):
        s.open(PASS) if s.exists else s.restore(raw, PASS)
        assert s.c.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
        assert s.c.execute("SELECT name FROM entities").fetchone()[0] == "Asha"
        assert reports.dues(s.c) == [] and s.c.execute("SELECT count(*) FROM devices").fetchone()[0] == 0
        s.close()


def test_session_file_is_private(tmp_path):
    desktop.write_session(tmp_path / "d", "abc")
    assert (tmp_path / "d/session").stat().st_mode & 0o777 == 0o600
    assert desktop.running(tmp_path / "d", 1) is None and desktop.running(tmp_path / "none", 1) is None


def test_login_item(tmp_path, monkeypatch):
    monkeypatch.undo()
    calls = []
    monkeypatch.setattr(desktop, "AGENT", tmp_path / "x/a.plist")
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **k: calls.append(a))
    desktop.set_login(True, tmp_path, 8484)
    assert desktop.at_login() and "--serve" in desktop.AGENT.read_text() and calls
    desktop.set_login(False, tmp_path, 8484)
    assert not desktop.at_login()


def test_network_signature(monkeypatch):
    monkeypatch.undo()
    sign = "IPv4.Router=192.168.1.1;IPv4.RouterHardwareAddress=00:1a:2b:3c:4d:5e"

    def look(ip="192.168.1.5", signature=sign, service="AB-12"):
        def run(cmd, ask=None):
            if "Global" in ask:
                return f"<dictionary> {{\n  PrimaryInterface : en0\n  PrimaryService : {service}\n}}" if service else "  No such key\n"
            assert service in ask
            return f"<dictionary> {{\n  Addresses : <array> {{\n    0 : {ip}\n  }}\n  NetworkSignature : {signature}\n}}"
        monkeypatch.setattr(net, "_seen", (-99.0, None))
        monkeypatch.setattr(net, "_run", run)
        return net.current()
    assert look() == {"id": sign, "ip": "192.168.1.5"}
    assert look(ip="8.8.8.8") is None and look(service="") is None
    assert look(signature="IPv4.Router=192.168.1.1") is None and look(signature="VPN.RemoteAddress=x") is None


def test_restart_keeps_the_private_link(tmp_path):
    """Runs the real program: the same process comes back, with the same link, and does not log anyone out."""
    import subprocess, sys, time, urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([sys.executable, "-m", "fourwalls", "--data", str(tmp_path / "d"), "--port", str(port), "--serve"], cwd=desktop.ROOT)

    def wait(since=0):
        for _ in range(150):
            if (url := desktop.running(tmp_path / "d", port)) and (tmp_path / "d/session").stat().st_mtime_ns > since:
                return url
            time.sleep(0.1)
        raise AssertionError("Fourwalls did not start")
    try:
        before = wait()
        started = (tmp_path / "d/session").stat().st_mtime_ns
        base = f"http://127.0.0.1:{port}"
        web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        web.open(before)
        web.open(urllib.request.Request(base + "/setup", b"passphrase=correct+horse+battery&again=correct+horse+battery", {"Origin": base}))
        assert b"Restarting" in web.open(urllib.request.Request(base + "/settings/restart", b"", {"Origin": base})).read()
        assert wait(started) == before and p.poll() is None
        assert web.open(base + "/").url == base + "/unlock"  # the cookie still works; without the Keychain it asks for the passphrase
        web.open(urllib.request.Request(base + "/unlock", b"passphrase=correct+horse+battery", {"Origin": base}))
        assert b"is closed" in web.open(urllib.request.Request(base + "/settings/close", b"", {"Origin": base})).read()
        assert p.wait(10) == 0  # a clean end, so macOS does not start it again
    finally:
        p.terminate()
        p.wait(10)


def test_each_device_chooses(app):
    d = paired(app, app.state.ids["kavya"])
    assert "Show amounts" in d.post("/hide", data={"on": "1", "back": "/spending"}).text
    assert "Show amounts" in d.get("/transactions").text
    assert [r[0] for r in app.state.store.c.execute("SELECT key FROM settings WHERE key LIKE 'hide-%'")] == ["hide-1"]
