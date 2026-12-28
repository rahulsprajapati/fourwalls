"""Saving imports, who owns what, what each transaction is, and cash wallets."""
import re
from collections import Counter
from datetime import date, datetime
from difflib import SequenceMatcher

from . import messages
from .parse import foreign, rupees

KINDS = ["expense", "income", "transfer", "investment", "charge", "tax", "refund"]
CATEGORIES = ["Groceries", "Food", "Rent", "Utilities", "Fuel", "Travel", "Shopping", "Health", "Insurance", "Entertainment", "Subscriptions",
              "Education", "Loan / EMI", "Software", "Professional fees", "Salaries paid", "Office", "Untracked cash", "Other",
              "Salary", "Business income", "Interest", "Dividend", "Gift", "Other income",
              "Card bill payment", "Own transfer", "Cash withdrawal", "Cash deposit", "Opening cash",
              "Mutual fund / SIP", "Stocks", "Gold", "Retirement",
              "Bank fee", "Card fee", "ATM fee", "Interest charged", "Forex markup", "GST on charges", "Income tax", "TDS", "TCS", "GST", "Refund"]

# First match wins. (pattern, kind, category)
OUT = [
    (r"\bTCS\b", "tax", "TCS"),
    (r"\bTDS\b", "tax", "TDS"),
    (r"INCOME ?TAX|ADVANCE TAX|\bCBDT|SELF ASSESSMENT", "tax", "Income tax"),
    (r"GST PAYMENT|\bCPIN|\bGSTN\b|GST CHALLAN", "tax", "GST"),
    (r"^GST\b|(?<!INCL )\bGST (ON|@|\d+(\.\d+)?%)|\b[ICS]GST\b", "charge", "GST on charges"),
    (r"MARKUP|MARK UP|FCY|FOREX FEE|CURRENCY CONVERSION", "charge", "Forex markup"),
    (r"(ATM|CASH).*(CHARGE|CHRG|FEE)", "charge", "ATM fee"),
    (r"FINANCE CHARGE|INTEREST CHARGED|LATE (PAYMENT )?FEE|OVERLIMIT", "charge", "Interest charged"),
    (r"ANNUAL FEE|JOINING FEE|RENEWAL FEE|FUEL SURCHARGE", "charge", "Card fee"),
    (r"\bCHRGS?\b|\bCHGS?\b|\bCHARGES?\b|PROCESSING FEE", "charge", "Bank fee"),
    (r"\bATM\b|\b[NE]WD\b|\bATW\b|(CASH|CSH) ?(WDL|WITHDRAWAL)", "transfer", "Cash withdrawal"),
    (r"CARD BILL|^CC \d|CREDIT CARD|CRED\.CLUB|\bCRED\b|ONECARD|SCAPIA|SBI ?CARDS?\b", "transfer", "Card bill payment"),
    (r"OWNER TRANSFER|\bSELF\b|DRAWINGS|OWN A/?C", "transfer", "Own transfer"),
    (r"GOLD", "investment", "Gold"),
    (r"MUTUAL FUND|\bSIP\b|\bMF\b|TICKERTAPE|INDIAN CLEARING|\bICCL\b|BSE STAR", "investment", "Mutual fund / SIP"),
    (r"ZERODHA|GROWW|UPSTOX", "investment", "Stocks"),
    (r"\bNPS\b|\bPPF\b|NATIONAL PENSION", "investment", "Retirement"),
    (r"SALARY", "expense", "Salaries paid"),
    (r"\bEMI\b|\bLOAN\b", "expense", "Loan / EMI"),
    (r"INSURANCE|\bLIC\b|PREMIUM", "expense", "Insurance"),
    (r"CA FEES|CONSULTANCY|PROFESSIONAL FEE|LEGAL", "expense", "Professional fees"),
    (r"COWORKING|OFFICE", "expense", "Office"),
    (r"HOSTING|CLOUD|SOFTWARE|GITHUB|\bAWS\b|GOOGLE WORKSPACE|ADOBE|ANTHROPIC|OPENAI", "expense", "Software"),
    (r"NETFLIX|SPOTIFY|STREAMING|SUBSCRIPTION|HOTSTAR|PRIME VIDEO|YOUTUBE", "expense", "Subscriptions"),
    (r"\bRENT\b", "expense", "Rent"),
    (r"GROCER|BIGBASKET|BLINKIT|ZEPTO|\bDMART\b|SUPERMARKET|KIRANA|INSTAMART", "expense", "Groceries"),
    (r"SWIGGY|ZOMATO|CAFE|RESTAURANT|TEA STALL|FOOD|BAKERY|PIZZA|COFFEE", "expense", "Food"),
    (r"ELECTRIC|RECHARGE|BROADBAND|\bWATER\b|GAS BILL|AIRTEL|\bJIO\b|VODAFONE|MSEDCL|BESCOM", "expense", "Utilities"),
    (r"FUEL|PETROL|\bHPCL\b|\bBPCL\b|INDIAN ?OIL|\bSHELL\b", "expense", "Fuel"),
    (r"AIRLINE|HOTEL|RAIL|IRCTC|\bUBER\b|\bOLA\b|CABS?\b|MAKEMYTRIP|INDIGO|TRAVEL|METRO", "expense", "Travel"),
    (r"PHARMA|HOSPITAL|CLINIC|MEDICAL|APOLLO|DIAGNOSTIC", "expense", "Health"),
    (r"MOVIE|CINEMA|\bPVR\b|BOOKMYSHOW|GAMES?\b", "expense", "Entertainment"),
    (r"SCHOOL|COLLEGE|UNIVERSITY|TUITION|COURSE", "expense", "Education"),
    (r"AMAZON|FLIPKART|MYNTRA|STYLE|FASHION|ELECTRONICS|\bSTORE\b|\bMALL\b", "expense", "Shopping"),
]
IN = [
    (r"REFUND|REVERSAL|CASHBACK|REVERSED", "refund", "Refund"),
    (r"OWNER TRANSFER|\bSELF\b|OWN A/?C", "transfer", "Own transfer"),
    (r"CASH DEP|\bCDM\b|BY CASH", "transfer", "Cash deposit"),
    (r"SALARY", "income", "Salary"),
    (r"INWARD REMITTANCE|\bDEEL\b|INVOICE", "income", "Business income"),
    (r"GIFT", "income", "Gift"),
    (r"DIVIDEND|\bDIV\b", "income", "Dividend"),
    (r"INTEREST|\bINT\.? ?PD|INT\.PD", "income", "Interest"),
    # Money coming back from an investment is not income; only the gain is, and that is worked out from the trades
    (r"MUTUAL FUND|REDEMPTION|INDIAN CLEARING|\bICCL\b|BSE STAR", "investment", "Mutual fund / SIP"),
    (r"ZERODHA|GROWW|UPSTOX", "investment", "Stocks"),
]


