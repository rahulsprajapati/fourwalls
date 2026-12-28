"""Bank messages: fetching them through the separate reader, understanding them, and matching them to statements.
The statement always wins."""
import hashlib
import json
import os
import plistlib
import re
import select
import subprocess
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from .parse import CURRENCIES, parse_date, rupees, to_paise

ROOT, SOURCE = Path(__file__).parent.parent, Path(__file__).parent / "reader/main.swift"
APP = ROOT / "Fourwalls Messages.app"
# Sender names used by these banks. The user confirms them, and can add others.
KNOWN = {"HDFCBK": "HDFC", "KOTAKB": "Kotak", "SBIINB": "SBI", "SBIUPI": "SBI", "SBIPSG": "SBI", "CBSSBI": "SBI", "ATMSBI": "SBI", "SBICRD": "SBI",
         "ICICIB": "ICICI", "ICICIT": "ICICI", "ONECRD": "OneCard", "SCAPIA": "Scapia"}
OTP = re.compile(r"\bOTP\b|one[ -]?time[ -]?(pass|pin|code)|verification code|passcode|\bCVV\b", re.I)


# ---------- the reader ----------

def _stamp():
    return hashlib.sha256(SOURCE.read_bytes()).hexdigest()


def reader_ready():
    s = APP / "Contents/Resources/source"
    return s.exists() and s.read_text() == _stamp()


def build_reader(app=None, *flags):
    """Compiles and signs the reader. macOS ties the user's permission to this exact build, so it is made only once per version."""
    app = Path(app or APP)
    exe = app / "Contents/MacOS/FourwallsMessages"
    for d in (exe.parent, app / "Contents/Resources"):
        d.mkdir(parents=True, exist_ok=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleName": "Fourwalls Messages", "CFBundleIdentifier": "app.fourwalls.messages", "CFBundleExecutable": exe.name,
                                                             "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0", "LSUIElement": True}))
    # The hardened runtime stops other programs from loading code into the reader to borrow its access
    for cmd in (["swiftc", "-O", *flags, "-o", str(exe), str(SOURCE)], ["codesign", "--force", "--options", "runtime", "--sign", "-", str(app)]):
        if cmd[0] == "codesign":
            (app / "Contents/Resources/source").write_text(_stamp())
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except FileNotFoundError as e:
            raise ValueError("Apple's Command Line Tools are needed to build the reader. Install them with: xcode-select --install") from e
        if r.returncode:
            raise ValueError("The reader could not be built. " + r.stderr.strip()[-300:])
    return app


def show(what):
    """Opens the right System Settings page, or shows the reader in Finder so it can be dragged there."""
    target = {"settings": ["x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"], "reader": ["-R", str(APP)]}.get(what)
    if not target or subprocess.run(["open", *target], capture_output=True, timeout=20).returncode:
        raise ValueError("That could not be opened.")


def fetch(since, codes, app=None, env=()):
    """[{guid, sender, at, text}] from the reader. Nothing passes through a file."""
    with tempfile.TemporaryDirectory() as d:
        pipe = os.path.join(d, "p")
        os.mkfifo(pipe, 0o600)
        fd = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
        try:
            # Started through macOS and not as a child process, so its permission is its own and Fourwalls gains nothing
            r = subprocess.run(["open", "-n", "-g", *[x for e in env for x in ("--env", e)], "-a", str(app or APP), "--args", pipe, str(int(since)), ",".join(codes)], capture_output=True, timeout=30)
            if r.returncode:
                raise ValueError("The message reader could not be started. Build it again.")
            data, stop = b"", time.monotonic() + 60
            while time.monotonic() < stop:
                if select.select([fd], [], [], 0.2)[0]:
                    try:
                        got = os.read(fd, 1 << 16)
                    except BlockingIOError:
                        continue
                    if not got:  # nobody has opened the other end yet, or it has closed
                        if data:
                            break
                        time.sleep(0.05)
                    data += got
        finally:
            os.close(fd)
    rows = [json.loads(x) for x in data.splitlines() if x.endswith(b"}")]
    problem = next((r["error"] for r in rows if "error" in r), None if rows and "done" in rows[-1] else "stopped")
    if problem:
        raise ValueError({"permission": "macOS has not allowed the reader yet. Turn on Fourwalls Messages under Full Disk Access.",
                          "missing": "There are no messages on this Mac. Turn on text message forwarding on the iPhone first."}.get(problem, "The messages could not be read. Try again."))
    return rows[:-1]


# ---------- understanding a message ----------

