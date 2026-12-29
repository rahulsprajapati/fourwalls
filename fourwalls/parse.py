"""Turns tables into a statement and checks that its arithmetic adds up."""
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

DATE_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-] ?\d{2,4}|\d{1,2}[ /.-]?[A-Za-z]{3,9},?[ /.-]{0,2}\d{2,4}|[A-Za-z]{3,9} \d{1,2}, \d{4})(?![.,]\d)"
    r"(?:[T |,]+\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AP]M)?)?\b[|\s]*", re.I)
TIME_RE = re.compile(r"\d{1,2}:\d{2}(:\d{2})?(\s?[AP]M)?", re.I)
DAY_MONTH = re.compile(r"^\s*(\d{1,2})[ /.-]?([A-Za-z]{3,9})\b[|\s]*")
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
CURRENCIES = "USD EUR GBP SGD AED THB JPY AUD CAD CHF HKD MYR IDR VND LKR NPR SAR QAR OMR KWD BHD NZD CNY KRW ZAR SEK NOK DKK TRY".split()
FX_RE = re.compile(rf"\b({'|'.join(CURRENCIES)})\s*([\d,]+(?:\.\d+)?)|([\d,]+\.\d+)\s*({'|'.join(CURRENCIES)})\b")


def parse_date(text, until=None):
    """(date, remaining text). Indian statements are always day first. "05 Apr" gets the latest year that is not after `until`, if that is given."""
    m = DATE_RE.match(str(text or ""))
    if not m:
        m = until and DAY_MONTH.match(str(text or ""))
        month = m and MONTHS.get(m[2][:3].lower())
        for year in (until.year, until.year - 1) if month else ():
            try:
                if (day := date(year, month, int(m[1]))) <= until:
                    return day, text[m.end():]
            except ValueError:
                pass
        return None, None
    raw = m[1].replace(",", "")
    try:
        if re.match(r"\d{4}-", raw):
            day = date.fromisoformat(raw)
        else:
            a, b, c = re.findall(r"\d+|[A-Za-z]+", raw)
            if a.isalpha():
                a, b = b, a
            month = int(b) if b.isdigit() else MONTHS[b[:3].lower()]
            day = date(int(c) + (2000 if len(c) == 2 else 0), month, int(a))
    except (ValueError, KeyError):
        return None, None
    return day, text[m.end():]


def to_paise(text):
    """(paise or None, 'CR' / 'DR' / None)"""
    s = str(text or "").strip()
    if not s:
        return None, None
    hint = None
    if m := re.search(r"\(?\b(cr|dr)\b\.?\)?\s*$", s, re.I) or re.search(r"(?<=\d)(cr|dr)$", s, re.I) or re.search(r"(?<=\d)\s?([CD])$", s):
        hint, s = m[1].upper()[0] + "R", s[:m.start()].strip()
    if s.startswith("+"):
        hint, s = hint or "CR", s[1:]
    s = re.sub(r"₹|Rs\.?|INR|,|\s", "", s, flags=re.I)
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    if not re.fullmatch(r"-?\d+(\.\d+)?|-?\.\d+", s):
        return None, None
    try:
        return int((Decimal(s) * 100).quantize(Decimal(1))), hint
    except InvalidOperation:
        return None, None


def rupees(paise, sign=True):
    """1234567 -> 12,345.67 with Indian grouping"""
    whole, frac = divmod(abs(int(paise or 0)), 100)
    s = str(whole)
    head, tail = s[:-3], s[-3:]
    head = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head)
    return ("-" if sign and (paise or 0) < 0 else "") + (head + "," if head else "") + tail + (f".{frac:02d}" if frac else "")


ROLE_LABELS = {"date": "Date", "desc": "Description", "ref": "Reference", "debit": "Money out", "credit": "Money in",
               "amount": "Amount (one column)", "drcr": "Dr / Cr", "balance": "Balance"}