def classify(desc, amount, acct_type, rules=()):
    """(kind, category, biz_pct or None)"""
    d = desc.upper()
    if foreign(desc)[0]:
        d = re.sub(r"\(.*?\)", "", d)  # "(0% markup)" describes a purchase, it is not a fee
    for r in rules:
        if r["pattern"].upper() in desc.upper():
            return r["kind"], r["category"], r["biz_pct"]
    if amount > 0:
        if acct_type == "card":
            if re.search(r"PAYMENT|AUTOPAY|\bNEFT\b|\bIMPS\b", d) and not re.search(r"REFUND|REVERS", d):
                return "transfer", "Card bill payment", None
            return "refund", "Refund", None
        for pat, kind, cat in IN:
            if re.search(pat, d):
                return kind, cat, None
        return "income", "Business income" if acct_type == "current" else "Other income", None
    for pat, kind, cat in OUT:
        if re.search(pat, d) and not (acct_type == "card" and cat in ("Card bill payment", "Own transfer")):
            return kind, cat, None
    return "expense", "Other", None


# ---------- people ----------

TITLES = r"^(?:M/S|MR|MRS|MS|SHRI|SMT|DR|KUM)\b\.?\s*"


def norm(name):
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", re.sub(TITLES, "", name.strip().upper())).split())