def code(sender):
    m = re.fullmatch(r"(?:[A-Z]{2}-)?([A-Z0-9]{3,11})(?:-[A-Z])?", sender.upper())
    return m[1] if m and re.search("[A-Z]", m[1]) else None


_DATE = r"\d{1,2}[-/ .](?:\d{1,2}|[A-Za-z]{3,9})[-/ .,]+\d{2,4}|\d{4}-\d\d-\d\d|\d{1,2}[A-Za-z]{3}\d{2,4}"
_AMOUNT = r"(?:\bRs\.?|\bINR|₹)\s*([\d,]+(?:\.\d{1,2})?)"
_OUT = r"\b(?:sent|debited|spent|paid|withdrawn|withdrawal|purchase|used|charged|deducted|txn of|transaction of)\b"
_IN = r"\b(?:credited|received|deposited|refund(?:ed)?|reversed)\b"


def _paise(text):
    return to_paise(text.rstrip("."))[0]


def _date(text):
    m = re.search(_DATE, text)
    return parse_date(re.sub(r"(\d)([A-Za-z]{3})(\d)", r"\1-\2-\3", m[0]))[0] if m else None


def understand(body, at):
    """What the message says. type is tx, bill, none (nothing happened) or unknown (the user should look)."""
    out = {"type": "unknown", "card": 0, "last4": "", "date": at[:10], "amount": None, "cur": None, "fx": None, "ref": "", "merchant": "", "due_date": None, "total_due": None, "min_due": None}
    text = " ".join(body.split())
    acct = re.search(r"\b(?:A/?c|Acct|Account)\b\.?(?: ?no\.?| ending(?: with| in)?)?[ :.]*[Xx*]*[ -]?(\d{2,6})\b", text, re.I)
    card = re.search(r"\bcard\b(?: ?no\.?| ending(?: with| in)?)?[ :.]*[Xx*]*[ -]?(\d{2,6})\b", text, re.I)
    if acct or card:
        out.update(last4=(acct or card)[1][-4:], card=int(not acct))
    total = re.search(r"\btotal (?:amount |amt\.? )?due\b\D{0,12}?([\d,]+(?:\.\d+)?)", text, re.I)
    due = re.search(rf"\bdue (?:date|on|by)\b\W*({_DATE})", text, re.I)
    if total and due:
        low = re.search(r"\bmin(?:imum)?\.? (?:amount |amt\.? )?due\b\D{0,12}?([\d,]+(?:\.\d+)?)", text, re.I)
        out.update(type="bill", card=1, last4=(card or acct)[1][-4:] if card or acct else "", total_due=_paise(total[1]), due_date=_date(due[1]).isoformat() if _date(due[1]) else None,
                   min_due=_paise(low[1]) if low else None)
        return out if out["due_date"] else {**out, "type": "unknown"}
    if re.search(r"\bwill be (?:auto[- ]?)?(?:debited|deducted|credited|charged|paid)|\bis due\b|\bscheduled (?:for|on)\b|\brequested money\b|\bhas requested\b"
                 r"|mandate (?:is |has been |was )?(?:successfully )?(?:created|registered|set up|approved|revoked|cancelled)", text, re.I) or (
            re.search(r"\b(?:declined|failed|unsuccessful|not processed)\b", text, re.I) and not re.search(_IN, text, re.I)):
        return {**out, "type": "none"}
    way = re.search(f"({_OUT})|({_IN})", text, re.I)
    money = next((m for m in re.finditer(_AMOUNT, text, re.I) if not re.search(r"(bal(?:ance)?|limit|lmt)\W*(?:is|:)?\W*$", text[:m.start()], re.I)), None)
    other = re.search(rf"\b({'|'.join(sorted(c for c in CURRENCIES if c != 'INR'))})\s*([\d,]+(?:\.\d+)?)", text)
    if not (money or other) or not (way or out["last4"]):
        return {**out, "type": "none"}  # offers, balances and other notices
    if not way or not out["last4"]:
        return out
    sign = -1 if way[1] else 1
    if other and (not money or other.start() < money.start()):
        out.update(cur=other[1], fx=_paise(other[2]))
        # Only an amount given for this purchase counts, never a balance or a limit
        money = None
    out["amount"] = sign * _paise(money[1]) if money else None
    if (out["amount"] or out["fx"] or 0) == 0:
        return out
    out["type"] = "tx"
    if not out["amount"]:
        out["fx"] *= 1 if sign < 0 else -1
    on = _date(text)
    if on and abs((on - date.fromisoformat(at[:10])).days) <= 10:
        out["date"] = on.isoformat()
    ref = re.search(r"\b(?:Ref(?:erence)?|UTR|RRN|UPI|IMPS|NEFT|Txn)\b(?: ?(?:no|id|number)\b)?\W*((?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{5,})", text, re.I)
    out["ref"] = ref[1] if ref else ""
    end = rf"(?= on\b| ref\b| upi\b| via\b| dated\b| avl\b| not you\b| using\b|[.;,(]|\s+{_DATE}|$)"
    who = (re.search(r"; *([^;.]{3,40}?) credited\b", text, re.I) or
           re.search(rf"\b(?:to|at|towards)\s+(?!your\b|a/?c\b|hdfc bank\b)([A-Za-z0-9][^;,(]{{2,40}}?){end}", text, re.I) if sign < 0 else
           re.search(rf"\b(?:from|by|neft|imps)\s+(?!a/?c\b|your\b)([A-Za-z][^;,(]{{2,40}}?){end}", text, re.I))
    out["merchant"] = who[1].strip() if who else ""
    return out