def _role(cell):
    k = re.sub(r"[^a-z]", "", str(cell).lower())
    if not k or len(k) > 34:
        return None
    if "balance" in k:
        return "balance"
    if re.fullmatch(r"(debitcredit|creditdebit)(amount|inr|rs)?", k):
        return "either"
    if k in ("drcr", "crdr", "type", "transactiontype"):
        return "drcr"
    if "withdrawal" in k or "debit" in k or k in ("dr", "dramount", "paidout", "moneyout"):
        return "debit"
    if "deposit" in k or "credit" in k or k in ("cr", "cramount", "paidin", "moneyin"):
        return "credit"
    if k.startswith("valued"):
        return "value"
    if k in ("date", "txndate", "transactiondate", "trandate", "transdate", "postingdate", "postdate", "dateandtime", "datetime"):
        return "date"
    if "narration" in k or "description" in k or "particular" in k or "remark" in k or "detail" in k or k in ("merchant", "merchantname", "transaction", "transactions"):
        return "desc"
    if "ref" in k or "chq" in k or "cheque" in k:
        return "ref"
    if k.startswith("amount") or k.startswith("amt") or k in ("transactionamount", "inramount", "billingamount"):
        return "amount"
    return None


def header_roles(cells):
    """{'date': column, ...} when this row is a table heading, else None"""
    roles = {}
    for i, c in enumerate(cells):
        if (r := _role(c)) and r not in roles:
            roles[r] = i
    if "date" not in roles and "value" in roles:
        roles["date"] = roles["value"]
    roles.pop("value", None)
    if "either" in roles:  # "Debit/Credit" is the amount itself, or a DR / CR flag beside an amount
        roles.setdefault("drcr" if "amount" in roles else "amount", roles.pop("either"))
    ok = "date" in roles and "desc" in roles and ({"debit", "credit"} <= roles.keys() or "amount" in roles)
    return roles if ok else None


@dataclass
class Row:
    date: date
    desc: str
    ref: str = ""
    amount: int | None = None  # paise; money out is negative
    balance: int | None = None
    hint: str | None = None
    markup: int = 0  # forex fee and its GST, when the bill prints them under a purchase whose amount includes them
    markup_gst: int = 0


@dataclass
class Statement:
    file: str
    rows: list = field(default_factory=list)
    bank: str = ""
    kind: str = "savings"  # savings, current, card
    holder: str = ""
    last4: str = ""
    opening: int | None = None
    closing: int | None = None
    start: date | None = None
    end: date | None = None
    due_date: date | None = None
    total_due: int | None = None
    min_due: int | None = None
    ocr: bool = False
    status: str = "unchecked"  # ok, mismatch, unchecked
    problem: str = ""
    template: dict | None = None  # the user's own template, if one was used


# A tax row under the fee it belongs to, printed without a date of its own. "GST @ 18% = 6.30" is a note, not a row
UNDATED_TAX = re.compile(r"\s*(?:[ICSU]|UT)?GST\b(?!.*=)", re.I)
PAID = re.compile(r"\brepayments?\b|\bpayment received\b|\brefunds?\b", re.I)