def guess_kind(name, acct_type="savings"):
    n = norm(name)
    if re.search(r"\bHUF\b", n):
        return "huf"
    if acct_type == "current" or re.match(r"\s*M/S", name, re.I) or re.search(r"\b(SERVICES|ENTERPRISES?|TRADERS|SOLUTIONS|LTD|LLP|PVT|CONSULTANCY|STUDIO)\b", n):
        return "business"
    return "person"


def similar(a, b):
    a, b = norm(a).split(), norm(b).split()
    if not a or not b or ("HUF" in a) != ("HUF" in b):
        return False
    short, long = sorted((a, b), key=len)
    # Every word of the shorter name appears in the longer one, as a word or an initial.
    # A middle initial alone is not enough: Rohan K Mehta is not Kavya Mehta.
    same = lambda w, x: w == x or (min(len(w), len(x)) == 1 and w[0] == x[0])
    if short[-1] == long[-1] and all(any(same(w, x) for x in long) for w in short) and (same(short[0], long[0]) or set(short[:-1]) & set(long[:-1])):
        return True
    return SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() >= 0.88


def owners(c, staff=False):
    """The family, and employees too when asked."""
    return c.execute("SELECT e.*, p.name AS parent_name FROM entities e LEFT JOIN entities p ON p.id=e.parent WHERE e.merged_into IS NULL " + ("" if staff else "AND e.staff=0 ") +
                     "ORDER BY e.staff, COALESCE(e.parent, e.id), e.parent IS NOT NULL, e.id").fetchall()


def match_owner(c, holder):
    """(exact owner id or None, [similar owners])"""
    if not norm(holder):
        return None, []
    everyone = c.execute("SELECT id, name, kind, merged_into FROM entities").fetchall()
    for e in everyone:
        if norm(e["name"]) == norm(holder):
            return e["merged_into"] or e["id"], []
    return None, [e for e in everyone if not e["merged_into"] and similar(e["name"], holder)]


def add_entity(c, name, kind, parent=None, staff=False):
    name = re.sub(TITLES, "", name.strip(), flags=re.I).strip()
    if not name:
        raise ValueError("Enter a name.")
    if kind not in ("person", "business", "huf"):
        raise ValueError("Choose person, business or HUF.")
    if kind == "business":
        p = c.execute("SELECT kind, staff FROM entities WHERE id=? AND merged_into IS NULL", (parent,)).fetchone()
        if not p or p["kind"] == "business":
            raise ValueError("Choose the person or HUF this business belongs to.")
    else:
        parent = None
    staff = p["staff"] if parent else staff
    return c.execute("INSERT INTO entities(name,kind,parent,staff) VALUES(?,?,?,?)", (name.title() if name.isupper() and kind != "huf" else name, kind, parent, int(staff))).lastrowid


def set_staff(c, who, on):
    """An employee's accounts can be looked at, but are never part of the family's totals, tax or transfers."""
    if not c.execute("SELECT 1 FROM entities WHERE id=? AND merged_into IS NULL AND kind<>'business'", (who,)).fetchone():
        raise ValueError("Choose a person or an HUF.")
    c.execute("UPDATE entities SET staff=? WHERE ? IN (id, parent, merged_into)", (int(on), who))
    refresh(c)
    c.commit()


def merge(c, a, b):
    x = c.execute("SELECT * FROM entities WHERE id=? AND merged_into IS NULL", (a,)).fetchone()
    y = c.execute("SELECT * FROM entities WHERE id=? AND merged_into IS NULL", (b,)).fetchone()
    if not x or not y or a == b:
        raise ValueError("Choose two different people.")
    if x["kind"] != y["kind"]:
        raise ValueError("A person, a business and an HUF are separate for tax and cannot be merged.")
    if x["staff"] != y["staff"]:
        raise ValueError("One of them is marked as an employee and the other is not.")
    if c.execute("SELECT 1 FROM entities WHERE merged_into=? OR parent=?", (a, a)).fetchone():
        raise ValueError(f"{x['name']} already has a business or another merged name. Merge the other way round.")
    c.execute("UPDATE entities SET merged_into=? WHERE id=?", (b, a))
    refresh(c)
    c.commit()


def unmerge(c, a):
    c.execute("UPDATE entities SET merged_into=NULL WHERE id=?", (a,))
    refresh(c)
    c.commit()


# ---------- imports ----------