def add(c, rows):
    """Stores new messages. Only approved senders, and never a one-time password, whatever the reader sent."""
    banks = {r["code"]: r["bank"] for r in c.execute("SELECT * FROM senders")}
    new = 0
    for r in rows:
        at = datetime.fromtimestamp(r["at"]).isoformat(timespec="seconds")
        known = code(r["sender"])
        if r.get("scam"):
            got, body, bank = {"type": "scam"}, "", ""
        elif known in banks and not OTP.search(r["text"]):
            got, body, bank = understand(r["text"], at), r["text"], banks[known]
            if got["type"] == "none":
                continue
        else:
            continue
        got = {"date": at[:10], **got}
        new += c.execute(f"INSERT OR IGNORE INTO messages(guid,sender,at,body,bank,{','.join(got)}) VALUES(?,?,?,?,?{',?' * len(got)})",
                         (r["guid"], r["sender"], at, body, bank, *got.values())).rowcount
    return new


# ---------- matching ----------

def numbers(text):
    return {n for n in re.findall(r"\d{8,}", text) if n.strip("0")}


_DULL = set("BANK CARD HDFC KOTAK ICICI NEFT IMPS FROM SENT CREDIT CREDITED DEBIT DEBITED PAYMENT INDIA YOUR WITH ACCT ACCOUNT SPENT TRANSFER ONLINE".split())


def _words(text):
    return set(re.findall(r"[A-Z]{4,}", text.upper())) - _DULL


def _alike(body, descr):
    cash = r"\bATM\b|\b[NE]WD\b|\bWDL\b|WITHDRAW"
    return bool(_words(body) & _words(descr)) or bool(re.search(cash, body, re.I) and re.search(cash, descr, re.I))


def _account(accounts, m):
    """The one account that fits the bank, the last digits and card or not."""
    fit = [a for a in accounts if a["bank"].upper() == (m["bank"] or "").upper() and (a["type"] == "card") == bool(m["card"]) and a["last4"] and m["last4"]
           and (a["last4"].endswith(m["last4"]) or m["last4"].endswith(a["last4"]))]
    return fit[0] if len(fit) == 1 else None


