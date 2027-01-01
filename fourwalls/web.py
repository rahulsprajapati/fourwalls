"""Pages and access control. Other devices get in only through `lan_app`, on approved networks, after pairing."""
import asyncio
import hashlib
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import keyring
from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from starlette.formparsers import MultiPartParser

from . import ask, costs, desktop, export, goldrate, hide, home, invest, ledger, loans, messages, net, plan, readers, remind, reports, suggest, tax, template
from .db import MIN_PASSPHRASE, Store, WrongPassphrase
from .parse import ROLE_LABELS, empty, is_investment, parse, parse_date, parse_deel, rupees, says_empty, signature, to_paise

HERE = Path(__file__).parent
log = logging.getLogger("fourwalls")
MultiPartParser.spool_max_size = 64 * 1024 * 1024  # keep uploads in memory, never in an unencrypted temporary file
TYPES = {"savings": "Savings", "current": "Current", "card": "Credit card", "cash": "Cash", "deel": "Deel"}


# What a paired device may open. A person's device gets only this list; every other page is refused.
PERSON = {"GET": r"/|/import|/import/([0-9a-f]+(/map|/page/\d+)?|reading)|/transactions|/tx/\d+|/spending|/cash|/receipt/\d+|/statements/\d+",
          "POST": r"/hide|/import|/import/[0-9a-f]+/(password|columns|kind|empty|map|save|discard)|/statements/(undo|\d+(/undo)?)|/cash|/cash/count|/cash/\d+/delete"}
# Never from another device, not even an admin's
MAC_ONLY = r"/((setup|unlock|restore|backup|settings|devices)(/.*)?|messages/(build|show|on|off|fetch|forget))"
BUDGET = ledger.CATEGORIES[:ledger.CATEGORIES.index("Salary")]  # the ones money is spent on
# The pages behind "More": (title, [(address, name, icon, what it is for)])
MORE = [("Look closer", [("/overview", "Month in detail", "web", "Every person, account and month"), ("/transactions", "All payments", "strands", "Find or correct one payment"), ("/ask", "Ask", "ask", "Type a question in plain words"),
                         ("/cash", "Cash", "note", "ATM withdrawals and what you spent in cash"), ("/charges", "Bank charges", "globe", "Fees and foreign currency costs")]),
        ("What you own and owe", [("/net-worth", "Net worth", "anchor", "Everything you own, minus what you owe"), ("/loans", "Loans", "house", "Home loans, business loans and EMIs"),
                                  ("/plan", "Budgets and goals", "aim", "Set limits, save for something, see regular payments")]),
        ("Tax and work", [("/tax", "Tax", "mallet", "How much tax you may owe, and when"), ("/business", "Work expenses", "case", "Costs that can lower your tax if you have a business"), ("/salaries", "People you pay", "note", "Salaries, and the tax you hold back from them (TDS)")]),
        ("Set up", [("/people", "People and accounts", "mask", "Who is in the family and what belongs to whom"), ("/messages", "Bank messages", "bubble", "Read bank texts between statements"), ("/backup", "Backup", "cocoon", "Keep a safe copy of your data"),
                    ("/devices", "Phones and devices", "signal", "Open Fourwalls on a phone at home"), ("/settings", "Settings", "gear", "Reminders, passphrase and restart")])]
PLAIN_WORDS = {"TDS": "Tax held back (TDS)", "TCS": "Tax added by the seller (TCS)", "GST": "GST paid to the government", "Forex markup": "Foreign currency fee", "GST on charges": "Tax on bank fees (GST)",
               "Loan / EMI": "Loan payment (EMI)", "Untracked cash": "Cash not explained", "Own transfer": "Between your own accounts", "Office": "Office and workspace", "Professional fees": "Accountant, lawyer and other fees"}  # shown in place of a category's name
PLAIN = {"backup.html", "devices.html", "pair.html", "settings.html", "setup.html", "unlock.html"}  # no amounts here, but codes and file names that must stay readable
MAX_UPLOAD = 100 * 1024 * 1024
MAX_WAITING = 40  # uploads held in memory until they are saved
MAP_PAGES = 3  # shown for pointing at data; the columns then apply to every page


def money(p, sign=True):
    return "" if p is None else ("-" if sign and p < 0 else "") + "₹" + rupees(p, sign=False)


@pass_context
def units(context, qty):
    """Units times today's price would give the amount away."""
    return hide.DOTS if context.get("hide") else invest.show(qty)


def day(s):
    return date.fromisoformat(str(s)).strftime("%d %b %Y").lstrip("0") if s else ""


def month_name(m):
    """The name of a month or of any other period in the menu."""
    if m == "all":
        return "All time"
    if m.startswith("fy"):
        return f"FY {m[2:]}-{(int(m[2:]) + 1) % 100:02}"
    if "-" not in m:
        return m
    return date.fromisoformat(m + "-01").strftime("%b %Y")


def need_columns(roles):
    if not ({"date", "desc"} <= roles.keys() and ("amount" in roles or {"debit", "credit"} <= roles.keys())):
        raise ValueError("Choose the date, the description, and either one amount column or both money out and money in.")


def paise(text):
    v = to_paise(text)[0]
    if v is None:
        raise ValueError("Enter the amount as a number, for example 1250.50.")
    return v


class Keys:
    """Secrets kept in the Mac's Keychain, separately for each data folder."""
    def __init__(self, folder):
        self.name = str(Path(folder).resolve())

    def get(self, what):
        try:
            return keyring.get_password("Fourwalls " + what, self.name)
        except Exception:
            log.warning("The Keychain could not be read.")

    def set(self, what, value):
        try:
            keyring.set_password("Fourwalls " + what, self.name, value)
        except Exception:
            log.warning("The Keychain could not be written.")

    def forget(self):
        for what in ("passphrase", "email password", "file passwords"):
            try:
                if self.get(what) is not None:
                    keyring.delete_password("Fourwalls " + what, self.name)
            except Exception:
                log.warning("The Keychain could not be changed.")

    def files(self):
        return json.loads(self.get("file passwords") or "[]")