def find_account(c, bank, last4, acct_type):
    if not last4:
        return None
    return c.execute("SELECT a.*, COALESCE(e.merged_into,e.id) AS owner FROM accounts a JOIN entities e ON e.id=a.entity_id "
                     "WHERE a.bank=? AND a.last4=? AND a.type=?", (bank, last4, acct_type)).fetchone()


def _account(c, entity, bank, acct_type, last4=""):
    r = c.execute("SELECT a.id FROM accounts a JOIN entities e ON e.id=a.entity_id WHERE COALESCE(e.merged_into,e.id)=? AND bank=? AND type=? AND last4=?",
                  (entity, bank, acct_type, last4)).fetchone()
    return r["id"] if r else c.execute("INSERT INTO accounts(entity_id,bank,type,last4) VALUES(?,?,?,?)", (entity, bank, acct_type, last4)).lastrowid


def _key(r):
    # The balance identifies a row on its own; without one, the wording has to
    return (r["date"], r["amount"], r["balance"] if r["balance"] is not None else re.sub(r"\W", "", r["descr"].upper()))


def save(c, st, entity, digest):
    """Stores a checked statement. Rows an earlier statement already has are kept but hidden. Returns (new, already there)."""
    if c.execute("SELECT 1 FROM statements WHERE hash=?", (digest,)).fetchone():
        raise ValueError("This exact file has already been imported.")
    acc = _account(c, entity, st.bank or "Bank", st.kind, st.last4)
    iso = lambda d: d.isoformat() if d else None
    sid = c.execute("INSERT INTO statements(account_id,file,hash,holder,start,end,opening,closing,due_date,total_due,min_due,status,problem,imported_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (acc, st.file, digest, st.holder, iso(st.start), iso(st.end), st.opening, st.closing, iso(st.due_date), st.total_due, st.min_due,
                     st.status, st.problem, datetime.now().isoformat(timespec="seconds"))).lastrowid
    there = {}
    for r in c.execute("SELECT id,date,amount,balance,descr FROM tx WHERE account_id=? AND dup_of IS NULL AND statement_id IS NOT NULL", (acc,)):
        there.setdefault(_key(r), []).append(r["id"])
    hidden = 0
    for r in st.rows:
        row = {"date": iso(r.date), "amount": r.amount, "balance": r.balance, "descr": r.desc}
        same = there.get(_key(row))
        dup = same.pop(0) if same else None
        hidden += dup is not None
        cur, amt = foreign(r.desc)
        c.execute("INSERT INTO tx(account_id,statement_id,date,amount,descr,ref,balance,kind,category,dup_of,fx_cur,fx_amt) VALUES(?,?,?,?,?,?,?,'expense','Other',?,?,?)",
                  (acc, sid, row["date"], r.amount, r.desc, r.ref, r.balance, dup, cur, amt))
    refresh(c)
    c.commit()
    return len(st.rows) - hidden, hidden


def set_balance(c, account, value, when):
    """For a bank whose statements show no balance: the user says what it was at the "start" or "end" of the newest one."""
    s = c.execute("SELECT id FROM statements WHERE account_id=? AND end IS NOT NULL ORDER BY end DESC, id DESC LIMIT 1", (account,)).fetchone()
    if not s or when not in ("start", "end") or c.execute("SELECT 1 FROM tx WHERE statement_id=? AND balance IS NOT NULL", (s["id"],)).fetchone():
        raise ValueError("A balance can be typed only for an account whose newest statement shows none.")
    moved = c.execute("SELECT COALESCE(SUM(amount),0) FROM tx WHERE statement_id=?", (s["id"],)).fetchone()[0]
    opening = value if when == "start" else value - moved
    c.execute("UPDATE statements SET opening=?, closing=? WHERE id=?", (opening, opening + moved, s["id"]))
    c.commit()


