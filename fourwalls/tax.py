"""Income tax estimates, one taxpayer at a time: a person (with their businesses) or an HUF. All amounts are in paise."""
import json
import re
from datetime import date

from . import invest, ledger, reports

LAKH, CRORE = 100_000_00, 10_000_000_00

# One entry per tax year. Read from incometaxindia.gov.in on 28 December 2026: the Income-tax Act, 2025 as amended by the Finance Act, 2026.
# The rates are per thousand. The standard deduction (section 19), 4% cess and the 25% surcharge cap of the new regime come from extracts and guides on the same site.
RULES = {"2026": {
    "new": [(4 * LAKH, 0), (8 * LAKH, 50), (12 * LAKH, 100), (16 * LAKH, 150), (20 * LAKH, 200), (24 * LAKH, 250), (None, 300)],  # section 202
    "old": {"": [(250_000_00, 0), (5 * LAKH, 50), (10 * LAKH, 200), (None, 300)], "60": [(3 * LAKH, 0), (5 * LAKH, 50), (10 * LAKH, 200), (None, 300)],
            "80": [(5 * LAKH, 0), (10 * LAKH, 200), (None, 300)]},  # Finance Act 2026, First Schedule, Part I-B
    "rebate": {"new": (12 * LAKH, 60_000_00), "old": (5 * LAKH, 12_500_00)},  # section 156
    "standard": {"new": 75_000_00, "old": 50_000_00},  # section 19
    "st": 200, "lt": 125, "lt_free": 125_000_00,  # sections 196, 197 and 198
    "surcharge": [(50 * LAKH, 100), (CRORE, 150), (2 * CRORE, 250), (5 * CRORE, 370)], "top": {"new": 250, "old": 370}, "gains_top": 150,
    "cess": 40, "minimum": 10_000_00,
    "limits": (50 * LAKH, 75 * LAKH), "presumed": 500,  # section 58
    "debt_from": "2023-04-01",  # section 76
    "sections": "Sections 36, 58, 62, 76, 111, 156, 196, 197, 198, 202, 404, 408, 424 and 425 of the Income-tax Act, 2025, and the First Schedule of the Finance Act, 2026", "checked": "2026-12-28",
}}
DUE = [("06-15", 150, 120, 30), ("09-15", 450, 360, 30), ("12-15", 750, 750, 30), ("03-15", 1000, 1000, 10)]  # sections 408 and 425: due, no interest from, interest

ITEMS = {"receipts": "Business income not in a statement", "costs": "Business cost not in a statement, such as depreciation", "income": "Other taxable income",
         "st": "Short-term gain on shares or equity funds", "lt": "Long-term gain on shares or equity funds", "lt_other": "Long-term gain on gold, property or other assets",
         "st_other": "Other short-term gain", "loss_short": "Short-term loss from earlier years", "loss_long": "Long-term loss from earlier years",
         "credit": "TDS or TCS taken from you, except on salary", "advance": "Advance tax paid from another account", "deduction": "Old regime deduction, such as 80C or 80D"}
GAINS = ("st_other", "st", "lt_other", "lt")  # highest tax first, which is also the order losses are used in
DEBT = r"\b(DEBT|LIQUID|GILT|BONDS?|OVERNIGHT|MONEY MARKET|DURATION|CREDIT RISK|BANKING (AND|&) PSU|FLOAT(ER|ING)|FIXED (MATURITY|TERM)|INCOME FUND|TREASURY)\b"


def _part(amount, rate):
    return (amount * rate + 500) // 1000


# ---------- the law ----------