def create_app(folder, token=None, port=8484, lan_port=None):
    store, keys, token = Store(folder), Keys(folder), token or secrets.token_urlsafe(32)
    pending = {}  # uploads being reviewed; held in memory only
    lately = {}  # {who uploaded: {statement: transactions that were already there}} since the last upload; held in memory only
    ideas = {}  # category suggestions waiting for a yes; held in memory only
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    lan_port, pairing = lan_port or port + 1, net.Pairing()

    def unlock_from_keychain():
        if store.exists and not store.c and (p := keys.get("passphrase")):
            try:
                store.open(p)
            except WrongPassphrase:
                pass

    def daily_backup():
        if not store.c or store.get("backup_daily") != "1" or not store.get("backup_folder"):
            return
        last = store.get("backup_last")
        if last and datetime.now() - datetime.fromisoformat(last) < timedelta(hours=24):
            return
        try:
            store.backup(store.get("backup_folder"))
            store.set("backup_last", datetime.now().isoformat(timespec="seconds"))
            store.set("backup_error", "")
        except Exception as e:
            store.set("backup_error", str(e) or type(e).__name__)

    def mail_settings():
        return json.loads(store.get("email") or "{}")

    async def send_reminders():
        """Each reminder goes out once per channel. A failed one is tried again next time."""
        if not store.c:
            return
        found = remind.messages(store.c, date.today(), store.get("remind_tax", "1") == "1")
        cfg, by_mac = mail_settings(), store.get("remind_mac", "1") == "1"
        sent = {r[0] for r in store.c.execute("SELECT key FROM sent")}

        def done(channel, items):
            if store.c:
                store.c.executemany("INSERT OR IGNORE INTO sent VALUES(?,?)", [(channel + m[0], date.today().isoformat()) for m in items])
                store.c.commit()
        for m in found if by_mac else []:
            if "mac:" + m[0] not in sent and await asyncio.to_thread(remind.notify, m[1]):
                done("mac:", [m])
        new = [m for m in found if "email:" + m[0] not in sent]
        if cfg.get("on") and new:
            try:
                await asyncio.to_thread(remind.email, cfg, keys.get("email password") or "", remind.lines(new, cfg.get("amounts")))
                done("email:", new)
                problem = ""
            except ValueError as e:
                problem = str(e)
            if store.c:
                store.set("email_error", problem)

    async def read_messages():
        """Asks the separate reader for new bank messages. A week is read again each time, because messages can reach the Mac late."""
        c = store.c
        if not c or store.get("msg_on") != "1" or not messages.reader_ready():
            return
        since = datetime.fromisoformat(store.get("msg_from"))
        if last := store.get("msg_last"):
            since = max(since, datetime.fromisoformat(last) - timedelta(days=7))
        codes = [r["code"] for r in c.execute("SELECT code FROM senders")]
        try:
            rows, problem = await asyncio.to_thread(messages.fetch, since.timestamp(), codes), ""
        except (ValueError, OSError) as e:
            rows, problem = [], str(e)
        if store.c is not c or store.get("msg_on") != "1":  # locked, restored or turned off meanwhile
            return
        if messages.add(c, rows):
            ledger.refresh(c)
        c.commit()
        store.set("msg_error", problem)
        if not problem:
            store.set("msg_last", datetime.now().isoformat(timespec="seconds"))

    def here():
        """The network in use, if the user has approved it and access is on."""
        now = net.current() if store.c and store.get("lan_on") == "1" else None
        return now if now and store.c.execute("SELECT 1 FROM networks WHERE id=?", (now["id"],)).fetchone() else None

    async def sync_lan():
        now = here()
        await lan.sync(now and now["ip"], *(net.certificate(store) if now else ()))

    @asynccontextmanager
    async def life(app):
        unlock_from_keychain()

        async def loop():
            slow = None
            while True:
                try:
                    await sync_lan()
                    # Wall clock, so a Mac that slept catches up as soon as it wakes
                    if store.c and (not slow or datetime.now() - slow > timedelta(minutes=30)):
                        slow = datetime.now()
                        daily_backup()
                        await read_messages()
                        await send_reminders()
                except Exception:
                    log.exception("Background work failed")
                await asyncio.sleep(10)
        task = asyncio.create_task(loop())
        yield
        task.cancel()
        await lan.stop()
        store.close()

    app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.token, app.state.pending, app.state.pairing, app.state.send_reminders = store, token, pending, pairing, send_reminders

    async def lan_app(scope, receive, send):
        await app({**scope, "lan": True}, receive, send)
    app.state.lan_app, lan = lan_app, net.Lan(lan_app, lan_port)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    pages = Jinja2Templates(directory=HERE / "templates")
    pages.env.filters.update(money=money, day=day, month=month_name, units=units, price=plan.show_price, clear=suggest.clear, plain=lambda k: PLAIN_WORDS.get(k, k))
    pages.env.globals.update(TYPES=TYPES, KINDS=ledger.KINDS, CATEGORIES=ledger.CATEGORIES)

    # All handlers are async and never await while using the database, so requests take turns on the one connection.
    def refuse_lan(request):
        """The answer for a device that may not have this page, or None if it may."""
        now, path, get = here(), request.url.path, request.method == "GET"
        name = {f"{net.hostname()}:{lan_port}", f"{now['ip']}:{lan_port}"} if now else set()
        host = request.headers.get("host", "").lower()
        if host not in name or request.method not in PERSON:
            return Response("Not allowed", 403)
        if not get:
            size = request.headers.get("content-length", "")
            if request.headers.get("origin", "").lower() != f"https://{host}":
                return Response("Not allowed", 403)
            if not size.isdigit() or int(size) > (1000 if path == "/pair" else MAX_UPLOAD):
                return Response("Too large", 413)
        if path.startswith("/static/"):
            return None
        d = store.c.execute("SELECT d.*, COALESCE(e.merged_into, e.id) AS person FROM devices d LEFT JOIN entities e ON e.id=d.entity_id WHERE d.token=?",
                            (net.digest(request.cookies.get("fourwalls_device", "")),)).fetchone()
        if not d:
            return None if path == "/pair" else RedirectResponse("/pair", 303) if get else Response("Not allowed", 403)
        if d["seen"] != date.today().isoformat():
            store.c.execute("UPDATE devices SET seen=? WHERE id=?", (date.today().isoformat(), d["id"]))
            store.c.commit()
        request.state.only, request.state.paired, request.state.device = d["person"], True, d["id"]
        if path == "/pair":
            return RedirectResponse("/", 303)
        if re.fullmatch(MAC_ONLY, path) or (d["entity_id"] and not re.fullmatch(PERSON[request.method], path)):
            return page(request, "problem.html", status=403, message="This page is not available on this device.")

    def secure(r, path):
        r.headers.setdefault("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        if not path.startswith("/static/"):
            r.headers["Cache-Control"] = "no-store"
        return r

    @app.middleware("http")
    async def guard(request: Request, call_next):
        request.state.lan, request.state.only, request.state.paired = bool(request.scope.get("lan")), None, False
        if request.state.lan:
            return secure(refuse_lan(request) or await call_next(request), request.url.path)
        # Stops other websites (and other users of this Mac) from reaching the app through localhost
        if request.headers.get("host") not in hosts:
            return Response("Not allowed", 403)
        path = request.url.path
        if not path.startswith("/static/"):
            if (t := request.query_params.get("t")) and secrets.compare_digest(t.encode(), token.encode()):
                r = RedirectResponse("/", 303)
                r.set_cookie("fourwalls", token, httponly=True, samesite="strict")
                return r
            if not secrets.compare_digest(request.cookies.get("fourwalls", "").encode(), token.encode()):
                return HTMLResponse("<h1>Open Fourwalls from its own window</h1><p>Start Fourwalls again and use the page it opens.</p>", 403)
            if request.method == "POST" and request.headers.get("origin") != f"http://{request.headers['host']}":
                return Response("Not allowed", 403)
            if not store.exists and path not in ("/setup", "/restore"):
                return RedirectResponse("/setup", 303)
            if store.exists and not store.c and path not in ("/unlock", "/restore"):
                return RedirectResponse("/unlock", 303)
        return secure(await call_next(request), path)

    @app.exception_handler(ValueError)
    async def problem(request, e):
        if store.c:
            store.c.rollback()
        return page(request, "problem.html", status=400, message=str(e))

    @app.exception_handler(Exception)
    async def crash(request, e):
        if store.c:
            store.c.rollback()
        return page(request, "problem.html", status=500, message="Something went wrong inside Fourwalls. Nothing was saved. The details are in the window where Fourwalls was started.")

    def page(request, name, status=200, **data):
        lan, only = getattr(request.state, "lan", False), getattr(request.state, "only", None)
        data.update(only=only, mac=not lan)
        whole = data.pop("whole", None)
        if store.c and (not lan or getattr(request.state, "paired", False)):
            data["hide"] = store.get(hide_key(request)) == "1"
            data.setdefault("n_attention", 0 if only else len(home.todo(store.c)))
            data.setdefault("n_pending", len(waiting(only)))
        if not data.get("hide") or name in PLAIN:
            return pages.TemplateResponse(request, name, data, status_code=status)
        amount, data["whole"] = whole or reports.usual_month(store.c, only)
        if amount <= 0:
            data["whole"] = ""
        return HTMLResponse(hide.hide(pages.get_template(name).render(request=request, **data), amount), status)

    def hide_key(request):
        """Each device chooses for itself."""
        return f"hide-{getattr(request.state, 'device', 'mac')}"

    def waiting(only):
        return {k: up for k, up in pending.items() if up["by"] == only}

    def lists(only, staff=True):
        """People and accounts for the filters, cut down to one person where needed."""
        return dict(owners=[o for o in ledger.owners(store.c, staff) if not only or o["id"] == only], accounts=[a for a in reports.accounts(store.c, staff) if not only or a["owner"] == only])

    def own(only, table, row):
        """Stops a person's device from acting on anything that is not theirs, without saying that it exists."""
        sql = {"tx": "SELECT 1 FROM every WHERE id=? AND owner=?",
               "statements": "SELECT 1 FROM statements s JOIN accounts a ON a.id=s.account_id JOIN entities e ON e.id=a.entity_id WHERE s.id=? AND COALESCE(e.merged_into,e.id)=?"}[table]
        if only and not store.c.execute(sql, (row, only)).fetchone():
            raise ValueError("That no longer exists.")

    def go(path, **q):
        return RedirectResponse(path + ("?" + urlencode(q) if q else ""), 303)

    def months_with_data(only=None, owner=None, account=None):
        sql, args = reports.scope(owner, account, only)
        r = store.c.execute(f"SELECT min(date), max(date) FROM {reports.view(only, owner, account)} WHERE 1{sql}", args).fetchone()
        return reports._periods(r[0], r[1], "month") if r[0] else [date.today().isoformat()[:7]]

    def pick_period(m, months, default=None):
        """(chosen period, its first and last day, what the menu offers)"""
        m = m if re.fullmatch(r"all|(fy)?(19|20)\d\d|(19|20)\d\d-(0[1-9]|1[0-2])", m) else default or months[-1]
        fy = lambda x: "fy" + reports.fy_start(date.fromisoformat(x + "-01"))[:4]
        now, listed = fy(date.today().isoformat()[:7]), {*months, *([m] if "-" in m else [])}
        newest = lambda found, also: sorted({*found, *([m] if also else [])} - {now}, reverse=True)
        offer = dict(now=now, months=newest(listed, False), years=newest((x[:4] for x in listed), m.isdigit()), fys=newest(map(fy, listed), m.startswith("fy")))
        return m, None if m == "custom" else reports.period_range(m), offer

    def within(months, span):
        return [x for x in months if span[0] <= x + "-01" <= span[1]]

    def number(x):
        return int(x) if x and str(x).isdigit() else None

    # ---------- setup ----------

    @app.get("/setup")
    async def setup(request: Request):
        return go("/") if store.exists else page(request, "setup.html", least=MIN_PASSPHRASE)

    @app.post("/setup")
    async def do_setup(passphrase: str = Form(), again: str = Form(), remember: str = Form("")):
        if store.exists:
            return go("/")
        if passphrase != again:
            raise ValueError("The two passphrases are different. Go back and type them again.")
        store.create(passphrase)
        if remember:
            keys.set("passphrase", passphrase)
        return go("/")

    @app.get("/unlock")
    async def unlock(request: Request):
        return go("/") if store.c else page(request, "unlock.html")

    @app.post("/unlock")
    async def do_unlock(request: Request, passphrase: str = Form(), remember: str = Form("")):
        try:
            store.open(passphrase)
        except WrongPassphrase:
            await asyncio.sleep(1)
            return page(request, "unlock.html", status=400, wrong=True)
        if remember:
            keys.set("passphrase", passphrase)
        return go("/")

    @app.post("/restore")
    async def restore(file: UploadFile, passphrase: str = Form(), remember: str = Form("")):
        data = await file.read()
        try:
            store.restore(data, passphrase)
        except WrongPassphrase:
            raise ValueError("The passphrase does not open this backup, or the file is not a Fourwalls backup. Nothing was changed.")
        pending.clear()
        lately.clear()
        ideas.clear()
        await sync_lan()
        if remember or keys.get("passphrase"):
            keys.set("passphrase", passphrase)
        return go("/")

    @app.post("/hide")
    async def hide_amounts(request: Request, on: str = Form(""), back: str = Form("/")):
        store.set(hide_key(request), "1" if on else "0")
        return RedirectResponse(back if re.match(r"/(?![/\\])", back) else "/", 303)

    # ---------- overview ----------

    @app.get("/")
    async def home_page(request: Request, m: str = "", owner: str = "", account: str = ""):
        if request.state.only:
            return go("/spending")
        if m or owner or account:  # a bookmark from before Home was a page of its own
            return go("/overview", m=m, owner=owner, account=account)
        h, items = home.story(store.c), home.todo(store.c)
        return page(request, "home.html", h=h, whole=(h["s"]["income"], "what was earned in that month") if h and h["s"]["income"] > 0 else None, soon=home.soon(store.c), todo=items, n_attention=len(items), today=date.today().isoformat())

    @app.get("/more")
    async def more(request: Request):
        return page(request, "more.html", groups=MORE)

    @app.get("/overview")
    async def overview(request: Request, m: str = "", owner: str = "", account: str = ""):
        c = store.c
        if not c.execute("SELECT 1 FROM tx").fetchone():
            return go("/")
        months = months_with_data()
        month, (start, end), offer = pick_period(m, months)
        who, acc = number(owner), number(account)
        # All time is shown year by year, a year month by month, and a single month beside the latest twelve
        flow = sorted({"fy" + reports.fy_start(date.fromisoformat(x + "-01"))[:4] for x in months}) if month == "all" else months[-12:] if "-" in month else within(months, (start, end))
        s = reports.summary(c, start, end, who, acc)
        return page(request, "overview.html", month=month, offer=offer, whole=(s["income"], "what was earned in the time you chose") if s["income"] > 0 else None,
                    s=s, usual=None if acc else plan.usual(c, who), groups=reports.overview(c, start, end), flow=reports.cashflow(c, flow, who, acc),
                    owners=ledger.owners(c), accounts=reports.accounts(c), who=who, acc=acc, missing=reports.missing(c), dues=reports.dues(c),
                    unconfirmed=c.execute("SELECT count(*) FROM v WHERE msg_id IS NOT NULL AND date BETWEEN ? AND ?", (start, end)).fetchone()[0],
                    unaccounted=sum(w["unaccounted"] for w in reports.wallets(c, start, end)))

    @app.post("/dues/{bill}/paid")
    async def paid(bill: str, undo: str = Form(""), back: str = Form("")):
        table = "messages" if bill.startswith("m") else "statements"
        store.c.execute(f"UPDATE {table} SET paid_on=? WHERE id=?", (None if undo else date.today().isoformat(), number(bill.removeprefix("m"))))
        store.c.commit()
        return go("/overview" if back == "/overview" else "/")

    # ---------- import ----------

    def look(up):
        """Works out what an upload is. Leaves it asking for a password or columns if needed."""
        up.update(state="", st=None, deel=None, inv=None, message="", mapped=False)
        doc = None
        for p in [up.get("password"), up.get("also"), None, *([] if up["by"] else keys.files())]:  # saved passwords could open someone else's file
            try:
                doc = readers.read(up["raw"], up["name"], p)
                up["opened"] = p
                break
            except readers.NeedPassword:
                continue
            except readers.Unreadable as e:
                up.update(state="error", message=str(e))
                return
        if not doc:
            up.update(state="password", message="That password did not open the file." if up.get("password") else "")
            return
        up["doc"] = doc
        layouts = {r["signature"]: json.loads(r["roles"]) for r in store.c.execute("SELECT * FROM layouts")}
        saved = {k: layouts.pop(k) for k in list(layouts) if k.startswith("pdf:")}
        up["deel"] = parse_deel(doc)
        if up.get("empty"):  # the user said so
            up.update(state="ready", st=not up.get("kind") and template.nothing(doc, saved) or empty(doc, up.get("kind")))
        elif up["deel"]:
            up["state"] = "deel"
        elif inv := invest.read(doc):
            up.update(state="invest", inv=inv) if not up["by"] else up.update(state="error", message="Investment files can be imported only on the Mac.")
        elif not up.get("kind") and template.best(doc, saved, None):  # before the next check, which a bill that mentions a fund would fail
            up.update(state="ready", st=template.best(doc, saved, template.fuller(doc, parse(doc, {**layouts, **up.get("roles", {})}))))
        elif is_investment(doc) and invest.is_profit_report(doc):
            up.update(state="error", message="This is a profit and loss file. You do not need it: Fourwalls works out profit and loss from your tradebook, which has the date of every buy and sell. "
                      "Add the Zerodha tradebook for each year since you first bought shares, and your holdings file. The steps are on the Add statements page, under How to get your files from Zerodha.")
        elif is_investment(doc):
            up.update(state="error", message="This looks like an investment file in a layout Fourwalls does not know. It reads Zerodha holdings and tradebooks, and detailed mutual fund statements from CAMS or KFintech.")
        else:
            up["st"] = template.fuller(doc, parse(doc, {**layouts, **up.get("roles", {})}, up.get("kind")))
            if not up["st"]:
                none = empty(doc, up.get("kind"))
                up["st"] = none if says_empty(doc, none) else template.nothing(doc, saved)
            up["state"] = "ready" if up["st"] else "columns"
            if not up["st"] and not any(parse_date(c)[0] for g in doc.candidates for r in g for c in r):
                up.update(state="error", message="No transactions with dates were found in this file.")

    def keep(up, owner):
        """Saves a statement that was read, and the template drawn for it."""
        st, c = up["st"], store.c
        _, hidden = ledger.save(c, st, owner, up["digest"])
        if up.get("mapped"):
            c.execute("INSERT OR REPLACE INTO layouts VALUES(?,?)", (template.key(up["doc"], st.template), json.dumps({**st.template, "bank": st.bank, "kind": st.kind})))
            c.commit()
        note(up, hidden)

    def note(up, hidden):
        lately.setdefault(up["by"], {})[store.c.execute("SELECT id FROM statements WHERE hash=?", (up["digest"],)).fetchone()[0]] = hidden

    def settle(key):
        """Saves a waiting file without a question, if it adds up and its account is known beyond doubt."""
        up = pending[key]
        st = up["st"]
        if up["state"] != "ready" or up["mapped"] or st.status != "ok" or st.ocr or not (st.start and st.end) or not (acc := ledger.belongs(store.c, st, up["by"])):
            return
        st.kind = acc["type"]  # savings and current look alike, so the user's earlier answer counts
        try:
            keep(up, acc["owner"])
            del pending[key]
        except ValueError as e:  # the same file twice in one upload
            up.update(state="error", message=str(e))

    def onward(by, key=None):
        """The next page after an answer: files to read again, then this file, then the next question."""
        left = waiting(by)
        if any(up["state"] == "reading" for up in left.values()):
            return go("/import/reading")
        key = key if key in left else next((k for k, up in left.items() if up["state"] != "error"), None)
        return go(f"/import/{key}" if key else "/import")

    @app.get("/import")
    async def imports(request: Request, account: str = "", check: str = ""):
        only = request.state.only
        done = store.c.execute("SELECT s.*, a.bank, a.type, a.last4, o.name AS owner_name, o.staff, (SELECT count(*) FROM tx WHERE statement_id=s.id) + (SELECT count(*) FROM deel WHERE statement_id=s.id) AS n "
                               "FROM statements s JOIN accounts a ON a.id=s.account_id JOIN entities e ON e.id=a.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) WHERE ? IN (0, o.id) ORDER BY s.id DESC", (only or 0,)).fetchall()
        mine = [] if only else [(r[0], json.loads(r[1])) for r in store.c.execute("SELECT signature, roles FROM layouts WHERE signature LIKE 'pdf:%' ORDER BY signature")]
        kept = {s["account_id"]: s for s in done}
        shown = [s for s in done if number(account) in (None, s["account_id"]) and check in ("", s["status"])]
        return page(request, "import.html", pending=waiting(only), done=shown, n_done=len(done), accounts=sorted(kept.values(), key=lambda s: (s["owner_name"], s["bank"], s["last4"])), account=number(account), check=check, templates=mine,
                    fresh=(fresh := [s for s in done if s["id"] in lately.get(only, {})]), hidden=sum(lately[only][s["id"]] for s in fresh), gaps=[a for a in reports.missing(store.c) if a["id"] in {s["account_id"] for s in fresh}])

    @app.post("/templates/delete")
    async def forget_template(key: str = Form()):
        store.c.execute("DELETE FROM layouts WHERE signature=? AND signature LIKE 'pdf:%'", (key,))
        store.c.commit()
        return go("/import")

    @app.post("/import")
    async def upload(request: Request, files: list[UploadFile]):
        files, last = [f for f in files if f.filename], None
        if len(files) > MAX_WAITING:
            raise ValueError(f"Choose up to {MAX_WAITING} files at a time.")
        lately.pop(request.state.only, None)
        for f in files:
            raw = await f.read(readers.MAX_BYTES + 1)
            up = {"raw": raw, "name": Path(f.filename).name[:120], "digest": hashlib.sha256(raw).hexdigest(), "st": None, "by": request.state.only}
            if store.c.execute("SELECT 1 FROM statements WHERE hash=? UNION SELECT 1 FROM invest_files WHERE hash=?", (up["digest"],) * 2).fetchone():
                up.update(state="error", message="This exact file has already been imported.")
            else:
                up["state"] = "reading"  # several are read one at a time by the page below, which shows how far it is
            last = secrets.token_hex(8)
            pending[last] = up
            while len(pending) > MAX_WAITING:
                pending.pop(next(iter(pending)))
        if len(files) == 1 and pending[last]["state"] == "reading":
            read_one(last)
        return go(f"/import/{last}" if last in pending else "/import") if len(files) == 1 else go("/import/reading")

    def read_one(key):
        up = pending[key]
        up.update(state="error", message="This file could not be read.")  # stays if reading it fails, so the rest can go on
        look(up)
        settle(key)

    @app.get("/import/reading")  # before /import/{key}
    async def reading(request: Request, of: str = "", next: str = ""):
        """Each visit reads one file and shows how many are done; the page then asks for the next by itself."""
        left = [(key, up["name"]) for key, up in waiting(request.state.only).items() if up["state"] == "reading"]
        of = max(number(of) or 0, len(left))
        if next and left:
            read_one(left.pop(0)[0])
        return page(request, "reading.html", n=of - len(left), of=of, file=left[0][1]) if left else go("/import")

    def held(request, key):
        if key not in waiting(request.state.only):
            raise ValueError("This upload is no longer waiting. Upload the file again.")
        return pending[key]

    @app.get("/import/{key}")
    async def review(request: Request, key: str):
        up, c = held(request, key), store.c
        if up["state"] == "reading":
            return go("/import/reading")
        data = dict(key=key, up=up, more=sum(u["state"] != "error" for k, u in waiting(up["by"]).items() if k != key), owners=lists(up["by"], up["state"] == "ready")["owners"], roles=ROLE_LABELS)
        if up["state"] == "columns":
            grid = max(up["doc"].candidates, key=lambda g: sum(any(parse_date(x)[0] for x in r) for r in g))
            first = next(i for i, r in enumerate(grid) if any(parse_date(x)[0] for x in r))
            data.update(sample=grid[max(0, first - 2):first + 8], width=max(len(r) for r in grid[first:first + 8]))
        elif up["state"] == "invest":
            exact, near = ledger.match_owner(c, up["inv"]["holder"]) if up["inv"]["holder"] else (None, [])
            data.update(known=exact, near=near)
        elif up["st"]:
            st = up["st"]
            known = None if up["by"] else ledger.find_account(c, st.bank, st.last4, st.kind)
            exact, near = (up["by"], []) if up["by"] else ledger.match_owner(c, st.holder)
            if st.kind != "card" and st.closing is None and st.rows and all(r.balance is None for r in st.rows):
                acc = ledger.find_account(c, st.bank, st.last4, st.kind)
                before = (None, None) if not acc or up["by"] not in (None, acc["owner"]) else reports.bank_balance(c, acc["id"], (st.start - timedelta(days=1)).isoformat())[:2]
                moved = sum(r.amount for r in st.rows)
                near_enough = before[0] is not None and reports.follows(before[1], st.start.isoformat())
                data.update(no_balance=True, moved=moved, before=before if near_enough else None)
            data.update(st=st, sure=ledger.belongs(c, st, up["by"]), saved_as=known, known=known["owner"] if known else exact, near=[] if known else near, guess=ledger.guess_kind(st.holder, st.kind))
        return page(request, "review.html", **data)

    @app.post("/import/{key}/password")
    async def password(request: Request, key: str, password: str = Form(), remember: str = Form("")):
        up = held(request, key)
        up["password"] = password
        look(up)
        if up["state"] != "password" and remember and not up["by"]:
            keys.set("file passwords", json.dumps(list(dict.fromkeys([password, *keys.files()]))[:30]))
        if up["state"] != "password":
            settle(key)
            for other in waiting(up["by"]).values():  # one password often opens every file from a bank
                if other["state"] == "password":
                    other.update(state="reading", also=password)
        return onward(up["by"], key)

    @app.post("/import/{key}/columns")
    async def columns(request: Request, key: str):
        up, form = held(request, key), await request.form()
        roles = {}
        for k, role in form.items():
            if role in ROLE_LABELS:
                if role in roles:
                    raise ValueError(f"\"{ROLE_LABELS[role]}\" was chosen for two columns.")
                roles[role] = int(k.removeprefix("col"))
        need_columns(roles)
        at = roles["date"]
        for g in up["doc"].candidates:
            i = next((i for i, r in enumerate(g) if at < len(r) and parse_date(r[at])[0]), None)
            if i is None:
                continue
            named = i > 0 and any(re.search(r"[A-Za-z]", x) for x in g[i - 1])
            if not named:
                g.insert(i, ["fourwalls columns"])
                i += 1
            sig = signature(g[i - 1])
            up.setdefault("roles", {})[sig] = roles
            st = parse(up["doc"], up["roles"], up.get("kind"))
            if st:
                up.update(state="ready", st=st)
                if named:
                    store.c.execute("INSERT OR REPLACE INTO layouts VALUES(?,?)", (sig, json.dumps(roles)))
                    store.c.commit()
                return go(f"/import/{key}")
        raise ValueError("No transactions could be read with those columns. Go back and check them.")

    @app.post("/import/{key}/kind")
    async def read_as(request: Request, key: str, kind: str = Form()):
        up = held(request, key)
        if kind not in ("savings", "card"):
            raise ValueError("Choose the account type.")
        if up["st"] and up["st"].template:
            t = {**up["st"].template, "kind": kind}
            up.update(st=template.read(up["doc"], t), mapped=True)
        else:
            up.update(kind=kind, empty=bool(up["st"] and not up["st"].rows))
            look(up)
        return go(f"/import/{key}")

    @app.post("/import/{key}/empty")
    async def has_nothing(request: Request, key: str):
        up = held(request, key)
        if not up.get("doc"):
            raise ValueError("This file could not be opened.")
        up["empty"] = True
        look(up)
        return go(f"/import/{key}")

    def mappable(request, key):
        up = held(request, key)
        if not up.get("doc") or not up["doc"].pages:
            raise ValueError("Only PDF files can be shown here.")
        return up, up["doc"]

    @app.get("/import/{key}/page/{number}")
    async def pdf_page(request: Request, key: str, number: int):
        up, doc = mappable(request, key)
        if number >= min(len(doc.pages), MAP_PAGES):
            raise ValueError("That page does not exist.")
        # Not in a thread: the PDF library crashes the whole program if two pages are drawn at once
        return Response(readers.picture(up["raw"], up["opened"], number), media_type="image/png")

    @app.get("/import/{key}/map")
    async def mapping(request: Request, key: str):
        up, doc = mappable(request, key)
        st = up["st"]
        t = (st and st.template) or {"columns": {}, "fields": {}}
        boxes = {r: f"0,{x0},0,{x1},1" for r, (x0, x1) in t["columns"].items()} | {f: ",".join(map(str, b)) for f, b in t["fields"].items()}
        return map_page(request, key, up, boxes, st.bank if st else "", st.kind if st else "savings")

    def map_page(request, key, up, boxes, bank, kind, problem="", seen=None):
        doc = up["doc"]
        return page(request, "map.html", status=400 if problem else 200, key=key, up=up, roles=ROLE_LABELS, fields=template.FIELDS, boxes=boxes, has_fields=bool(boxes.keys() & template.FIELDS.keys()), bank=bank, kind=kind, problem=problem, seen=seen, layout=template.masked(doc),
                    pages=min(len(doc.pages), MAP_PAGES), more=max(0, len(doc.pages) - MAP_PAGES), sizes=doc.pages)

    def marked(form):
        """The template drawn on the page, checked."""
        t = {"bank": form.get("bank", "").strip()[:40], "kind": form.get("kind"), "columns": {}, "fields": {}}
        if t["kind"] not in ("savings", "current", "card"):
            raise ValueError("Choose the account type.")
        for name in (*ROLE_LABELS, *template.FIELDS):
            if not (text := form.get(f"box_{name}")):
                continue
            n, *at = text.split(",") if re.fullmatch(r"\d{1,2}(,[01](\.\d{1,6})?){4}", text) else "00000"
            x0, y0, x1, y1 = map(float, at)
            if not (x0 < x1 <= 1 and y0 <= y1 <= 1):
                raise ValueError("One of the boxes could not be understood. Clear it and draw it again.")
            if name in ROLE_LABELS:
                t["columns"][name] = [x0, x1]
            else:
                t["fields"][name] = [int(n), x0, y0, x1, y1]
        need_columns(t["columns"])
        return t

    @app.post("/import/{key}/map")
    async def map_pdf(request: Request, key: str):
        (up, doc), form = mappable(request, key), await request.form()
        seen = None
        try:
            t = marked(form)
            if not (st := template.read(doc, t)):
                seen = [ROLE_LABELS[r] for r in t["columns"]], [row for lines in template.cells(doc, t["columns"]) for _, _, row, _ in lines if sum(map(bool, row)) > 1][:12]
                raise ValueError("No transactions could be read from those columns. Check that the date and amount boxes cover every entry.")
        except ValueError as e:  # shown on the same page, so the boxes already drawn are not lost
            return map_page(request, key, up, {k[4:]: v for k, v in form.items() if k.startswith("box_") and v}, form.get("bank", ""), form.get("kind"), str(e), seen)
        up.update(state="ready", st=st, deel=None, inv=None, message="", mapped=True, empty=False)
        return go(f"/import/{key}")

    def owner_from(form, only):
        c = store.c
        if only:
            return only
        if form.get("owner") != "new":
            if not number(form.get("owner")):
                raise ValueError("Choose who this belongs to.")
            return number(form["owner"])
        kind, parent = form.get("new_kind", "person"), number(form.get("new_parent"))
        if kind == "business" and not parent and form.get("parent_name", "").strip():
            parent = ledger.add_entity(c, form["parent_name"], "person", staff=bool(form.get("staff")))
        return ledger.add_entity(c, form.get("new_name", ""), kind, parent, bool(form.get("staff")))

    @app.post("/import/{key}/save")
    async def save(request: Request, key: str):
        up, form = held(request, key), await request.form()
        if up["state"] == "deel":
            _, hidden = ledger.save_deel(store.c, up["deel"], up["name"], owner_from(form, up["by"]), up["digest"])
            note(up, hidden)
        elif up["state"] == "invest":
            if up["inv"]["problem"] and not form.get("accept"):
                raise ValueError("Tick the box to confirm you have checked this file, or discard it.")
            invest.save(store.c, up["inv"], up["name"], owner_from(form, up["by"]), up["digest"], form.get("as_of"))
            del pending[key]
            return onward(up["by"]) if waiting(up["by"]) else go("/investments")
        elif up["state"] == "ready":
            st = up["st"]
            if (st.status != "ok" or st.ocr) and not form.get("accept"):
                raise ValueError("Tick the box to confirm you have checked this statement, or discard it.")
            if form.get("kind") not in ("savings", "current", "card"):
                raise ValueError("Choose the account type.")
            if (form["kind"] == "card") != (st.kind == "card"):
                raise ValueError("A bank account cannot be saved as a card, or a card as a bank account, because money in and out would be reversed.")
            st.kind, st.bank = form["kind"], form.get("bank", "").strip()[:40] or "Bank"
            st.last4 = re.sub(r"\D", "", form.get("last4", ""))[-4:]
            known = ledger.find_account(store.c, st.bank, st.last4, st.kind)
            if up["by"] and known and known["owner"] != up["by"]:
                raise ValueError("This account is already saved under someone else, so it cannot be added from this device.")
            if not st.rows:
                if not (form.get("start") and form.get("end")):
                    raise ValueError("Enter the dates this statement covers.")
                st.start, st.end = date.fromisoformat(form["start"]), date.fromisoformat(form["end"])
                if st.start > st.end:
                    raise ValueError("The statement's first day is after its last day.")
            if form.get("balance", "").strip() and st.closing is None and st.kind != "card":
                moved, value = sum(r.amount for r in st.rows), paise(form["balance"])
                st.opening = value if form.get("balance_at") == "start" else value - moved
                st.closing = st.opening + moved
            if form.get("due_date"):
                st.due_date = date.fromisoformat(form["due_date"])
            keep(up, owner_from(form, up["by"]))
        else:
            raise ValueError("This file is not ready to save.")
        del pending[key]
        for k, other in waiting(up["by"]).items():  # this answer may settle others
            if up.get("mapped") and other.get("doc") and not other["mapped"]:  # the new template may read them better
                other["state"] = "reading"
            else:
                settle(k)
        return onward(up["by"])

    @app.post("/import/{key}/discard")
    async def discard(request: Request, key: str):
        if key in waiting(request.state.only):
            del pending[key]
        return go("/import")

    @app.post("/statements/undo")  # before /statements/{sid}, which would take "undo" for a number
    async def undo_many(request: Request, id: list[int] = Form([])):
        if not id:
            raise ValueError("Tick the files to undo first.")
        for sid in id:
            own(request.state.only, "statements", sid)
        ledger.undo(store.c, *dict.fromkeys(id))
        return go("/import")

    @app.get("/statements/{sid}")
    async def statement(request: Request, sid: int, saved: str = ""):
        own(request.state.only, "statements", sid)
        return statement_page(request, sid, saved=bool(saved))

    def statement_page(request, sid, typed=None, error="", saved=False):
        s = store.c.execute("SELECT s.*, a.bank, a.type, a.last4 FROM statements s JOIN accounts a ON a.id=s.account_id WHERE s.id=? AND a.type IN('savings','current','card')", (sid,)).fetchone()
        if not s:
            raise ValueError("That import no longer exists.")
        rows = ledger.statement_rows(store.c, sid)
        also = {}  # the other files that have the same transaction
        for r in store.c.execute("SELECT t.id, s.file FROM tx t JOIN tx o ON COALESCE(o.dup_of,o.id)=COALESCE(t.dup_of,t.id) AND o.id<>t.id JOIN statements s ON s.id=o.statement_id WHERE t.statement_id=?", (sid,)):
            also.setdefault(r["id"], []).append(r["file"])
        return page(request, "statement.html", status=400 if error else 200, s=s, rows=rows, also=also, off=ledger.breaks(s, rows) if s["type"] != "card" else set(), typed=typed or {}, error=error, saved=saved)

    @app.post("/statements/{sid}")
    async def fix(request: Request, sid: int):
        own(request.state.only, "statements", sid)
        form = await request.form(max_fields=1_000_000)
        get = lambda k: " ".join(form.get(k, "").split())
        optional = lambda k: paise(get(k)) if get(k) else None

        def row(n):
            out, into = optional(f"out_{n}"), optional(f"in_{n}")
            if not get(f"date_{n}") or not get(f"descr_{n}"):
                raise ValueError("Every row needs a date and details.")
            if (out is None) == (into is None) or (out or into or 0) <= 0:
                raise ValueError(f"Enter either money out or money in, above zero, for \"{get(f'descr_{n}')[:50]}\".")
            return dict(date=date.fromisoformat(get(f"date_{n}")).isoformat(), descr=get(f"descr_{n}"), amount=into or -out, balance=optional(f"balance_{n}"))
        try:
            ids = [int(k[5:]) for k in form if re.fullmatch(r"date_\d+", k)]
            drop = {i for i in ids if form.get(f"drop_{i}")}
            fresh = [n for n in ("a", "b", "c") if any(get(f"{k}_{n}") for k in ("date", "descr", "out", "in", "balance"))]
            ledger.fix(store.c, sid, {i: row(i) for i in ids if i not in drop}, drop, [row(n) for n in fresh], optional("opening"), optional("closing"))
        except ValueError as e:  # shown on the same page, so what was typed is not lost
            store.c.rollback()
            return statement_page(request, sid, form, str(e))
        return go(f"/statements/{sid}", saved=1)

    @app.post("/statements/{sid}/undo")
    async def undo(request: Request, sid: int):
        own(request.state.only, "statements", sid)
        ledger.undo(store.c, sid)
        return go("/import")

    # ---------- transactions ----------

    @app.get("/transactions")
    async def transactions(request: Request, m: str = "", owner: str = "", account: str = "", kind: str = "", category: str = "", q: str = ""):
        only = request.state.only
        month, (start, end), offer = pick_period(m, months_with_data(only))
        sql, args = reports.scope(number(owner), number(account), only)
        for col, val in (("kind", kind), ("category", category)):
            if val:
                sql += f" AND {col}=?"
                args.append(val)
        if q:
            sql += " AND (instr(upper(descr),upper(?)) OR instr(upper(payee||note),upper(?)))"
            args += [q, q]
        rows = store.c.execute(f"SELECT * FROM {reports.view(number(owner), number(account), only)} WHERE date BETWEEN ? AND ?{sql} ORDER BY date DESC, id DESC LIMIT 1000", [start, end, *args]).fetchall()
        return page(request, "transactions.html", rows=rows, m=month, offer=offer, **lists(only),
                    unsorted=0 if only else len(suggest.unsorted(store.c)), f=dict(owner=number(owner), account=number(account), kind=kind, category=category, q=q))

    @app.get("/ask")
    async def ask_page(request: Request, q: str = "", what: str = "", m: str = "", owner: str = "", category: str = "", to: str = "", odd: str = "", note: str = ""):
        c, who = store.c, number(owner)
        m, span, offer = pick_period(m, months_with_data(), "fy" + reports.fy_start(date.today())[:4])
        what, category = what if what in ask.TOPICS else "", category if category in ask.CATEGORIES else ""
        category, to = category if what in ("spent", "biggest") else "", to.strip()[:80] if what in ask.KINDS else ""
        owners = ledger.owners(c)
        name = next((o["name"] for o in owners if o["id"] == who), "")
        found = ask.answer(c, what, *span, who if name else None, category, to) if what and what not in ask.ONLY_PAGE else None
        unsorted = ask.answer(c, what, *span, who if name else None, "Other")["n"] if found and category and category != "Other" else 0
        path = ask.TOPICS[what][3] if what else ""
        words = to.split()  # the Transactions page searches for one run of letters, so only a single word can be passed on
        if what in ("spent", "biggest", "earned") and (category or to or what != "spent") and len(words) < 2:
            more = "/transactions?" + urlencode({"m": m, "owner": who or "", "category": category, "q": to, "kind": "income" if what == "earned" else ""})
        else:
            more = path + "?" + urlencode({"m": m, "owner": who or ""})
        return page(request, "ask.html", f=dict(q=q, what=what, m=m, owner=who, category=category, to=to, odd=odd), a=found, unsorted=unsorted, whose=name, more=more, topics=ask.TOPICS, now=ask.NOW, categories=ask.CATEGORIES,
                    page_name={"/net-worth": "Net worth", "/plan": "Plan", "/tax": "Tax", "/investments": "Investments", "/salaries": "Salaries and TDS"}.get(path, ""), owners=owners, offer=offer, missing=reports.missing(c) if found else [],
                    note="The AI did not answer. Choose a topic below instead. It needs macOS 26 or later with Apple Intelligence turned on." if note else "")

    @app.post("/ask")
    async def ask_question(q: str = Form("")):
        u = ask.understand(store.c, q)
        try:
            return go("/ask", **ask.settle(u, await asyncio.to_thread(suggest.pick, u["asked"], True)))
        except ValueError:
            return go("/ask", q=u["q"], m=u["m"], note="ai")

    @app.get("/suggestions")
    async def suggestions(request: Request, next: str = "", saved: str = ""):
        """Each visit with `next` asks the AI about a few payees; the page then asks for more by itself."""
        run = ideas.get("run")
        if next and run and run["todo"]:
            some, run["todo"] = run["todo"][:suggest.BATCH], run["todo"][suggest.BATCH:]
            try:
                for g, category in zip(some, await asyncio.to_thread(suggest.ask, some)):
                    g["category"] = category
            except ValueError as e:
                run.update(todo=[], note=str(e))
        n = len(suggest.unsorted(store.c)) if store.c else 0
        return page(request, "suggestions.html", run=run, n=n, most=suggest.MOST, choices=suggest.CHOICES, saved=number(saved))

    @app.post("/suggestions")
    async def start_suggestions():
        groups = suggest.unsorted(store.c)[:suggest.MOST]
        todo = suggest.remember(groups, suggest.chosen(store.c))
        ideas["run"] = {"rows": dict(enumerate(groups)), "todo": todo, "of": len(todo), "note": ""}
        return go("/suggestions")

    @app.post("/suggestions/save")
    async def save_suggestions(request: Request):
        form, run = await request.form(), ideas.get("run")
        rows = [int(i) for i in form.getlist("pick") if i.isdecimal()]
        if not run or any(i not in run["rows"] for i in rows):
            raise ValueError("These suggestions are no longer open. Ask for them again.")
        if not rows:
            raise ValueError("Tick at least one payee to save.")
        for i in rows:
            suggest.accept(store.c, run["rows"][i]["ids"], form.get(f"cat_{i}", ""))
        ledger.refresh(store.c)
        store.c.commit()
        return go(f"/suggestions?saved={sum(len(run['rows'].pop(i)['ids']) for i in set(rows))}")

    @app.get("/tx/{tid}")
    async def tx(request: Request, tid: int):
        own(request.state.only, "tx", tid)
        t = store.c.execute("SELECT * FROM every WHERE id=?", (tid,)).fetchone()
        if not t:
            raise ValueError("That transaction no longer exists.")
        other = store.c.execute("SELECT * FROM v WHERE id=?", (t["pair"],)).fetchone() if t["pair"] else None
        if other and request.state.only not in (None, other["owner"]):
            other = None
        said = None if request.state.only else store.c.execute("SELECT * FROM messages WHERE tx_id=? OR id=?", (tid, t["msg_id"])).fetchone()
        markable = not request.state.only and not t["staff"] and t["amount"] < 0 and t["statement_id"] is not None
        given = {r["entity_id"]: r["amount"] for r in store.c.execute("SELECT COALESCE(e.merged_into,e.id) AS entity_id, SUM(s.amount) AS amount FROM shares s JOIN entities e ON e.id=s.entity_id WHERE s.tx_id=? GROUP BY 1", (tid,))}
        month = store.c.execute("SELECT month FROM shares WHERE tx_id=?", (tid,)).fetchone() if t["category"] == "TDS" else None
        return page(request, "tx.html", month=month and month["month"], months=ledger.tds_months(t["date"]), t=t, other=other, said=said, markable=markable, people=ledger.payees(store.c, t["root"]) if markable else [], last=ledger.last_split(store.c, t) if markable else None, given=given, years=ledger.tax_years(t["date"]), payer=next((o["name"] for o in ledger.owners(store.c, True) if o["id"] == t["root"]), ""))

    @app.post("/tx/{tid}/mark")
    async def mark(request: Request, tid: int):
        form = await request.form()
        if whole := number(form.get("whole")):
            t = store.c.execute("SELECT amount FROM v WHERE id=?", (tid,)).fetchone()
            parts = {whole: -t["amount"]} if t else {}
        else:
            parts = {number(k[3:]): paise(v) for k, v in form.items() if k.startswith("to_") and v.strip()}
        ledger.mark(store.c, tid, form.get("what"), parts if form.get("what") in ("salary", "tds") else {}, form.get("month"), form.get("fy"), paise(form["tax"]) if form.get("tax", "").strip() and form.get("what") == "advance" else None)
        return go("/salaries", m=form["back"]) if form.get("back") else go(f"/tx/{tid}")

    @app.post("/tx/{tid}")
    async def edit(tid: int, kind: str = Form(), category: str = Form(), biz_pct: int = Form(0), note: str = Form(""), remember: str = Form("")):
        ledger.edit(store.c, tid, kind, category, biz_pct, note, remember)
        return go(f"/tx/{tid}")

    # ---------- spending, business, charges ----------

    @app.get("/spending")
    async def spending(request: Request, by: str = "day", m: str = "", start: str = "", end: str = "", owner: str = "", account: str = "", part: str = "all"):
        by = by if by in ("day", "week", "month", "year") else "day"
        part = part if part in ("all", "personal", "business") else "all"
        only = request.state.only
        months = months_with_data(only, number(owner), number(account))
        chosen, span, offer = pick_period(m, months, "custom")
        if chosen != "custom":  # empty months before the first or after the last statement would spoil the daily average
            has = within(months, span)
            start, end = (reports.month_range(has[0])[0], reports.month_range(has[-1])[1]) if has else span if chosen != "all" else ("", "")
        first, last = reports.month_range(months[-1])
        if by in ("month", "year"):
            first = reports.month_range(months[-12:][0])[0]
        start, end = (date.fromisoformat(x or y).isoformat() for x, y in ((start, first), (end, last)))
        if end < start:
            raise ValueError("The end date is before the start date.")
        over, cats = reports.spending(store.c, start, end, by, number(owner), number(account), part, only)
        label = {"day": lambda p: day(p)[:-5], "week": lambda p: "Week of " + day(p)[:-5], "month": month_name, "year": str}[by]
        return page(request, "spending.html", over=[(label(p), v) for p, v in over], cats=cats, total=(total := sum(v for _, v in cats)), whole=(total, "all the spending shown here") if total > 0 else None, m="" if chosen == "custom" else chosen, offer=offer, by=by, start=start, end=end, part=part, **lists(only),
                    who=number(owner), acc=number(account), days=(date.fromisoformat(end) - date.fromisoformat(start)).days + 1)

    @app.get("/business")
    async def business(request: Request, m: str = "", said: str = ""):
        c = store.c
        m, span, offer = pick_period(m, months_with_data(), "all")
        waiting = c.execute("SELECT * FROM v WHERE biz_pct>0 AND biz_ok=0 AND msg_id IS NULL AND kind IN('expense','charge','refund') ORDER BY date DESC").fetchall()
        done = c.execute(f"SELECT category, -SUM({reports.BIZ}) AS total, count(*) AS n FROM v WHERE biz_pct>0 AND biz_ok=1 AND msg_id IS NULL AND kind IN('expense','charge','refund') AND date BETWEEN ? AND ? GROUP BY 1 ORDER BY 2 DESC", span).fetchall()
        types = costs.checklist(c, *span)
        listed = {i for e in types or [] for g in e["found"] for i in g["ids"]}
        waiting = [t for t in waiting if t["id"] not in listed]
        return page(request, "business.html", types=types, names=costs.names(c) if types else [], said=said if re.fullmatch(r"\d+ (business|personal)", said) else "", m=m, offer=offer, waiting=waiting, done=done, rules=c.execute("SELECT * FROM rules ORDER BY pattern").fetchall())

    @app.post("/business")
    async def confirm(request: Request):
        form = await request.form()
        ids = [number(i) for i in form.getlist("id")]
        if not ids:
            raise ValueError("Tick at least one transaction.")
        pct = 100 if form.get("do") == "business" else 0
        store.c.executemany("UPDATE tx SET biz_pct=?, biz_ok=1, src='user' WHERE id=? AND statement_id IS NOT NULL", [(pct, i) for i in ids])
        store.c.commit()
        return go("/business")

    @app.get("/business/find")
    async def find_cost(request: Request, type: str = "", q: str = "", m: str = "all"):
        if type not in costs.KEYS:
            raise ValueError("Choose a type of cost on the Business page.")
        m, span, _ = pick_period(m, months_with_data(), "all")
        share = next((e["share"] for e in costs.checklist(store.c, *span) or [] if e["key"] == type), None)
        return page(request, "find.html", type=costs.KEYS[type], q=q, m=m, share=share, rows=costs.find(store.c, q, *span), names=costs.names(store.c))

    @app.post("/business/type")
    async def confirm_type(request: Request):
        form = await request.form()
        ids = [number(i) for x in form.getlist("id") for i in x.split(",")]
        if not ids:
            raise ValueError("Tick at least one payment.")
        share = number(form.get("share")) or 0
        if form.get("do") == "business" and not share:
            raise ValueError("Enter the business share as a number from 1 to 100. For a bill that is half work, enter 50.")
        n = costs.confirm(store.c, ids, form.get("type"), share if form.get("do") == "business" else 0)
        return go("/business", m=form.get("m", "all"), said=f"{n} {'business' if form.get('do') == 'business' else 'personal'}")

    @app.get("/salaries")
    async def salaries(request: Request, m: str = ""):
        m, span, offer = pick_period(m, months_with_data(), "fy" + reports.fy_start(date.today())[:4])
        people, rows = reports.pay(store.c, *span)
        for t in rows:
            t["last"] = ledger.last_split(store.c, t) if (t["ask"] or t["tds"]) and not t["given"] else None
        return page(request, "salaries.html", names={o["id"]: o["name"] for o in ledger.owners(store.c, True)}, tds_by={x: sum(p["months"].get(x, 0) for p in people) for x in sorted({x for p in people for x in p["months"]})}, m=m, offer=offer, people=people, rows=rows, people_for={r: ledger.payees(store.c, r) for r in {t["root"] for t in rows}}, staff=[o for o in ledger.owners(store.c, True) if o["staff"]])

    @app.post("/rules/{rid}/delete")
    async def drop_rule(rid: int):
        store.c.execute("DELETE FROM rules WHERE id=?", (rid,))
        ledger.refresh(store.c)
        store.c.commit()
        return go("/business")

    @app.get("/charges")
    async def charges(request: Request, m: str = "", card: str = ""):
        m, span, offer = pick_period(m, months_with_data(), "fy" + reports.fy_start(date.today())[:4])
        rows, cards = reports.charges(store.c, *span), reports.card_charges(store.c, *span)
        chosen = next((x for x in cards if x["account_id"] == number(card)), None)
        return page(request, "charges.html", rows=rows, cards=cards, card=chosen, card_rows=reports.card_charge_rows(store.c, chosen["account_id"], *span) if chosen else [], total=sum(r["total"] for r in rows), forex=reports.forex(store.c, *span), money_in=[r for r in reports.remittances(store.c) if span[0] <= r["date"] <= span[1]], m=m, offer=offer)

    # ---------- cash ----------

    @app.get("/cash")
    async def cash(request: Request, m: str = ""):
        only = request.state.only
        months, c = months_with_data(only), store.c
        month, span, offer = pick_period(m, months)
        shown = months[-6:] if "-" in month else within(months, span)[-12:]
        sql, args = reports.scope(only=only)
        rows = c.execute(f"SELECT * FROM v WHERE acct_type='cash' AND date BETWEEN ? AND ?{sql} ORDER BY date DESC, id DESC", [*span, *args]).fetchall()
        allowed, blocked = reports.cash_tax(c, *span)
        mine = lambda found: [a for a in found if not only or a["owner"] == only]
        return page(request, "cash.html", month=month, offer=offer, wallets=mine(reports.wallets(c, *span)), atm=mine(reports.atm_table(c, shown)), atm_months=shown, rows=rows,
                    owners=lists(only, False)["owners"], allowed=allowed, blocked={b["id"] for b in blocked}, today=date.today().isoformat(), cash_in=["Opening cash", "Gift", "Business income", "Other income"])

    @app.post("/cash")
    async def add(request: Request):
        form = await request.form()
        img, kind = None, None
        f = form.get("receipt")
        if f and getattr(f, "filename", ""):
            img = await f.read(10 * 1024 * 1024 + 1)
            if len(img) > 10 * 1024 * 1024:
                raise ValueError("The receipt is larger than 10 MB.")
            kind = "image/jpeg" if img[:3] == b"\xff\xd8\xff" else "image/png" if img[:4] == b"\x89PNG" else "application/pdf" if img[:4] == b"%PDF" else "image/heic" if img[4:8] == b"ftyp" else None
            if not kind:
                raise ValueError("A receipt must be a photo or a PDF.")
        ledger.add_cash(store.c, request.state.only or number(form.get("owner")), form.get("date", ""), paise(form.get("amount")), form.get("descr", ""), form.get("direction", "out"), form.get("category", "Other"),
                        form.get("payee", ""), number(form.get("biz_pct")) or 0, bool(form.get("include_tax")), bool(form.get("cash_ok")), form.get("note", ""), img, kind)
        return go("/cash", m=form["date"][:7])

    @app.post("/cash/count")
    async def count(request: Request, owner: int = Form(), date: str = Form(), amount: str = Form()):
        ledger.count_cash(store.c, request.state.only or owner, date, paise(amount))
        return go("/cash", m=date[:7])

    @app.post("/cash/{tid}/delete")
    async def drop_cash(request: Request, tid: int):
        own(request.state.only, "tx", tid)
        ledger.delete_cash(store.c, tid)
        return go("/cash")

    @app.post("/cash/{tid}/move")
    async def move_cash(tid: int, owner: int = Form()):
        ledger.move_cash(store.c, tid, owner)
        return go("/cash")

    @app.post("/accounts/{aid}/limit")
    async def limit(aid: int, limit: str = Form("")):
        store.c.execute("UPDATE accounts SET cash_limit=? WHERE id=?", (paise(limit) if limit.strip() else None, aid))
        store.c.commit()
        return go("/cash")

    @app.get("/receipt/{tid}")
    async def receipt(request: Request, tid: int):
        own(request.state.only, "tx", tid)
        r = store.c.execute("SELECT receipt, receipt_type FROM tx WHERE id=? AND receipt IS NOT NULL", (tid,)).fetchone()
        if not r:
            raise ValueError("There is no receipt for this.")
        return Response(r["receipt"], media_type=r["receipt_type"], headers={"Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; object-src 'self'"})

    # ---------- people, attention, backup ----------

    @app.get("/people")
    async def people(request: Request):
        c = store.c
        everyone, acc = ledger.owners(c, True), reports.accounts(c, True)
        merged = c.execute("SELECT a.id, a.name, b.name AS into_name FROM entities a JOIN entities b ON b.id=a.merged_into").fetchall()
        alike = [(a, b) for i, a in enumerate(everyone) for b in everyone[i + 1:] if (a["kind"], a["staff"]) == (b["kind"], b["staff"]) and ledger.similar(a["name"], b["name"])]
        return page(request, "people.html", owners=everyone, accounts=acc, merged=merged, alike=alike)

    @app.post("/people")
    async def add_person(request: Request):
        ledger.add_entity(store.c, (f := await request.form()).get("name", ""), f.get("kind", ""), number(f.get("parent")), bool(f.get("staff")))
        store.c.commit()
        return go("/salaries" if f.get("back") else "/people")

    @app.post("/people/merge")
    async def merge(a: int = Form(), b: int = Form()):
        ledger.merge(store.c, a, b)
        return go("/people")

    @app.post("/people/{eid}/staff")
    async def staff(eid: int, on: str = Form("")):
        ledger.set_staff(store.c, eid, bool(on))
        return go("/people")

    @app.post("/people/{eid}/unmerge")
    async def unmerge(eid: int):
        ledger.unmerge(store.c, eid)
        return go("/people")

    @app.get("/attention")
    async def attention(request: Request):
        return page(request, "attention.html", items=(items := home.todo(store.c)), n_attention=len(items), missing=reports.missing(store.c))

    @app.post("/attention")
    async def dismiss(key: str = Form(), back: str = Form("")):
        store.c.execute("INSERT OR IGNORE INTO dismissed VALUES(?)", (key,))
        store.c.commit()
        return go("/" if back == "/" else "/attention")

    @app.post("/todo")
    async def answer(key: str = Form(), value: str = Form(""), back: str = Form("")):
        home.answer(store.c, key, value)
        return go("/" if back == "/" else "/attention")

    @app.get("/backup")
    async def backup(request: Request, made: str = ""):
        drives = [str(p) for p in Path.home().glob("Library/CloudStorage/GoogleDrive-*/My Drive")]
        icloud = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs"
        return page(request, "backup.html", folder=store.get("backup_folder", ""), daily=store.get("backup_daily") == "1", last=store.get("backup_last"), error=store.get("backup_error"),
                    made=made, drives=drives + ([str(icloud)] if icloud.is_dir() else []))

    @app.post("/backup")
    async def do_backup(folder: str = Form(), daily: str = Form("")):
        made = store.backup(folder.strip())
        for k, v in (("backup_folder", folder.strip()), ("backup_daily", "1" if daily else "0"), ("backup_last", datetime.now().isoformat(timespec="seconds")), ("backup_error", "")):
            store.set(k, v)
        return go("/backup", made=made.name)

    # ---------- reminders and starting at login ----------

    @app.get("/settings")
    async def settings(request: Request, note: str = ""):
        notes = {"saved": "Saved.", "restarted": "Fourwalls has restarted.", "passphrase": "Passphrase changed. Make a new backup now, because older ones still open only with the old passphrase.", "mac": "Test notification sent. If nothing appeared, allow notifications for Script Editor in System Settings.", "email": "Test email sent. Check your inbox."}
        return page(request, "settings.html", least=MIN_PASSPHRASE, note=notes.get(note), mail=mail_settings(), has_password=bool(keys.get("email password")), error=store.get("email_error"),
                    by_mac=store.get("remind_mac", "1") == "1", tax=store.get("remind_tax", "1") == "1", login=desktop.at_login(), waiting=len(pending), remembered=bool(keys.get("passphrase")))

    @app.post("/settings/reminders")
    async def save_reminders(remind_mac: str = Form(""), remind_tax: str = Form("")):
        store.set("remind_mac", "1" if remind_mac else "0")
        store.set("remind_tax", "1" if remind_tax else "0")
        return go("/settings", note="saved")

    @app.post("/settings/test-notification")
    async def test_notification():
        if not await asyncio.to_thread(remind.notify, "Reminders from Fourwalls will look like this."):
            raise ValueError("macOS did not accept the notification.")
        return go("/settings", note="mac")

    @app.post("/settings/email")
    async def save_email(host: str = Form(""), port: int = Form(587), user: str = Form(""), to: str = Form(""), password: str = Form(""), on: str = Form(""), amounts: str = Form(""), test: str = Form("")):
        cfg = {"host": host.strip(), "port": port, "user": user.strip(), "to": to.strip(), "on": bool(on), "amounts": bool(amounts)}
        if (on or test) and not (re.fullmatch(r"[\w.-]+", cfg["host"]) and all(re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", cfg[k]) for k in ("user", "to"))):
            raise ValueError("Enter the mail server and two complete email addresses.")
        store.set("email", json.dumps(cfg))
        store.set("email_error", "")
        if password:
            keys.set("email password", password)
        if test:
            await asyncio.to_thread(remind.email, cfg, password or keys.get("email password") or "", ["This is a test from Fourwalls."])
        return go("/settings", note="email" if test else "saved")

    @app.post("/settings/passphrase")
    async def change_passphrase(old: str = Form(), new: str = Form(), again: str = Form()):
        if new != again:
            raise ValueError("The two new passphrases are different. Nothing was changed.")
        try:
            store.change_passphrase(old, new)
        except WrongPassphrase:
            await asyncio.sleep(1)
            raise ValueError("The current passphrase is not right. Nothing was changed.")
        if keys.get("passphrase"):
            keys.set("passphrase", new)
        return go("/settings", note="passphrase")

    @app.post("/settings/login")
    async def login(on: str = Form("")):
        desktop.set_login(bool(on), folder, port)
        return go("/settings", note="saved")

    @app.post("/settings/restart")
    async def restart(request: Request):
        if not (again := getattr(app.state, "restart", None)):
            raise ValueError("Fourwalls cannot restart itself here. Close it and open it again.")
        asyncio.get_running_loop().call_later(0.5, again)  # after this page has been sent
        return page(request, "restart.html")

    @app.post("/settings/close")
    async def close(request: Request):
        if not (stop := getattr(app.state, "stop", None)):
            raise ValueError("Fourwalls cannot close itself here. Stop it where you started it.")
        asyncio.get_running_loop().call_later(0.5, stop)  # after this page has been sent
        return page(request, "closed.html")

    @app.get("/settings/reset")
    async def reset(request: Request):
        n = {t: store.c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("statements", "tx")}
        return page(request, "reset.html", n=n, copies=len(store.copies()), last=store.get("backup_last"), folder=store.get("backup_folder"))

    @app.post("/settings/reset")
    async def do_reset(word: str = Form(""), passphrase: str = Form("")):
        if word.strip() != "DELETE":
            raise ValueError("Type DELETE in capital letters to confirm. Nothing was deleted.")
        try:
            store.reset(passphrase)
        except WrongPassphrase:
            await asyncio.sleep(1)
            raise ValueError("The passphrase is not right. Nothing was deleted.")
        pending.clear()
        lately.clear()
        ideas.clear()
        pairing.now = None
        keys.forget()
        await sync_lan()
        return go("/setup")

    # ---------- investments and net worth ----------

    def current_holdings():
        price = store.get("gold_price")
        return invest.holdings(store.c, int(price) if price else None, store.get("gold_on"))

    def mine(rows, who):
        return [r for r in rows if not who or who in (r["owner"], r["root"])]

    @app.get("/investments")
    async def investments(request: Request, owner: str = "", fy: str = "", kind: str = ""):
        c, who, kind = store.c, number(owner), kind if kind in invest.GROUPS else ""
        assets, category = invest.GROUPS[kind][1:] if kind else (tuple(invest.ASSETS), "")
        held, (sales, _) = mine(current_holdings(), who), invest.gains(c)
        sales = mine(sales, who)
        groups = invest.overview(held, sales)
        held, sales = [p for p in held if p["asset"] in assets], [s for s in sales if s["asset"] in assets]
        years = sorted({reports.fy_start(date.fromisoformat(s["date"]))[:4] for s in sales} | {reports.fy_start(date.today())[:4]}, reverse=True)
        year = fy if fy in years else years[0]
        start, end = f"{year}-04-01", f"{int(year) + 1}-03-31"
        shown = [s for s in sales if start <= s["date"] <= end]
        sql, args = reports.scope(who)
        known = [p for p in held if p["gain"] is not None]
        plans = [s for s in mine(invest.sips(c), who) if not kind or category == ("Gold" if s["fund"] == "Digital gold" else s["category"])]
        value = sum(p["value"] or 0 for p in held)
        return page(request, "investments.html", whole=(value, "everything held now") if value > 0 else None, held=held, sales=shown, years=years, year=year, who=who, owners=ledger.owners(c), ASSETS=invest.ASSETS, TERMS=invest.TERMS,
                    by_term=[(k, sum(s["gain"] for s in shown if s["term"] == k)) for k in ("long", "short", "day") if any(s["term"] == k for s in shown)],
                    kind=kind, GROUPS=invest.GROUPS, groups=[g for g in groups if kind in ("", g["key"])], value=value,
                    cost=sum(p["cost"] for p in known), gain=sum(p["gain"] for p in known), partial=len(known) < len(held), sips=plans, monthly=sum(s["amount"] for s in plans if s["state"] not in ("ended", "missed")),
                    gold=[t for t in invest.gold_waiting(c) if not who or who in (t["owner"], t["root"])], gold_price=store.get("gold_price"), gold_from=store.get("gold_from"), gold_on=store.get("gold_on"), today=date.today().isoformat(),
                    put_in=c.execute(f"SELECT category, -SUM(amount) FROM v WHERE kind='investment' AND date BETWEEN ? AND ? AND ? IN('',category){sql} GROUP BY 1 ORDER BY 2 DESC", (start, end, category, *args)).fetchall(),
                    files=c.execute("SELECT f.*, o.name AS owner_name FROM invest_files f JOIN entities e ON e.id=f.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) WHERE f.kind<>'gold' ORDER BY f.id DESC").fetchall(),
                    grams=[t for t in reversed(invest._trades(c)) if t["kind"] == "gold" and (not who or who in (t["owner"], t["root"]))])

    @app.post("/investments/gold")
    async def add_gold(owner: int = Form(), day: str = Form(), grams: str = Form(), amount: str = Form(), sell: str = Form("")):
        invest.add_gold(store.c, owner, date.fromisoformat(day).isoformat(), grams, paise(amount), bool(sell))
        return go("/investments")

    @app.post("/investments/gold/{tid}/delete")
    async def drop_gold(tid: int):
        store.c.execute("DELETE FROM trades WHERE id=? AND file_id IN (SELECT id FROM invest_files WHERE kind='gold')", (tid,))
        store.c.commit()
        return go("/investments")

    @app.post("/investments/gold-price")
    async def gold_price(price: str = Form()):
        p = paise(price)
        if p <= 0:
            raise ValueError("Enter the price of one gram.")
        return use_gold_price(p, "")

    def use_gold_price(p, source):
        store.set("gold_price", str(p))
        store.set("gold_on", date.today().isoformat())
        store.set("gold_from", source)
        return go("/investments")

    @app.post("/investments/gold-rate")
    async def gold_rate():
        answer = await asyncio.to_thread(goldrate.fetch)  # before the database is used
        return use_gold_price(goldrate.read(answer), "Tickertape")

    @app.post("/investments/files/{fid}/undo")
    async def drop_investments(fid: int):
        invest.drop(store.c, fid)
        return go("/investments")

    @app.get("/net-worth")
    async def net_worth(request: Request):
        rows, unknown = invest.net_worth(store.c, current_holdings())
        total = sum(r["total"] for r in rows)
        return page(request, "networth.html", whole=(total, "the net worth of the family") if total > 0 else None, rows=rows, unknown=unknown, banks=reports.bank_balances(store.c), total=total, owners=ledger.owners(store.c), others=invest.others(store.c), today=date.today().isoformat(),
                    parts=[(k, l, sum(r[k] for r in rows)) for k, l in (("bank", "Bank balances"), ("cash", "Cash"), ("invested", "Investments"), ("other", "Other assets"), ("cards", "Card bills owed"), ("loans", "Loans"))])

    @app.post("/net-worth")
    async def add_other(owner: int = Form(), name: str = Form(), kind: str = Form(), amount: str = Form(), as_of: str = Form()):
        value = paise(amount)
        if not name.strip() or value <= 0 or kind not in ("asset", "loan"):
            raise ValueError("Enter a name and an amount above zero.")
        store.c.execute("INSERT INTO others(entity_id,name,amount,as_of) VALUES(?,?,?,?)", (owner, name.strip()[:80], -value if kind == "loan" else value, date.fromisoformat(as_of).isoformat()))
        store.c.commit()
        return go("/net-worth")

    @app.post("/accounts/{aid}/balance")
    async def set_balance(aid: int, balance: str = Form(), balance_at: str = Form()):
        ledger.set_balance(store.c, aid, paise(balance), balance_at)
        return go("/net-worth")

    @app.post("/net-worth/{oid}")
    async def change_other(oid: int, do: str = Form(), amount: str = Form("")):
        if do == "delete":
            store.c.execute("DELETE FROM others WHERE id=?", (oid,))
        else:
            value = paise(amount)
            if value < 0:
                raise ValueError("Enter an amount of zero or more.")
            store.c.execute("UPDATE others SET amount=CASE WHEN amount<0 THEN -? ELSE ? END, as_of=? WHERE id=?", (value, value, date.today().isoformat(), oid))
        store.c.commit()
        return go("/net-worth")

    # ---------- loans ----------

    @app.get("/loans")
    async def loans_page(request: Request):
        return page(request, "loans.html", USES=loans.USES, **loans.view(store.c))

    @app.post("/loans")
    async def add_loan(name: str = Form(), words: str = Form(), use: str = Form("")):
        loans.add(store.c, name, words, use)
        return go("/loans")

    @app.post("/loans/{lid}/year")
    async def loan_year(lid: int, fy: str = Form(), interest: str = Form(), principal: str = Form()):
        loans.set_year(store.c, lid, fy, paise(interest), paise(principal))
        return go("/loans")

    @app.post("/loans/{lid}/delete")
    async def delete_loan(lid: int):
        loans.delete(store.c, lid)
        return go("/loans")

    # ---------- tax ----------

    def tax_year(who, fy):
        """Stops a form from saving anything for a taxpayer or year that does not exist."""
        if fy not in tax.RULES or who not in {o["id"] for o in tax.taxpayers(store.c)}:
            raise ValueError("Fourwalls has no tax rules for that choice.")
        return f"/tax?who={who}&fy={fy}"

    @app.get("/tax")
    async def tax_page(request: Request, who: str = "", fy: str = ""):
        c, everyone, now = store.c, tax.taxpayers(store.c), reports.fy_start(date.today())[:4]
        fy = fy if fy in tax.RULES else now if now in tax.RULES else max(tax.RULES)
        who = number(who) if number(who) in {o["id"] for o in everyone} else next((o["id"] for o in everyone), None)
        # No percentages: tax as a share of income gives the income away, because the rates are public
        return page(request, "tax.html", whole=(0, ""), everyone=everyone, who=who, fy=fy, years=sorted(tax.RULES, reverse=True), f=(f := tax.view(c, who, fy) if who else None), free=tax.tax_free_left(c, f) if f and now == fy else None, ITEMS=tax.ITEMS, TERMS=invest.TERMS,
                    current=now == fy, start=f"{fy}-04-01", end=f"{int(fy) + 1}-03-31", today=min(date.today().isoformat(), f"{int(fy) + 1}-03-31"))

    @app.get("/tax/export")
    async def tax_export(who: int, fy: str):
        tax_year(who, fy)
        name = re.sub(r"[^A-Za-z0-9]+", "-", next(o["name"] for o in tax.taxpayers(store.c) if o["id"] == who)).strip("-") or "taxpayer"
        return Response(export.workbook(store.c, who, fy), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="Fourwalls-{name}-{fy}-{int(fy[2:]) + 1}.xlsx"'})

    # ---------- plan ----------

    @app.get("/plan")
    async def planning(request: Request, m: str = ""):
        c, this = store.c, date.today().isoformat()[:7]
        months = sorted({*months_with_data(), this})
        month = m if m in months else months_with_data()[-1]
        regular, goals = plan.recurring(c), plan.goals(c)
        return page(request, "plan.html", month=month, months=months, budgets=plan.budgets(c, month), goals=goals, regular=regular, total=sum(r["monthly"] for r in regular if not r["stopped"]), usual=plan.usual_left(c),
                    need=sum(g["monthly"] for g in goals if not g["late"]), owners=ledger.owners(c), categories=[plan.ALL, *BUDGET], today=date.today().isoformat())

    @app.post("/plan/budgets")
    async def save_budget(owner: int = Form(0), category: str = Form(), amount: str = Form()):
        value = paise(amount)
        if value <= 0 or category not in (plan.ALL, *BUDGET) or owner and owner not in {o["id"] for o in ledger.owners(store.c)}:
            raise ValueError("Choose from the lists, and enter an amount above zero.")
        store.c.execute("INSERT INTO budgets(entity_id,category,amount) VALUES(?,?,?) ON CONFLICT(entity_id,category) DO UPDATE SET amount=excluded.amount", (owner, category, value))
        store.c.commit()
        return go("/plan")

    @app.post("/plan/budgets/{bid}/delete")
    async def drop_budget(bid: int):
        store.c.execute("DELETE FROM budgets WHERE id=?", (bid,))
        store.c.commit()
        return go("/plan")

    @app.post("/plan/goals")
    async def add_goal(name: str = Form(), target: str = Form(), saved: str = Form("0"), by_date: str = Form()):
        want, have, by = paise(target), paise(saved), date.fromisoformat(by_date)
        if not name.strip() or want <= 0 or have < 0 or by < date.today():
            raise ValueError("Enter a name, a target above zero, and a date that has not passed.")
        store.c.execute("INSERT INTO goals(name,target,saved,by_date) VALUES(?,?,?,?)", (name.strip()[:80], want, have, by.isoformat()))
        store.c.commit()
        return go("/plan")

    @app.post("/plan/goals/{gid}")
    async def change_goal(gid: int, do: str = Form(), saved: str = Form("")):
        if do == "delete":
            store.c.execute("DELETE FROM goals WHERE id=?", (gid,))
        else:
            value = paise(saved)
            if value < 0:
                raise ValueError("Enter an amount of zero or more.")
            store.c.execute("UPDATE goals SET saved=? WHERE id=?", (value, gid))
        store.c.commit()
        return go("/plan")

    @app.post("/tax/details")
    async def tax_details(who: int = Form(), fy: str = Form(), regime: str = Form("new"), method: str = Form("actual"), profession: str = Form(""), age: str = Form(""), compare_old: str = Form(""),
                          gross: str = Form(""), tds: str = Form(""), more_receipts: str = Form(""), more_costs: str = Form(""), pay_to: str = Form("")):
        to = tax_year(who, fy)
        amount = lambda text: paise(text) if text.strip() else None
        v = {"gross": amount(gross), "tds": amount(tds) or 0, "more_receipts": amount(more_receipts), "more_costs": amount(more_costs)}
        people = {str(o["id"]) for o in tax.taxpayers(store.c) if o["kind"] == "person"}
        if any(x is not None and x < 0 for x in v.values()) or regime not in ("new", "old") or method not in ("actual", "presumptive") or age not in ("", "60", "80") or pay_to not in {"", *people}:
            raise ValueError("Choose from the lists, and enter amounts of zero or more.")
        if method == "presumptive" and not profession:
            raise ValueError("The 50% method is only for the professions named in the law. Tick the box to confirm yours is one of them.")
        tax.save_profile(store.c, who, fy, {**v, "regime": regime, "method": method, "profession": bool(profession), "age": age, "compare_old": bool(compare_old), "pay_to": pay_to})
        return go(to)

    @app.post("/tax/items")
    async def add_tax_item(who: int = Form(), fy: str = Form(), kind: str = Form(), name: str = Form(""), on: str = Form(), amount: str = Form()):
        to, value, day = tax_year(who, fy), paise(amount), date.fromisoformat(on).isoformat()
        if kind not in tax.ITEMS or not value or value < 0 and kind not in tax.GAINS:
            raise ValueError("Choose what it is and enter an amount above zero. Only a gain can be below zero, for a loss.")
        if not f"{fy}-04-01" <= day <= f"{int(fy) + 1}-03-31":
            raise ValueError("The date must be inside the tax year, 1 April to 31 March.")
        store.c.execute("INSERT INTO tax_items(entity_id,fy,kind,name,date,amount) VALUES(?,?,?,?,?,?)", (who, fy, kind, name.strip()[:80], day, value))
        store.c.commit()
        return go(to)

    @app.post("/tax/items/{iid}/delete")
    async def drop_tax_item(iid: int, who: int = Form(), fy: str = Form()):
        store.c.execute("DELETE FROM tax_items WHERE id=?", (iid,))
        store.c.commit()
        return go(tax_year(who, fy))

    @app.post("/tax/paid/{tid}")
    async def tax_paid(tid: int, who: int = Form(), fy: str = Form(), do: str = Form()):
        store.c.execute("UPDATE tx SET include_tax=?, tax_fy=? WHERE id=? AND category='Income tax'", (1 if do == "yes" else 2, fy if do == "yes" else "", tid))
        store.c.commit()
        return go(tax_year(who, fy))

    # ---------- bank messages ----------

    @app.get("/messages")
    async def bank_messages(request: Request):
        c = store.c
        rows = c.execute("SELECT m.*, t.amount AS real, t.date AS real_date, t.descr AS real_descr FROM messages m LEFT JOIN tx t ON t.id=m.tx_id ORDER BY m.at DESC").fetchall()
        mine = {r["code"]: r for r in c.execute("SELECT * FROM senders")}
        have = {a["bank"].upper() for a in reports.accounts(c)}
        names = [{"code": k, "bank": b, "on": k in mine if mine else b.upper() in have, "skip": mine[k]["skip"] if k in mine else 0}
                 for k, b in {**messages.KNOWN, **{k: r["bank"] for k, r in mine.items()}}.items()]
        decide = [m for m in rows if not m["dismissed"] and (m["type"] in ("scam", "unknown") or m["state"] in ("differs", "missing", "ask", "no account"))]
        return page(request, "messages.html", ready=messages.reader_ready(), on=store.get("msg_on") == "1", last=store.get("msg_last"), error=store.get("msg_error"), reader=messages.APP.name,
                    since=store.get("msg_from") or reports.fy_start(date.today()), names=names, banks=sorted({a["bank"] for a in reports.accounts(c) if a["type"] not in ("cash", "deel")}),
                    decide=[(m, messages.choices(c, m) if m["type"] == "tx" else []) for m in decide], pending=[m for m in rows if m["state"] == "pending" and not m["dismissed"]],
                    settled=[m for m in rows if m["state"] == "confirmed" or m["dismissed"] or m["linked"]][:50], agree=sum(m["state"] == "confirmed" for m in rows), silent=messages.unmentioned(c)[:30])

    @app.post("/messages/build")
    async def build_reader():
        await asyncio.to_thread(messages.build_reader)
        return go("/messages")

    @app.post("/messages/show")
    async def show_reader(what: str = Form()):
        await asyncio.to_thread(messages.show, what)
        return go("/messages")

    @app.post("/messages/on")
    async def messages_on(request: Request, since: str = Form()):
        f = await request.form()
        banks = {**messages.KNOWN, **{r["code"]: r["bank"] for r in store.c.execute("SELECT * FROM senders")}}
        chosen = {k: banks[k] for k in f.getlist("code") if k in banks}
        if extra := f.get("new_code", "").strip():
            if not (k := messages.code(extra)) or not f.get("new_bank", "").strip():
                raise ValueError("Enter a sender name such as VM-HDFCBK-S, not a phone number, and choose its bank.")
            chosen[k] = f["new_bank"].strip()
        if not chosen:
            raise ValueError("Choose at least one bank sender.")
        if not messages.reader_ready():
            raise ValueError("Build the message reader first.")
        start = date.fromisoformat(since).isoformat()
        messages.forget(store.c, chosen)
        store.c.execute("DELETE FROM senders")
        store.c.executemany("INSERT INTO senders VALUES(?,?,?)", [(k, b, paise(s) if (s := f.get("skip_" + k, "").strip()) else 0) for k, b in chosen.items()])
        ledger.refresh(store.c)
        store.c.commit()
        for k, v in (("msg_from", start), ("msg_last", ""), ("msg_on", "1")):
            store.set(k, v)
        await read_messages()
        return go("/messages")

    @app.post("/messages/fetch")
    async def fetch_messages():
        await read_messages()
        return go("/messages")

    @app.post("/messages/off")
    async def messages_off():
        store.set("msg_on", "0")
        store.set("msg_error", "")
        return go("/messages")

    @app.post("/messages/forget")
    async def forget_messages():
        store.set("msg_on", "0")
        messages.forget(store.c)
        ledger.refresh(store.c)
        store.c.commit()
        store.set("msg_last", "")
        return go("/messages")

    @app.post("/messages/{mid}")
    async def decide_message(mid: int, do: str = Form(), tx: int = Form(0), note: str = Form("")):
        messages.decide(store.c, mid, do, tx, note)
        ledger.refresh(store.c)
        store.c.commit()
        return go("/messages")

    # ---------- other devices ----------

    @app.get("/devices")
    async def devices(request: Request):
        c, now = store.c, net.current()
        known = c.execute("SELECT * FROM networks ORDER BY name").fetchall()
        return page(request, "devices.html", on=store.get("lan_on") == "1", now=now, networks=known, approved=now and now["id"] in {n["id"] for n in known}, live=bool(lan.at), error=lan.error,
                    address=f"https://{net.hostname()}:{lan_port}", by_ip=now and f"https://{now['ip']}:{lan_port}", mark=net.fingerprint(net.certificate(store)[0]) if lan.at else "", code=pairing.active(),
                    people=[o for o in ledger.owners(c) if o["kind"] == "person"],
                    paired=c.execute("SELECT d.*, e.name AS person FROM devices d LEFT JOIN entities e ON e.id=d.entity_id ORDER BY d.id").fetchall())

    @app.get("/devices/qr.png")
    async def qr():
        return Response(net.qr_png(f"https://{net.hostname()}:{lan_port}"), media_type="image/png")

    @app.post("/devices/access")
    async def access(on: str = Form("")):
        store.set("lan_on", "1" if on else "0")
        await sync_lan()
        return go("/devices")

    @app.post("/devices/network")
    async def network(name: str = Form("")):
        now = net.current()
        if not now:
            raise ValueError("This Mac is not on a home network Fourwalls can recognise. If a VPN is on, turn it off and try again.")
        store.c.execute("INSERT OR REPLACE INTO networks VALUES(?,?)", (now["id"], name.strip()[:40] or "Home"))
        store.set("lan_on", "1")
        await sync_lan()
        return go("/devices")

    @app.post("/devices/network/forget")
    async def forget(id: str = Form()):
        store.c.execute("DELETE FROM networks WHERE id=?", (id,))
        store.c.commit()
        await sync_lan()
        return go("/devices")

    @app.post("/devices/code")
    async def new_code(name: str = Form(), who: str = Form()):
        if not name.strip():
            raise ValueError("Give the device a name.")
        person = number(who)
        if who != "admin" and not store.c.execute("SELECT 1 FROM entities WHERE id=? AND kind='person' AND merged_into IS NULL", (person,)).fetchone():
            raise ValueError("Choose who will use the device.")
        pairing.start(name.strip()[:40], person)
        return go("/devices")

    @app.post("/devices/{did}/remove")
    async def remove(did: int):
        store.c.execute("DELETE FROM devices WHERE id=?", (did,))
        store.c.commit()
        return go("/devices")

    @app.get("/pair")
    async def pair(request: Request):
        return page(request, "pair.html") if request.state.lan else go("/devices")

    @app.post("/pair")
    async def do_pair(request: Request, code: str = Form("")):
        if not request.state.lan:
            return go("/devices")
        if not (p := pairing.use(code)):
            return page(request, "pair.html", status=400, wrong=True)
        secret = secrets.token_urlsafe(32)
        store.c.execute("INSERT INTO devices(name,entity_id,token,added) VALUES(?,?,?,?)", (p["name"], p["entity"], net.digest(secret), date.today().isoformat()))
        store.c.commit()
        r = go("/")
        r.set_cookie("fourwalls_device", secret, max_age=400 * 86400, httponly=True, secure=True, samesite="strict")
        return r

    return app