def save_deel(c, rows, file, entity, digest):
    if c.execute("SELECT 1 FROM statements WHERE hash=?", (digest,)).fetchone():
        raise ValueError("This exact file has already been imported.")
    acc = _account(c, entity, "Deel", "deel")
    days = [r["date"].isoformat() for r in rows]
    sid = c.execute("INSERT INTO statements(account_id,file,hash,start,end,status,imported_at) VALUES(?,?,?,?,?,'ok',?)",
                    (acc, file, digest, min(days), max(days), datetime.now().isoformat(timespec="seconds"))).lastrowid
    there = Counter(tuple(r) for r in c.execute("SELECT d.date,d.type,d.descr,d.amount FROM deel d JOIN statements s ON s.id=d.statement_id WHERE s.account_id=?", (acc,)))
    new = 0
    for r in rows:
        k = (r["date"].isoformat(), r["type"], r["descr"], r["amount"])
        if there[k] > 0:
            # shortcut: overlapping Deel rows are skipped, so undoing the first file needs the second imported again
            there[k] -= 1
            continue
        c.execute("INSERT INTO deel(statement_id,date,type,descr,cur,amount,fee,net) VALUES(?,?,?,?,?,?,?,?)", (sid, *k[:3], r["cur"], r["amount"], r["fee"], r["net"]))
        new += 1
    c.commit()
    return new, len(rows) - new


def undo(c, sid):
    """Removes a statement. Where another statement covers the same rows, its copies take over with any edits made."""
    if not c.execute("SELECT 1 FROM statements WHERE id=?", (sid,)).fetchone():
        raise ValueError("That import no longer exists.")
    for t in c.execute("SELECT * FROM tx WHERE statement_id=? AND dup_of IS NULL", (sid,)).fetchall():
        copies = [r["id"] for r in c.execute("SELECT id FROM tx WHERE dup_of=? AND statement_id<>? ORDER BY id", (t["id"], sid))]
        if copies:
            c.execute("UPDATE tx SET dup_of=NULL, kind=?, category=?, src=?, biz_pct=?, biz_ok=?, note=?, include_tax=?, tax_fy=?, tax_fee=? WHERE id=?",
                      (t["kind"], t["category"], t["src"], t["biz_pct"], t["biz_ok"], t["note"], t["include_tax"], t["tax_fy"], t["tax_fee"], copies[0]))
            c.execute("UPDATE shares SET tx_id=? WHERE tx_id=?", (copies[0], t["id"]))
            c.executemany("UPDATE tx SET dup_of=? WHERE id=?", [(copies[0], x) for x in copies[1:]])
    c.execute("UPDATE tx SET pair=NULL WHERE pair IN (SELECT id FROM tx WHERE statement_id=?) AND src<>'mirror'", (sid,))
    c.execute("DELETE FROM tx WHERE statement_id=?", (sid,))
    c.execute("DELETE FROM deel WHERE statement_id=?", (sid,))
    c.execute("DELETE FROM statements WHERE id=?", (sid,))
    c.execute("DELETE FROM accounts WHERE type<>'cash' AND cash_limit IS NULL AND id NOT IN (SELECT account_id FROM tx) AND id NOT IN (SELECT account_id FROM statements)")
    refresh(c)
    c.commit()


# ---------- working out what everything is ----------

def refresh(c):
    """Re-reads every transaction the user has not set by hand, then pairs transfers and cash."""
    messages.reconcile(c)
    rules = c.execute("SELECT * FROM rules ORDER BY length(pattern) DESC").fetchall()
    c.execute("UPDATE tx SET pair=NULL WHERE (statement_id IS NOT NULL OR msg_id IS NOT NULL) AND pair NOT IN (SELECT id FROM tx WHERE dup_of IS NULL)")
    for t in c.execute("SELECT * FROM every WHERE (statement_id IS NOT NULL OR msg_id IS NOT NULL) AND src<>'user'").fetchall():
        kind, cat, pct = classify(t["descr"], t["amount"], t["acct_type"], rules)
        works = t["owner_kind"] == "business" or t["acct_type"] == "current"
        own = pct is not None
        if pct is None:
            pct = 100 if works and kind in ("expense", "charge", "refund", "income") else 0
        c.execute("UPDATE tx SET kind=?, category=?, src=?, biz_pct=?, biz_ok=? WHERE id=?",
                  (kind, cat, "rule" if own else "auto", pct, int(own or (kind == "income" and works)), t["id"]))
    _pair_transfers(c)
    _sync_cash(c)


def _numbers(t):
    return {n for n in re.findall(r"\d{8,}", f"{t['descr']} {t['ref']}") if n.strip("0")}