def reconcile(c):
    """Works out every message again from the statements there are now, so importing or undoing one always gives the same answer.
    The user's own decisions stay. An unconfirmed message has its own transaction, which goes away when the statement row arrives."""
    todo = c.execute("SELECT * FROM messages WHERE type='tx' ORDER BY at, id").fetchall()
    if not todo:
        return
    accounts = c.execute("SELECT * FROM accounts WHERE type NOT IN('cash','deel')").fetchall()
    rows, spans = {}, {}
    for t in c.execute("SELECT * FROM tx WHERE statement_id IS NOT NULL AND dup_of IS NULL ORDER BY date, id"):
        rows.setdefault(t["account_id"], []).append(t)
    for s in c.execute("SELECT s.account_id, s.start, s.end, a.type FROM statements s JOIN accounts a ON a.id=s.account_id WHERE s.start IS NOT NULL"):
        # A card statement starts at its first purchase, but the bill covers the whole month before it
        start = min(s["start"], (date.fromisoformat(s["end"]) - timedelta(days=27)).isoformat()) if s["type"] == "card" else s["start"]
        spans.setdefault(s["account_id"], []).append((start, s["end"]))
    everything = {t["id"]: t for ts in rows.values() for t in ts}
    used, left = set(), []

    def settle(m, state, t=None):
        old = c.execute("SELECT * FROM tx WHERE msg_id=?", (m["id"],)).fetchone()
        if t is not None:
            used.add(t["id"])
        if old and state != "pending":
            if t is not None:
                if old["src"] == "user" and t["src"] != "user":
                    c.execute("UPDATE tx SET kind=?, category=?, biz_pct=?, biz_ok=?, note=?, src='user' WHERE id=?", (old["kind"], old["category"], old["biz_pct"], old["biz_ok"], old["note"], t["id"]))
                # Cash already moved to someone's wallet stays there, with the statement's amount and date
                c.execute("UPDATE tx SET pair=?, amount=?, date=? WHERE src='mirror' AND pair=?", (t["id"], -t["amount"], t["date"], old["id"]))
            c.execute("DELETE FROM tx WHERE src='mirror' AND pair=?", (old["id"],))
            c.execute("UPDATE tx SET pair=NULL WHERE pair=?", (old["id"],))
            c.execute("DELETE FROM tx WHERE id=?", (old["id"],))
        c.execute("UPDATE messages SET state=?, tx_id=? WHERE id=?", (state, t["id"] if t is not None else None, m["id"]))

    def agrees(m, t):
        return (m["amount"] == t["amount"]) if m["amount"] else (m["cur"], m["fx"]) == (t["fx_cur"], t["fx_amt"] if t["amount"] < 0 else -(t["fx_amt"] or 0))

    for m in todo:
        if m["linked"] in everything:
            settle(m, "confirmed" if m["dismissed"] or agrees(m, everything[m["linked"]]) else "differs", everything[m["linked"]])
        elif m["dismissed"] and not m["tx_id"]:
            settle(m, "dismissed")
        else:
            left.append(m)
    later = []
    for m in left:  # the bank's own reference number first
        a = _account(accounts, m)
        if not a:
            settle(m, "no account")
            continue
        nums, ref = numbers(m["body"]), re.sub(r"\W", "", m["ref"].upper())
        fit = [t for t in rows.get(a["id"], []) if t["id"] not in used and abs((date.fromisoformat(t["date"]) - date.fromisoformat(m["date"])).days) <= 10
               and (nums & numbers(f"{t['descr']} {t['ref']}") or (len(ref) >= 6 and ref in re.sub(r"\W", "", f"{t['descr']} {t['ref']}".upper())))]
        way = m["amount"] or -m["fx"]
        fit = [t for t in fit if agrees(m, t)] or [t for t in fit if (t["amount"] > 0) == (way > 0)] or fit
        if len(fit) == 1:
            settle(m, "confirmed" if m["dismissed"] or agrees(m, fit[0]) else "differs", fit[0])
        else:
            later.append((m, a))
    for m, a in later:
        window = 7 if a["type"] == "card" else 3
        fit = [t for t in rows.get(a["id"], []) if t["id"] not in used and agrees(m, t) and abs((date.fromisoformat(t["date"]) - date.fromisoformat(m["date"])).days) <= window]
        good = [t for t in fit if _alike(m["body"], t["descr"])]
        if good and len({(t["date"], t["descr"]) for t in good}) == 1:  # identical purchases are interchangeable
            settle(m, "confirmed", good[0])
            continue
        if fit:
            settle(m, "ask")
            continue
        covered = lambda d: any(s <= d <= e for s, e in spans.get(a["id"], []))
        late = (date.fromisoformat(m["date"]) + timedelta(days=window)).isoformat()
        if covered(m["date"]) and covered(late):
            settle(m, "missing")
            continue
        settle(m, "pending")
        if m["amount"] and not c.execute("SELECT 1 FROM tx WHERE msg_id=?", (m["id"],)).fetchone():
            c.execute("INSERT INTO tx(account_id,date,amount,descr,ref,kind,category,msg_id) VALUES(?,?,?,?,?,'expense','Other',?)",
                      (a["id"], m["date"], m["amount"], tidy(m), m["ref"], m["id"]))


def tidy(m):
    """A short description that the category rules can still read."""
    if re.search(r"\bATM\b|withdraw", m["body"], re.I):
        return "ATM WITHDRAWAL " + m["merchant"].upper()
    return m["merchant"].upper() or " ".join(m["body"].split())[:80]