def _tax(R, person, regime, age, i):
    """Tax and surcharge before cess. i: normal (it includes dividend), dividend, st, lt, lt_other."""
    slabs = R["new"] if regime == "new" else R["old"][age if person else ""]
    total = i["normal"] + i["st"] + i["lt"] + i["lt_other"]
    spare, left = max(0, slabs[0][0] - i["normal"]), {}
    for k in ("st", "lt_other", "lt"):  # unused tax-free income reduces the gains of a resident
        used = min(spare, i[k])
        left[k], spare = i[k] - used, spare - used
    slab, low = 0, 0
    for top, rate in slabs:
        slab += _part(max(0, min(i["normal"], top or i["normal"]) - low), rate)
        low = top or low
    st, other, lt = _part(left["st"], R["st"]), _part(left["lt_other"], R["lt"]), _part(max(0, left["lt"] - R["lt_free"]), R["lt"])
    tax, rebate = slab + st + other + lt, 0
    limit, most = R["rebate"][regime]
    if person and total <= limit:
        rebate = min(most, slab if regime == "new" else slab + st + other)
    elif person and regime == "new":  # just above the limit, tax is no more than the income above it
        rebate = min(slab, max(0, tax - (total - limit)))
    tax -= rebate

    plain, rate = i["normal"] - i["dividend"], 0
    for above, r in R["surcharge"]:
        if (plain if above >= 2 * CRORE else total) > above:
            rate = min(r, R["top"][regime])
    capped = st + other + lt + (slab * i["dividend"] // i["normal"] if i["normal"] else 0)
    extra = _part(tax - capped, rate) + _part(capped, min(rate, R["gains_top"])) if rate else 0
    if rate:  # marginal relief: crossing a limit never costs more than the income above it
        at = max(a for a, _ in R["surcharge"] if a < total)
        cut, less = total - at, dict(i)
        over = cut
        for k in ("plain", "dividend", "st", "lt_other", "lt"):
            n = min(over, plain if k == "plain" else less[k])
            over -= n
            if k != "plain":
                less[k] -= n
            if k in ("plain", "dividend"):
                less["normal"] -= n
        at_limit = _tax(R, person, regime, age, less)
        extra = max(0, min(extra, at_limit["tax"] + at_limit["surcharge"] + cut - tax))
    return {"total": total, "slab": slab, "gains_tax": st + other + lt, "rebate": rebate, "tax": tax, "surcharge": extra}


def liability(fy, person=True, regime="new", age="", **income):
    R, i = RULES[fy], {**dict.fromkeys(("normal", "dividend", "st", "lt", "lt_other"), 0), **income}
    r = _tax(R, person, regime, age, i)
    r["cess"] = _part(r["tax"] + r["surcharge"], R["cess"])
    r["payable"] = (r["tax"] + r["surcharge"] + r["cess"] + 50) // 100 * 100
    return r


def set_off(g, short=0, long=0):
    """Capital losses. A short-term loss reduces any gain, a long-term loss only long-term gains. Returns (gains, short left, long left)."""
    g = dict(g)
    for k in GAINS:
        if g[k] < 0:
            if k.startswith("lt"):
                long -= g[k]
            else:
                short -= g[k]
            g[k] = 0
    for k in ("lt_other", "lt"):  # long-term losses first, because they have fewer uses
        n = min(long, g[k])
        g[k], long = g[k] - n, long - n
    for k in GAINS:
        n = min(short, g[k])
        g[k], short = g[k] - n, short - n
    return g, short, long


# ---------- what the books say ----------

def profile(c, who, fy):
    r = c.execute("SELECT value FROM settings WHERE key=?", (f"tax-{who}-{fy}",)).fetchone()
    p = {"regime": "new", "method": "actual", "profession": False, "age": "", "compare_old": False, "gross": None, "tds": 0, "more_receipts": None, "more_costs": None, "pay_to": "", **(json.loads(r[0]) if r else {})}
    if p["pay_to"] and p["pay_to"] not in {str(o["id"]) for o in taxpayers(c) if o["kind"] == "person"}:
        p["pay_to"] = ""  # that person was merged into another name; the pay must not disappear
    return p


def save_profile(c, who, fy, values):
    c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (f"tax-{who}-{fy}", json.dumps({**profile(c, who, fy), **values})))
    c.commit()


def items(c, who, fy):
    return c.execute("SELECT i.* FROM tax_items i JOIN entities e ON e.id=i.entity_id WHERE i.fy=? AND COALESCE(e.merged_into,e.id)=? ORDER BY i.date DESC, i.id DESC", (fy, who)).fetchall()


def taxpayers(c):
    return [o for o in ledger.owners(c) if o["kind"] != "business"]


def _book(c, who, fy, today):
    """This year's transactions, and which full months they cover."""
    start, end = f"{fy}-04-01", f"{int(fy) + 1}-03-31"
    rows = c.execute("SELECT * FROM v WHERE root=? AND date BETWEEN ? AND ?", (who, start, end)).fetchall()
    first, last = c.execute("SELECT MIN(MAX(s.start,?)), MAX(s.end) FROM statements s JOIN accounts a ON a.id=s.account_id JOIN entities e ON e.id=a.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) "
                            "WHERE COALESCE(o.parent,o.id)=? AND a.type IN('savings','current') AND s.start IS NOT NULL AND s.end>=? AND s.start<=?", (start, who, start, end)).fetchone()
    year = [f"{fy}-{m:02}" for m in range(4, 13)] + [f"{int(fy) + 1}-{m:02}" for m in range(1, 4)]
    last = min(last, today.isoformat()) if last else ""
    full = [m for m in year if first and m >= first[:7] and reports.month_range(m)[1] <= last]
    return {"rows": rows, "recent": full[-3:], "left": year[year.index(full[-1]) + 1:] if full else [], "before": [m for m in year if first and m < first[:7]], "none": not first}