def _pair_transfers(c):
    c.execute("UPDATE tx SET pair=NULL WHERE (statement_id IS NOT NULL OR msg_id IS NOT NULL) AND pair IN (SELECT id FROM tx WHERE (statement_id IS NOT NULL OR msg_id IS NOT NULL))")
    rows = [t for t in c.execute("SELECT * FROM v WHERE (statement_id IS NOT NULL OR msg_id IS NOT NULL) ORDER BY date, id").fetchall()
            if "SALARY" not in t["descr"].upper() and not (t["src"] == "user" and t["kind"] != "transfer")]
    into = {}
    for t in rows:
        if t["amount"] > 0:
            into.setdefault(t["amount"], []).append(t)
    names = [norm(e["name"]) for e in c.execute("SELECT name FROM entities WHERE staff=0")]
    used = set()

    def link(a, b):
        used.update((a["id"], b["id"]))
        card = "card" in (a["acct_type"], b["acct_type"])
        for x, y in ((a, b), (b, a)):
            c.execute("UPDATE tx SET pair=?, kind='transfer', category=?, biz_pct=0 WHERE id=?", (y["id"], "Card bill payment" if card else "Own transfer", x["id"]))

    def near(o):
        return [i for i in into.get(-o["amount"], []) if i["id"] not in used and i["account_id"] != o["account_id"]
                and abs((date.fromisoformat(i["date"]) - date.fromisoformat(o["date"])).days) <= 3]

    outs = [t for t in rows if t["amount"] < 0]
    for o in outs:  # a shared reference number is proof
        hit = [i for i in near(o) if _numbers(o) & _numbers(i)]
        if len(hit) == 1:
            link(o, hit[0])
    for o in outs:  # otherwise both sides must look like a transfer and there must be only one choice
        if o["id"] in used:
            continue
        looks = lambda t: t["kind"] == "transfer" and t["category"] in ("Card bill payment", "Own transfer") or any(n and n in norm(t["descr"]) for n in names)
        hit = [i for i in near(o) if looks(i) and looks(o)]
        if len(hit) == 1:
            link(o, hit[0])


def wallet(c, entity):
    return _account(c, entity, "Cash", "cash")


def _sync_cash(c):
    """Each ATM withdrawal or cash deposit has a mirror entry in a cash wallet."""
    c.execute("DELETE FROM tx WHERE statement_id IS NULL AND src='mirror' AND pair NOT IN "
              "(SELECT id FROM v WHERE category IN('Cash withdrawal','Cash deposit'))")
    for t in c.execute("SELECT * FROM v WHERE acct_type NOT IN('cash') AND category IN('Cash withdrawal','Cash deposit') "
                       "AND id NOT IN (SELECT pair FROM tx WHERE src='mirror')").fetchall():
        c.execute("INSERT INTO tx(account_id,date,amount,descr,kind,category,src,pair) VALUES(?,?,?,?,'transfer',?,'mirror',?)",
                  (wallet(c, t["owner"]), t["date"], -t["amount"], f"{t['bank']} {t['last4']}", t["category"], t["id"]))


def edit(c, tid, kind, category, biz_pct, note="", remember=""):
    t = c.execute("SELECT * FROM every WHERE id=?", (tid,)).fetchone()
    if not t or t["src"] == "mirror":
        raise ValueError("That transaction cannot be edited here.")
    if kind not in KINDS or category not in CATEGORIES or not 0 <= biz_pct <= 100:
        raise ValueError("Choose a type and category from the list.")
    remember = remember.strip()
    if remember:
        if len(remember) < 3 or remember.upper() not in t["descr"].upper():
            raise ValueError("The words to remember must be at least 3 letters and appear in this transaction.")
        c.execute("INSERT INTO rules(pattern,kind,category,biz_pct) VALUES(?,?,?,?) ON CONFLICT(pattern) DO UPDATE SET kind=excluded.kind, category=excluded.category, biz_pct=excluded.biz_pct",
                  (remember, kind, category, biz_pct))
    c.execute("UPDATE tx SET kind=?, category=?, biz_pct=?, biz_ok=1, src=CASE WHEN src='cash' THEN src ELSE 'user' END, note=? WHERE id=?", (kind, category, biz_pct, note.strip(), tid))
    if category not in ("Salaries paid", "Professional fees", "TDS"):
        c.execute("DELETE FROM shares WHERE tx_id=?", (tid,))
    if (kind, category) != ("tax", "Income tax"):
        c.execute("UPDATE tx SET tax_fee=0 WHERE id=?", (tid,))
    refresh(c)
    c.commit()