def _rows(grid, layouts, card, until=None):
    rows, roles, last, above = [], None, None, None
    for r in grid:
        r = [str(c or "") for c in r]
        found = header_roles(r) or layouts.get(signature(r))
        if found:
            roles, last = found, None
            continue
        if not roles:
            continue
        get = lambda k: r[roles[k]].strip() if k in roles and roles[k] < len(r) else ""
        day, extra = parse_date(get("date"), until)
        if not day and last and UNDATED_TAX.match(f"{get('date')} {get('desc')}") and any(to_paise(get(k))[0] for k in ("debit", "credit", "amount")):
            day, extra = last.date, get("date")
        if not day:
            others = [c for i, c in enumerate(r) if i != roles["desc"] and c.strip() and not (i == roles["date"] and TIME_RE.fullmatch(c.strip()))]
            more = get("desc")
            if last and more and not others and re.search(r"\w", more) and not re.search(r"\bpage \d|\btotal\b|closing bal|statement", more, re.I):
                above = last, last.desc, more
                last.desc += " " + more
            else:
                last = above = None
            continue
        bal, bh = to_paise(get("balance"))
        if bal is not None and bh == "DR":
            bal = -abs(bal)
        row = Row(day, " ".join(f"{extra or ''} {get('desc')}".split()), get("ref") if re.search(r"[1-9A-Za-z]", get("ref")) else "", balance=bal)
        if above and above[0] is last and not re.search(r"[A-Za-z]", row.desc):  # text centred on its date starts on the line above it
            last.desc, row.desc = above[1], f"{above[2]} {row.desc}".strip()
        above = None
        if "debit" in roles or "credit" in roles:
            out, into = to_paise(get("debit"))[0] or 0, to_paise(get("credit"))[0] or 0
            if not out and not into:
                last = None
                continue
            row.amount = abs(into) - abs(out)
        else:
            amt, hint = to_paise(get("amount"))
            if amt is None:
                last = None
                continue
            side = get("drcr")[:1].upper()
            hint = {"D": "DR", "C": "CR"}.get(side, hint)
            row.amount = abs(amt)
            if hint is None and amt < 0:
                hint = "CR" if card else "DR"
            if hint is None and card:
                hint = "DR"
            row.hint = hint
            if hint:
                row.amount = abs(amt) * (1 if hint == "CR" else -1)
        rows.append(row)
        last = row
    if card and not any(r.hint == "CR" for r in rows):  # this bill has no Cr mark, so only the words tell a payment from a purchase
        for r in rows:
            if PAID.search(r.desc):
                r.amount = abs(r.amount)
    if len(rows) > 1 and rows[0].date > rows[-1].date:
        rows.reverse()
    return rows


def signature(cells):
    return "|".join(re.sub(r"\W", "", str(c).lower()) for c in cells)


SERIAL = re.compile(r"^\s*\d{1,4}\s+(?=\d)")  # a row number before the date
NUM = r"(-?(?:₹|Rs\.?)?\s?[\d,]+(?:\.\d{1,2})?)"
NOT_DATE = r"(?![\d,]*[/-]\d)"  # a heading "Closing Balance" can be followed by the first row's date
ANYDATE = r"(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{1,2}[ /.-]?[A-Za-z]{3,9},?[ /.-]?\d{2,4}|[A-Za-z]{3,9} \d{1,2}, \d{4})"
BANKS = [("Scapia", r"scapia"), ("OneCard", r"one\s?card|bobcard one"), ("HDFC", r"\bhdfc\b"), ("Kotak", r"kotak|\bKKBK0"), ("ICICI", r"icici"),
         ("SBI", r"\bsbi\b|\bsbi\s?card|state bank of india"), ("Axis", r"axis bank"), ("Bank of Baroda", r"bank of baroda|bobcard")]