def _flow(book, test, more=None):
    """(so far, expected in the rest of the year from the average of the last three full months, or the user's own figure)"""
    got = [(r["date"][:7], v) for r in book["rows"] if (v := test(r))]
    so_far = sum(v for _, v in got)
    if more is not None:
        return so_far, more
    if not book["left"]:
        return so_far, 0
    usual = sum(v for m, v in got if m in book["recent"]) * len(book["left"]) // len(book["recent"])
    return so_far, max(0, usual - sum(v for m, v in got if m in book["left"]))


def _cost(r):
    """The part of a bank or card payment that is a confirmed business cost. TDS sent to the government completes the gross salary it was taken from."""
    if r["acct_type"] == "cash":
        return 0
    if r["category"] == "TDS" and r["kind"] == "tax" and r["amount"] < 0 and (r["owner_kind"] == "business" or r["biz_pct"] and r["biz_ok"]):
        return -r["amount"]
    return round(-r["amount"] * r["biz_pct"] / 100) if r["biz_ok"] and r["kind"] in ("expense", "charge", "refund") else 0


def _bucket(s):
    """Which rate a sale falls under. shortcut: a fund counts as equity unless its name says debt; a hybrid fund may need its own entry."""
    if s["term"] == "day":
        return "day"
    if s["asset"] == "mf" and re.search(invest.METAL_FUND, s["name"].upper()):
        return "lt_other" if s["term"] == "long" else "st_other"
    if s["asset"] in ("stock", "mf") and not (s["asset"] == "mf" and re.search(DEBT, s["name"].upper())):
        return "lt" if s["term"] == "long" else "st"
    if s["asset"] == "mf":
        old = s["bought"] < "2023-04-01" and date.fromisoformat(s["date"]) > invest._later(date.fromisoformat(s["bought"]), 24)
        return "lt_other" if old else "st_other"
    return "lt_other" if s["term"] == "long" else "st_other"