def choices(c, m):
    """Statement rows the user can link a message to, closest first."""
    a = _account(c.execute("SELECT * FROM accounts").fetchall(), m)
    if not a:
        return []
    return c.execute("SELECT * FROM tx WHERE account_id=? AND statement_id IS NOT NULL AND dup_of IS NULL AND abs(julianday(date)-julianday(?))<=10 "
                     "AND id NOT IN (SELECT tx_id FROM messages WHERE tx_id IS NOT NULL AND id<>?) ORDER BY abs(abs(amount)-?), abs(julianday(date)-julianday(?)) LIMIT 8",
                     (a["id"], m["date"], m["id"], abs(m["amount"] or 0), m["date"])).fetchall()


def decide(c, mid, do, tx=None, note=""):
    m = c.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if not m:
        raise ValueError("That message is no longer here.")
    if do == "link":
        if m["type"] != "tx" or tx not in {t["id"] for t in choices(c, m)}:
            raise ValueError("Choose one of the listed transactions.")
        c.execute("UPDATE messages SET linked=?, dismissed=0, note=? WHERE id=?", (tx, note.strip(), mid))
    elif do == "dismiss":
        c.execute("UPDATE messages SET dismissed=1, note=? WHERE id=?", (note.strip(), mid))
    elif do == "undo":
        c.execute("UPDATE messages SET linked=NULL, dismissed=0, note='' WHERE id=?", (mid,))
    else:
        raise ValueError("Choose what to do with this message.")


def forget(c, keep=()):
    """Deletes stored messages, except from the senders to keep, and whatever was counted only because of one."""
    for m in c.execute("SELECT id, sender FROM messages").fetchall():
        if code(m["sender"]) not in keep:
            c.execute("DELETE FROM tx WHERE src='mirror' AND pair IN (SELECT id FROM tx WHERE msg_id=?)", (m["id"],))
            c.execute("UPDATE tx SET pair=NULL WHERE pair IN (SELECT id FROM tx WHERE msg_id=?)", (m["id"],))
            c.execute("DELETE FROM tx WHERE msg_id=?", (m["id"],))
            c.execute("DELETE FROM messages WHERE id=?", (m["id"],))


def unmentioned(c):
    """Statement payments above the bank's alert limit that had no message. Only for the time messages were arriving."""
    out = []
    for t in c.execute("SELECT t.* FROM v t WHERE t.statement_id IS NOT NULL AND t.amount<0 AND t.kind<>'charge' "
                       "AND t.id NOT IN (SELECT tx_id FROM messages WHERE tx_id IS NOT NULL) ORDER BY t.date DESC").fetchall():
        span = c.execute("SELECT min(m.date), max(m.date), (SELECT max(skip) FROM senders WHERE upper(bank)=upper(?)) FROM messages m WHERE m.type='tx' AND upper(m.bank)=upper(?) AND m.card=? AND m.last4<>'' "
                         "AND (? LIKE '%'||m.last4 OR m.last4 LIKE '%'||?)", (t["bank"], t["bank"], int(t["acct_type"] == "card"), t["last4"], t["last4"])).fetchone()
        # From January 2027 banks may skip messages for payments of up to Rs 500
        limit = max(span[2] or 0, 500_00 if t["date"] >= "2027-01-01" else 0)
        if span[0] and span[0] <= t["date"] <= span[1] and -t["amount"] > limit:
            out.append(t)
    return out


def flags(c):
    """[(key, title, detail)] for the Needs attention page."""
    out = []
    for m in c.execute("SELECT m.*, t.amount AS real FROM messages m LEFT JOIN tx t ON t.id=m.tx_id WHERE m.dismissed=0 AND (m.type='scam' OR m.state IN('differs','missing','ask')) ORDER BY m.at DESC").fetchall():
        said = f"₹{rupees(abs(m['amount']))}" if m["amount"] else f"{m['cur']} {rupees(abs(m['fx'] or 0))}"
        where = f"{m['bank']} {m['last4']}"
        if m["type"] == "scam":
            out.append((f"msg-{m['id']}", f"Possible fake bank message from {m['sender']}", f"Received {m['at'][:16].replace('T', ' ')}. It talks about your account and has a link, but it is not from a bank sender. Do not open the link or call the number."))
        elif m["state"] == "differs" and m["real"] is not None:
            out.append((f"msg-{m['id']}-differs", f"{where}: message says {said}, statement says ₹{rupees(abs(m['real']))}", "The statement is used in your totals. Ask the bank if the statement looks wrong."))
        elif m["state"] == "missing":
            out.append((f"msg-{m['id']}-missing", f"{where}: {said} in a message is not in the statement", "It is left out of your totals. It may have been declined or reversed."))
        elif m["state"] == "ask":
            out.append((f"msg-{m['id']}-ask", f"{where}: which payment is this message about?", f"{said} fits more than one line, or the name is different."))
    return out