def _find(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return m[1].strip() if m else None


TOTAL = rf"total\s*(?:amount|payment)?\s*(?:dues?|outstanding)\s*[:,-]*\s*{NUM}"


def _totals(text):
    return [v for m in re.finditer(TOTAL, text, re.I) if (v := to_paise(m[1])[0]) is not None]


def _summary(text):
    """(previous balance, total) from a card summary printed as one row of names and one of amounts, when it adds up:
    previous - credits + purchases + fees = total. Or None."""
    lines = text.splitlines()
    for i, l in enumerate(lines):
        near = lines[max(0, i - 3):i + 7]
        if re.search("previous (?:balance|statement dues)", l, re.I) and re.search("total (?:outstanding|amount due)", " ".join(near), re.I):
            for x in near:
                v = [(-1 if cr else 1) * to_paise(n)[0] for n, cr in re.findall(r"(\d[\d,]*\.\d{2})(\s*CR\b)?", x, re.I)]
                if len(v) == 5 and abs(v[0] - v[1] + v[2] + v[3] - v[4]) < 100:  # the total can be rounded to whole rupees
                    return v[0], v[4]


def _facts(st, doc, kind=None):
    lines = [l.strip() for l in doc.text.splitlines()]
    head = []
    for line in lines[:60]:
        if parse_date(SERIAL.sub("", line))[0] and not re.match(rf"{ANYDATE}\s*(?:to|-|–)\s*{ANYDATE}", line, re.I):
            break
        head.append(line)
    top = "\n".join(head)
    name = doc.name.replace("_", " ").replace("-", " ")
    for bank, pat in BANKS:
        if re.search(pat, top, re.I) or re.search(pat, name, re.I):
            st.bank = bank
            break
    t = doc.text
    about = top + " " + name
    if kind in ("savings", "current"):
        st.kind = kind
    elif kind == "card" or not kind and (re.search(r"(?:minimum|total) amount due|payment due date|credit\s?card statement", about, re.I)
                                         or re.search(r"credit\s?card", about, re.I) and not re.search(r"\bIFSC|\bMICR|account statement|statement of account|savings account|current account", about, re.I)):
        st.kind = "card"
    elif re.search(r"\bcurrent\b", about, re.I):
        st.kind = "current"
    holder = _find(r"^(?:account holder|account name|customer name|name)(?: name)?\s*[:,-]*\s*(.{3,60})$", "\n".join(re.sub(r"\s*:\s*", ": ", l) for l in head)) \
        or next((m[1] for l in head if (m := re.match(r"^((?:m/s|mr|mrs|ms|shri|smt)\b\.?\s*[^:\d]{3,60}?)(?:\s+account\b.*)?$", l, re.I))), None) \
        or _find(r"account number.*\(INR\)\s*-\s*(.{3,60})$", next((l for l in head if "(INR)" in l), "")) \
        or _find(r"^([^:\d\n]{3,60})\nCRN\b", top)  # Kotak: the name has no label, the customer number is below it
    st.holder = (holder or "").strip(" :-")
    number = _find(r"(?:account|card)\s*(?:no|number|#)\.?\s*[:,-]*\s*((?:(?:visa|rupay|mastercard)\s*)?[_\dXx*]+(?:[ -][\dXx*]{2,})*)", top)
    st.last4 = (re.findall(r"\d+$", number or "") or [""])[0][-4:]
    st.opening = to_paise(_find(rf"(?:opening balance|previous balance|balance as on [^:]{{4,14}}|previous statement dues?)\s*(?:\(.*?\))?\s*[:,-]*\s*{NUM}{NOT_DATE}", t))[0]
    st.closing = to_paise(_find(rf"closing balance\s*[:,-]*\s*{NUM}{NOT_DATE}", t))[0]
    m = re.search(rf"{ANYDATE}\s*(?:to|-|–)\s*(?:to\s*)?:?\s*{ANYDATE}", re.sub(r"\bto\s*:\s*", "to ", top, flags=re.I), re.I)
    if m:
        st.start, st.end = parse_date(m[1])[0], parse_date(m[2])[0]
    if st.kind == "card":
        st.total_due = to_paise(_find(TOTAL, t))[0]
        if found := _summary(t):
            st.opening, st.total_due = found
        st.min_due = to_paise(_find(rf"min(?:imum)?\s*(?:amount|payment)?\s*due\s*[:,-]*\s*{NUM}", t) or _find(rf"minimum due\s+due date[\s\S]{{0,40}}?{NUM}\s+{ANYDATE}", t))[0]
        st.due_date = parse_date(_find(rf"due\s*date[\s\S]{{0,40}}?(?<!\d){ANYDATE}", t))[0]
        # The period in the heading comes first: a later page can hold a worked example with its own dates
        st.end = st.end or parse_date(_find(rf"(?:statement|bill)\s*date[\s\S]{{0,40}}?(?<!\d){ANYDATE}", t))[0]


def check(st):
    """Sets status. A statement that does not add up is missing or misreading something."""
    st.problem = ""
    if st.kind == "card":
        if st.opening is None or st.total_due is None:
            st.status, st.problem = "unchecked", "The previous balance or total due was not found, so the total could not be checked."
            return st
        got = st.opening - sum(r.amount for r in st.rows)
        # Many card bills round the total due to whole rupees
        ok = abs(got - st.total_due) < 100
        st.status = "ok" if ok else "mismatch"
        if not ok:
            st.problem = f"The transactions add up to ₹{rupees(got)} due, but the statement says ₹{rupees(st.total_due)}."
        return st
    if st.rows and all(r.balance is not None for r in st.rows):
        bal = st.opening if st.opening is not None else st.rows[0].balance - st.rows[0].amount
        for r in st.rows:
            if bal + r.amount != r.balance:
                st.status = "mismatch"
                st.problem = f"The balance does not add up at {r.date:%d %b %Y}, \"{r.desc[:50]}\": expected ₹{rupees(bal + r.amount)}, statement says ₹{rupees(r.balance)}."
                return st
            bal = r.balance
        if st.closing is not None and bal != st.closing:
            st.status, st.problem = "mismatch", f"The last balance is ₹{rupees(bal)}, but the closing balance is ₹{rupees(st.closing)}. Some transactions may be missing."
            return st
        st.opening = st.opening if st.opening is not None else st.rows[0].balance - st.rows[0].amount
        st.closing, st.status = bal, "ok"
        return st
    if st.opening is not None and st.closing is not None:
        got = st.opening + sum(r.amount for r in st.rows)
        st.status = "ok" if got == st.closing else "mismatch"
        if st.status == "mismatch":
            st.problem = f"The transactions lead to ₹{rupees(got)}, but the closing balance is ₹{rupees(st.closing)}."
        return st
    st.status, st.problem = "unchecked", "No balances were found, so the total could not be checked."
    return st


def _signs(st):
    """One amount column and no Dr/Cr: work out the direction from the balance."""
    bal = st.opening
    for r in st.rows:
        if r.hint is None and r.balance is not None and st.kind != "card" and bal is not None and bal - r.amount == r.balance:
            r.amount = -r.amount
        bal = r.balance
    return st


def _refunds(st, text, gap):
    """A bill can mark a refund only by the reward points it takes back: "-12.50 1,250.00". Used only when that explains the whole `gap`."""
    back = Counter()
    for l in text.splitlines():
        if (m := re.search(r"\s-\d[\d,]*(?:\.\d+)?\s+([\d,]+\.\d{2})$", l.strip())) and (day := parse_date(SERIAL.sub("", l), st.end)[0]):
            back[day, -to_paise(m[1])[0]] += 1
    rows = []
    for r in st.rows:
        if back[r.date, r.amount] > 0:
            back[r.date, r.amount] -= 1
            rows.append(r)
    if rows and abs(gap + 2 * sum(r.amount for r in rows)) < 100:
        for r in rows:
            r.amount = -r.amount


GST_LINE = r"\bGST\s*@\s*\d+(?:\.\d+)?%\s*=\s*([\d,]+\.\d+)"
FEE_LINE = r"\bforex fee\s*=\s*([\d,]+\.\d+)"


def _fees(st, text):
    """The "Forex Fee = 35.00" and "GST @ 18% = 6.30" printed under a purchase go to its row and out of its description."""
    lines, found = [l.strip() for l in text.splitlines()], {}
    for i, l in enumerate(lines):
        if (m := re.search(FEE_LINE + r".*\s([\d,]+\.\d{2})$", l, re.I)) and (day := parse_date(SERIAL.sub("", l), st.end)[0]):
            gst = 0
            for x in lines[i + 1:i + 7]:  # a page can end between the two
                if parse_date(SERIAL.sub("", x), st.end)[0]:
                    break
                if g := re.search(GST_LINE, x, re.I):
                    gst = to_paise(g[1])[0]
                    break
            found.setdefault((day, -to_paise(m[2])[0]), []).append((to_paise(m[1])[0], gst))
    for r in st.rows:
        if (fees := found.get((r.date, r.amount))) and sum(fees[0]) < -r.amount:
            r.markup, r.markup_gst = fees.pop(0)
            r.desc = " ".join(re.sub(f"{FEE_LINE}|{GST_LINE}", " ", r.desc, flags=re.I).split())


def score(st):
    return {"ok": 2, "unchecked": 1, "mismatch": 0}[st.status], len(st.rows)


def read_grid(doc, grid, layouts, kind=None, known=None):
    """One table read as a statement, or None. `known` holds facts the user pointed at, which win over those searched for."""
    st = Statement(doc.name, ocr=doc.ocr)
    _facts(st, doc, kind)
    for k, v in (known or {}).items():
        setattr(st, k, v)
    st.rows = _rows(grid, layouts, st.kind == "card", st.end)
    if not st.rows:
        return None
    if st.kind == "card" and "total_due" not in (known or {}) and st.opening is not None:  # a bill can print "total due" beside other figures too
        got = st.opening - sum(r.amount for r in st.rows)
        st.total_due = next((v for v in _totals(doc.text) if abs(got - v) < 100), st.total_due)
        if st.total_due is not None and abs(got - st.total_due) >= 100:
            _refunds(st, doc.text, got - st.total_due)
    _fees(st, doc.text)
    one_column = any(r.hint is None and r.amount > 0 for r in st.rows) and st.kind != "card"
    if one_column and any(r.balance is not None for r in st.rows):
        _signs(st)
    check(st)
    st.start = st.start or min(r.date for r in st.rows)
    st.end = st.end or max(r.date for r in st.rows)
    return st


NOTHING = re.compile(r"\bno (?:\w+ ){0,2}transactions?(?: (?:\w+ ){0,3}(?:found|available|during|for|in|this|made|done)\b|\W*$)|\bnil transactions?\b", re.I | re.M)


def empty(doc, kind=None, known=None):
    """A statement without transactions."""
    st = Statement(doc.name, ocr=doc.ocr)
    _facts(st, doc, kind)
    for k, v in (known or {}).items():
        setattr(st, k, v)
    return check(st)


def says_empty(doc, st):
    """Whether a file with no readable transactions really has none: it says so, or its table is there and its totals did not move."""
    if any((m := parse_date(SERIAL.sub("", l), date.max))[0] and re.search(r"\d\.\d{2}\b", m[1]) for l in doc.text.splitlines()):
        return False  # something that looks like a transaction was not understood
    return st.status != "mismatch" and bool(NOTHING.search(doc.text) or st.status == "ok" and any(header_roles(r) for g in doc.candidates[:-1] or doc.candidates for r in g))


def parse(doc, layouts=None, kind=None):
    """Best reading of the document, or None when the columns are not recognised. `kind` is the user's word on "bank" or "card"."""
    found = []
    for grid in doc.candidates:
        if not (st := read_grid(doc, grid, layouts or {}, kind)):
            continue
        found.append(st)
        # A running balance that adds up proves a bank account, even if the page advertises credit cards
        if st.kind == "card" and not kind and len(st.rows) > 1 and all(r.balance is not None for r in st.rows):
            bank = read_grid(doc, grid, layouts or {}, "bank")
            if bank.status == "ok":
                found.append(bank)
    return max(found, key=score, default=None)


def parse_deel(doc):
    """Deel transaction export: list of dicts, or None if this is another kind of file."""
    for grid in doc.candidates:
        for i, r in enumerate(grid):
            keys = [re.sub(r"[^a-z]", "", c.lower()) for c in r]
            if {"date", "type", "currency", "amount", "fee"} <= set(keys):
                out = []
                for row in grid[i + 1:]:
                    d = dict(zip(keys, row))
                    day = parse_date(d.get("date"))[0]
                    amt, fee = to_paise(d.get("amount"))[0], to_paise(d.get("fee"))[0] or 0
                    if day and amt is not None:
                        net = to_paise(d.get("net"))[0]
                        out.append({"date": day, "type": d["type"].lower(), "descr": d.get("description", ""), "cur": d["currency"].upper(),
                                    "amount": amt, "fee": fee, "net": net if net is not None else amt + (fee if amt < 0 else -fee)})
                return out
    return None


def is_investment(doc):
    return bool(re.search(r"consolidated account statement|\bfolio\b|\bisin\b|\bavg\.? cost\b|\bNAV\b", doc.text[:3000], re.I))


def foreign(desc):
    m = FX_RE.search(desc)
    if not m:
        return None, None
    cur, num = (m[1], m[2]) if m[1] else (m[4], m[3])
    return cur, to_paise(num)[0]