# ---------- salaries, TDS paid for others, and advance tax ----------

def payees(c, root):
    """Who a payment can be for: employees first, then the rest of the family, but not the payer."""
    return sorted((o for o in owners(c, True) if o["kind"] != "business" and o["id"] != root), key=lambda o: not o["staff"])


def guess_payee(t, people, credits):
    """The person whose own statement shows this payment arriving, or whose name is in its description."""
    there = {x["owner"] for x in credits if x["amount"] == -t["amount"] and _numbers(x) & _numbers(t) and abs((date.fromisoformat(x["date"]) - date.fromisoformat(t["date"])).days) <= 3} & {p["id"] for p in people}
    named = {p["id"] for p in people if norm(p["name"]) and f" {norm(p['name'])} " in f" {norm(t['descr'])} "}
    return next((ids.copy().pop() for ids in (there, named) if len(ids) == 1), None)


def tds_months(day):
    """The months a TDS payment made on `day` can be for: the usual one, the month before, comes first."""
    y, m = int(day[:4]), int(day[5:7])
    back = lambda n: "{}-{:02}".format(*(lambda k: (k // 12, k % 12 + 1))(y * 12 + m - 1 - n))
    return [back(n) for n in (1, 0, *range(2, 25))]


def tax_years(day):
    """The financial years an income tax payment made on `day` can be for: the one it was paid in comes first, then the two before."""
    y = int(day[:4]) - (day[5:7] < "04")
    return [str(y - n) for n in range(3)]


def mark(c, tid, what, parts=(), month=None, fy=None, tax=None):
    """Says what a payment was: "salary" or "tds" for the people in `parts` {id: paise}, your own "advance" tax, or "clear" to let Fourwalls decide again.
    `month` is the one the TDS was deducted in; salaries do not use it. `fy` is the year the advance tax is for,
    and `tax` the part of the payment that is tax: the rest is what the card or bank charged for it."""
    t = c.execute("SELECT * FROM v WHERE id=?", (tid,)).fetchone()
    if not t or t["amount"] >= 0 or t["statement_id"] is None:
        raise ValueError("Only a payment from one of your own bank statements can be marked.")
    parts, known = {k: v for k, v in dict(parts).items() if v}, {p["id"]: p for p in payees(c, t["root"])}
    if what not in ("salary", "tds", "advance", "clear") or not parts.keys() <= known.keys() or any(v < 0 for v in parts.values()):
        raise ValueError("Choose people from the list, and enter amounts above zero.")
    if what in ("salary", "tds") and not parts:
        raise ValueError(f"Choose who this {'TDS' if what == 'tds' else what} was for.")
    month = month or tds_months(t["date"])[0]
    if month not in tds_months(t["date"]):
        raise ValueError("Choose the month of the TDS from the list. It cannot be after the payment.")
    if (over := sum(parts.values()) + t["amount"]) > 0:
        raise ValueError(f"The parts add up to ₹{rupees(over)} more than the payment of ₹{rupees(-t['amount'])}.")
    fy = fy or tax_years(t["date"])[0]
    if fy not in tax_years(t["date"]):
        raise ValueError("Choose the financial year from the list. It cannot be after the payment.")
    tax = -t["amount"] if tax is None else tax
    if not 0 < tax <= -t["amount"]:
        raise ValueError(f"The tax must be above zero and not more than the payment of ₹{rupees(-t['amount'])}.")
    c.execute("DELETE FROM shares WHERE tx_id=?", (tid,))
    if what == "clear":
        c.execute("UPDATE tx SET src='auto', include_tax=0, tax_fy='', tax_fee=0 WHERE id=?", (tid,))
    else:
        # An HUF cannot be an employee, so what it gets is a fee
        fee = all(known[k]["kind"] == "huf" for k in parts)
        kind, category = {"salary": ("expense", "Professional fees" if fee else "Salaries paid"), "tds": ("tax", "TDS"), "advance": ("tax", "Income tax")}[what]
        own = what == "advance"
        c.execute("UPDATE tx SET kind=?, category=?, src='user', biz_pct=?, biz_ok=1, include_tax=?, tax_fy=?, tax_fee=? WHERE id=?", (kind, category, 0 if own else 100, int(own), fy if own else "", -t["amount"] - tax if own else 0, tid))
        if not own:
            c.executemany("INSERT INTO shares VALUES(?,?,?,?)", [(tid, k, v, month) for k, v in parts.items()])
    refresh(c)
    c.commit()


# ---------- cash ----------

def add_cash(c, entity, day, amount, descr, direction, category, payee="", biz_pct=0, include_tax=False, cash_ok=False, note="", receipt=None, receipt_type=None):
    date.fromisoformat(day)
    if amount is None or amount <= 0:
        raise ValueError("Enter an amount above zero.")
    if category not in CATEGORIES or not 0 <= biz_pct <= 100:
        raise ValueError("Choose a category from the list.")
    owner = c.execute("SELECT * FROM entities WHERE id=? AND merged_into IS NULL", (entity,)).fetchone()
    if not owner:
        raise ValueError("Choose whose cash this is.")
    if direction == "out":
        kind, amount = "expense", -amount
        if include_tax and not biz_pct:
            raise ValueError("Only business spending can be included in tax. Set the business share first.")
        if include_tax and not payee.strip():
            raise ValueError("Enter who was paid. The daily cash limit is per person paid.")
    else:
        include_tax = category == "Business income"
        kind = "transfer" if category == "Opening cash" else "income"
        biz_pct = 100 if category == "Business income" else 0
        if category not in ("Business income", "Gift", "Other income", "Opening cash"):
            raise ValueError("Choose what kind of cash this is.")
    tid = c.execute("INSERT INTO tx(account_id,date,amount,descr,kind,category,src,biz_pct,biz_ok,payee,note,include_tax,cash_ok,receipt,receipt_type) "
                    "VALUES(?,?,?,?,?,?,'cash',?,1,?,?,?,?,?,?)",
                    (wallet(c, entity), day, amount, descr.strip() or category, kind, category, biz_pct, payee.strip(), note.strip(),
                     int(bool(include_tax)), int(bool(cash_ok)), receipt, receipt_type)).lastrowid
    c.commit()
    return tid


def delete_cash(c, tid):
    if not c.execute("DELETE FROM tx WHERE id=? AND src='cash'", (tid,)).rowcount:
        raise ValueError("Only cash entries you added can be deleted.")
    c.commit()


def move_cash(c, tid, entity):
    if not c.execute("SELECT 1 FROM entities WHERE id=? AND merged_into IS NULL", (entity,)).fetchone():
        raise ValueError("Choose whose cash this is.")
    bank = c.execute("SELECT b.* FROM tx t JOIN v b ON b.id=t.pair WHERE t.id=? AND t.src='mirror'", (tid,)).fetchone()
    if not bank:
        raise ValueError("Only cash from an ATM or a deposit can be moved.")
    # The receiving person may see this on their own phone, so it does not name the other person's account
    descr = f"{bank['bank']} {bank['last4']}" if bank["owner"] == entity else f"From {bank['owner_name']}"
    c.execute("UPDATE tx SET account_id=?, descr=? WHERE id=?", (wallet(c, entity), descr, tid))
    c.commit()


def count_cash(c, entity, day, in_hand):
    """Records the difference between the wallet and the cash actually counted."""
    date.fromisoformat(day)
    if in_hand is None or in_hand < 0:
        raise ValueError("Enter the cash you have.")
    have = c.execute("SELECT COALESCE(SUM(amount),0) FROM v WHERE acct_type='cash' AND owner=? AND date<=?", (entity, day)).fetchone()[0]
    if in_hand > have:
        raise ValueError("You have more cash than Fourwalls knows about. Add the missing cash received first.")
    if in_hand < have:
        add_cash(c, entity, day, have - in_hand, "Untracked cash spending", "out", "Untracked cash")
    return have - in_hand