def facts(c, who, fy, today=None):
    """Everything known about one taxpayer's year, before choosing a method or regime."""
    today = today or date.today()
    o = next((x for x in taxpayers(c) if x["id"] == who), None)
    if not o or fy not in RULES:
        raise ValueError("Fourwalls has no tax rules for that choice.")
    start, end = f"{fy}-04-01", f"{int(fy) + 1}-03-31"
    p, book, own = profile(c, who, fy), _book(c, who, fy, today), items(c, who, fy)
    add = lambda k: sum(i["amount"] for i in own if i["kind"] == k)
    income = lambda cat: lambda r: r["amount"] if r["kind"] == "income" and r["category"] == cat else 0
    f = {"who": who, "name": o["name"], "person": o["kind"] == "person", "fy": fy, "today": today.isoformat(), "p": p, "items": own, "book": book, "R": RULES[fy], "warn": [], "stop": []}

    # The bank gets what is left after Deel's fee, but the income is the full amount
    fees = {r["id"]: round((r["gross"] - r["fx_amt"]) * r["rate"]) for r in reports.remittances(c) if r["root"] == who and r["rate"]}
    sales_of = income("Business income")
    receipts, more = _flow(book, lambda r: sales_of(r) and r["amount"] + fees.get(r["id"], 0), p["more_receipts"])
    f["receipts"] = (receipts + add("receipts"), more)
    cash = sum(r["amount"] for r in book["rows"] if r["acct_type"] == "cash" and sales_of(r))
    costs, more = _flow(book, lambda r: _cost(r) + (fees.get(r["id"], 0) if sales_of(r) else 0), p["more_costs"])
    f["costs"] = (costs + reports.cash_tax(c, start, end, who)[0] + add("costs"), more)
    whole = sum(f["receipts"])
    f["presumptive"] = f["person"] and whole > 0 and (whole <= f["R"]["limits"][0] or whole <= f["R"]["limits"][1] and cash * 20 <= whole)
    f["business"] = whole > 0 or sum(f["costs"]) > 0

    f["interest"], f["other"] = _flow(book, income("Interest")), _flow(book, income("Other income"))
    f["other"] = (f["other"][0] + add("income"), f["other"][1])
    f["pay"] = (0, 0)
    for h in taxpayers(c):  # salary credited to an HUF belongs to whoever did the work
        if h["kind"] == "huf" and (to := profile(c, h["id"], fy)["pay_to"]) and (int(to) == who) or h["id"] == who and h["kind"] == "huf" and not p["pay_to"]:
            f["pay"] = tuple(a + b for a, b in zip(f["pay"], _flow(book if h["id"] == who else _book(c, h["id"], fy, today), income("Salary"))))
    f["dividends"] = [(r["date"], r["amount"]) for r in book["rows"] if income("Dividend")(r)]
    f["gifts"] = [r for r in book["rows"] if income("Gift")(r)]
    f["sales"] = [s for s in invest.gains(c)[0] if s["root"] == who and start <= s["date"] <= end]
    salary = sum(r["amount"] for r in book["rows"] if income("Salary")(r)) if f["person"] else 0
    f["salary"] = p["gross"] or 0

    payments = c.execute("SELECT * FROM v WHERE root=? AND category='Income tax' AND kind='tax' AND amount<0 AND CASE tax_fy WHEN '' THEN date BETWEEN ? AND ? ELSE tax_fy=? END ORDER BY date, id", (who, start, end, fy)).fetchall()
    f["payments"] = payments
    f["paid"] = [(r["date"], -r["amount"] - r["tax_fee"]) for r in payments if r["include_tax"] == 1] + [(i["date"], i["amount"]) for i in own if i["kind"] == "advance"]
    f["tds_paid"] = sum(_cost(r) for r in book["rows"] if r["category"] == "TDS" and r["kind"] == "tax")  # for employees: a business cost, not this person's tax
    f["credit"] = (p["tds"] if f["person"] else 0) + add("credit") - sum(r["amount"] for r in book["rows"] if r["category"] == "TCS" and r["kind"] == "tax")

    if salary and p["gross"] is None:
        f["stop"].append(("Enter the yearly salary before tax, and the tax already taken from it (TDS). The bank shows only what is left after tax.", "#details"))
    if n := sum(s["gain"] is None for s in f["sales"]):
        f["stop"].append((f"{n} sale{'s have' if n > 1 else ' has'} no purchase price. Import the older tradebooks or fund statements.", "/investments"))
    if any(not r["include_tax"] for r in payments):
        f["stop"].append(("Say below which income tax payments are advance tax for this year.", "#paid"))
    if book["none"]:
        f["warn"].append(("No bank statements for this year yet.", "/import"))
    elif book["before"]:
        f["warn"].append((f"Nothing is imported for {len(book['before'])} month{'s' if len(book['before']) > 1 else ''} at the start of the year, so income from then is missing.", "/import"))
    if book["left"] == [] and not book["none"] and not book["recent"]:
        f["warn"].append(("There is no full month of statements yet, so the rest of the year is not estimated.", "/import"))
    if open_ := -sum(r["amount"] * r["biz_pct"] // 100 for r in book["rows"] if r["biz_pct"] and not r["biz_ok"] and r["amount"] < 0 and r["kind"] in ("expense", "charge") and r["acct_type"] != "cash"):
        f["warn"].append((f"₹{reports.rupees(open_)} of possible business costs are waiting for you to confirm, and are not counted.", "/business"))
    if o["kind"] == "huf" and any(income("Salary")(r) for r in book["rows"]):
        f["warn"].append(("This HUF receives \"salary\". Pay for a member's own work is normally that member's income. Choose below who it belongs to, after asking your CA.", "#details"))
    if p["method"] == "presumptive" and not f["presumptive"]:
        f["warn"].append(("The 50% method is not available: it is only for people, with receipts up to ₹\u206050 lakh, or ₹\u206075 lakh when at most 5% is cash. Actual profit is used.", "#details"))
    return f


def result(f, method, regime, upto="9999"):
    """The year's tax. `upto` leaves out gains and dividends after that day, because advance tax on them is not due before they happen."""
    R = f["R"]
    profit = _part(sum(f["receipts"]), R["presumed"]) if method == "presumptive" else sum(f["receipts"]) - sum(f["costs"])
    dividend = sum(a for d, a in f["dividends"] if d <= upto)
    g = dict.fromkeys((*GAINS, "day"), 0)
    for s in f["sales"]:
        if s["date"] <= upto:
            g[_bucket(s)] += s["gain"] or 0
    old = {"loss_short": 0, "loss_long": 0}
    deduct = 0
    for i in f["items"]:
        if i["kind"] in g and i["date"] <= upto:
            g[i["kind"]] += i["amount"]
        elif i["kind"] in old:
            old[i["kind"]] += i["amount"]
        elif i["kind"] == "deduction" and regime == "old":
            deduct += i["amount"]
    day = max(0, g.pop("day"))  # a same-day loss can only reduce same-day profits
    gains, short, long = set_off(g, old["loss_short"], old["loss_long"])
    salary = max(0, f["salary"] - R["standard"][regime])
    rest = profit + day + sum(f["interest"]) + sum(f["other"]) + sum(f["pay"]) + dividend
    # shortcut: a business loss reduces other income here but not capital gains, and is not carried forward
    normal = max(0, salary + max(0, rest) + gains["st_other"] - deduct)
    r = liability(f["fy"], f["person"], regime, f["p"]["age"], normal=normal, dividend=min(dividend, normal), st=gains["st"], lt=gains["lt"], lt_other=gains["lt_other"])
    return {**r, "method": method, "regime": regime, "profit": profit, "day": day, "salary": salary, "dividend": dividend, "gains": gains, "losses": (short, long), "deduct": deduct,
            "net": max(0, r["payable"] - f["credit"])}


def chosen(f):
    return ("presumptive" if f["p"]["method"] == "presumptive" and f["p"]["profession"] and f["presumptive"] else "actual"), f["p"]["regime"]


def instalments(f):
    """[{date, due, paid, short, interest}] with running totals, or [] when no advance tax is needed."""
    R, (method, regime) = f["R"], chosen(f)
    if result(f, method, regime)["net"] < R["minimum"] or f["person"] and f["p"]["age"] and not f["business"]:
        return []
    out = []
    for day, share, safe, rate in DUE[3:] if method == "presumptive" else DUE:
        d = f"{int(f['fy']) + (day < '04')}-{day}"
        net = result(f, method, regime, d)["net"]
        paid, due = sum(a for on, a in f["paid"] if on <= d), _part(net, share)
        short = max(0, due - paid)
        out.append({"date": d, "due": due, "paid": paid, "short": short, "interest": _part(short, rate) if d < f["today"] and paid < _part(net, safe) else 0})
    return out


def view(c, who, fy, today=None):
    f = facts(c, who, fy, today)
    method, regime = chosen(f)
    ways = [result(f, m, r) for r in (["new", "old"] if f["p"]["compare_old"] or regime == "old" else ["new"]) for m in (["actual", "presumptive"] if f["presumptive"] else ["actual"])]
    f["ways"], f["now"], f["dates"] = ways, next(w for w in ways if (w["method"], w["regime"]) == (method, regime)), instalments(f)
    f["next"] = next((d for d in f["dates"] if d["date"] >= f["today"]), None)
    f["bank"] = sum(reports.balance(c, a, f["today"]) or 0 for a in reports.accounts(c) if a["type"] in ("savings", "current") and who in (a["owner"], a["root"]))
    return f


def tax_free_left(c, f):
    """How much of the year's tax-free long-term gain is unused, and which holdings have such a gain now. Information, not advice.
    shortcut: uses the price in the newest holdings file, not today's."""
    out, skipped, (_, lots) = [], [], invest.gains(c)
    for h in invest.holdings(c):
        if h["root"] != f["who"] or h["asset"] not in ("stock", "mf") or not h["value"]:
            continue
        cas = h["kind"] == "cas"
        lot = next((x for x in lots.values() if x["owner"] == h["owner"] and (x["kind"] == "cas") == cas and (not cas or x["folio"] == h["folio"])
                    and (x["isin"] == h["isin"] if x["isin"] and h["isin"] else x["name"].upper() == h["name"].upper())), None)
        if not lot or lot["qty"] != h["qty"] or lot["cost"] is None:
            skipped.append(h["name"])
            continue
        gain = 0
        for p in lot["parts"]:
            day = date.fromisoformat(f["today"])
            term = "long" if day > invest._later(date.fromisoformat(p["date"]), 12) else "short"
            if _bucket({"term": term, "asset": h["asset"], "name": h["name"], "bought": p["date"], "date": f["today"]}) == "lt":
                gain += h["value"] * p["qty"] // h["qty"] - p["cost"]
        if gain > 0:
            out.append({"name": h["name"], "owner_name": h["owner_name"], "gain": gain, "as_of": h["as_of"]})
    return {"left": max(0, f["R"]["lt_free"] - f["now"]["gains"]["lt"]), "holdings": sorted(out, key=lambda x: -x["gain"]), "skipped": skipped}


def due_on(c, day, today):
    """[(name, amount)] still to pay for the instalment on `day`. Empty when there are no rules for that year."""
    fy = reports.fy_start(day)[:4]
    if fy not in RULES:
        return []
    found = [(f["name"], next((d["short"] for d in instalments(f) if d["date"] == day.isoformat()), 0)) for o in taxpayers(c) for f in [facts(c, o["id"], fy, today)] if not f["stop"]]
    return [x for x in found if x[1]]
