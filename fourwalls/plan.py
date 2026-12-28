"""Looking ahead: recurring payments, unusual payments, budgets and goals. Amounts are paise."""
from datetime import date, timedelta
from statistics import median

from . import reports
from .invest import _later, words
from .parse import rupees

EVERY = [("Monthly", 1, 25, 36), ("Quarterly", 3, 85, 97), ("Yearly", 12, 350, 380)]
STEADY = ("Subscriptions", "Rent", "Insurance", "Loan / EMI", "Education", "Salaries paid", "Utilities")
RECENT = 90  # days: older surprises are history, not alerts
ALL = "All spending"


def _payments(c):
    """Payments from statements, oldest first. Bank messages wait for their statement, so that nothing is flagged twice."""
    return c.execute("SELECT * FROM v WHERE kind='expense' AND amount<0 AND acct_type<>'cash' AND msg_id IS NULL ORDER BY date, id").fetchall()


def _groups(rows):
    out = {}
    for t in rows:
        if w := words(t["descr"]):
            out.setdefault((t["account_id"], w), []).append(t)
    return out


def _price(t):
    return (t["fx_cur"], abs(t["fx_amt"])) if t["fx_cur"] and t["fx_amt"] else ("", -t["amount"])


def _regular(ts):
    """(name, months) if the payments come at even gaps. One skipped month is allowed, because a statement may be missing."""
    gaps = [(date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days for a, b in zip(ts, ts[1:])]
    if len(ts) < (2 if ts[-1]["category"] in STEADY or len({_price(t) for t in ts}) == 1 else 3):
        return None
    for name, months, low, high in EVERY:
        if any(low <= g <= high for g in gaps) and all(low <= g <= high or months == 1 and 56 <= g <= 66 for g in gaps):
            return name, months
    return None


def _rise(ts):
    """The latest increase of a price that had been steady. A bill that changes every month is not a price rise."""
    p = [_price(t) for t in ts]
    for i in range(len(p) - 1, 0, -1):
        if p[i] != p[i - 1]:
            steady = i >= 2 and p[i - 2] == p[i - 1] or i == 1 and ts[i]["category"] in STEADY and ts[i]["category"] != "Utilities"
            return {"from": p[i - 1], "to": p[i], "date": ts[i]["date"], "tx": ts[i]["id"]} if steady and p[i][0] == p[i - 1][0] and p[i][1] > p[i - 1][1] else None
    return None


def recurring(c, today=None):
    """Rent, subscriptions, premiums, salaries and other payments that repeat, with the next date and any price rise."""
    today, out = today or date.today(), []
    for ts in _groups(_payments(c)).values():
        found = [(ts, _regular(ts))]
        if not found[0][1]:  # two plans from one company: tell them apart by price
            prices = {}
            for t in ts:
                prices.setdefault(_price(t), []).append(t)
            found = [(x, _regular(x)) for x in prices.values()] if len(prices) > 1 else []
        for x, every in found:
            if not every:
                continue
            last, (name, months), rise = x[-1], every, _rise(x)
            # A bill that varies counts at its usual size, a fixed price at its newest
            usual = -last["amount"] if rise or last["amount"] == x[-2]["amount"] else median(-t["amount"] for t in x[-3:])
            due = _later(date.fromisoformat(last["date"]), months)
            # It counts as stopped only when a statement covers the days it should have been in
            covered = c.execute("SELECT 1 FROM statements WHERE account_id=? AND start<=? AND end>=?", (last["account_id"], due.isoformat(), (due + timedelta(days=7)).isoformat())).fetchone()
            out.append({"name": last["descr"], "tx": last["id"], "account": f"{last['bank']} {last['last4']}", "owner_name": last["owner_name"], "category": last["category"], "every": name, "amount": -last["amount"],
                        "monthly": round(usual / months), "last": last["date"], "next": due.isoformat(), "count": len(x), "stopped": bool(covered), "late": not covered and due < today, "rise": rise})
    return sorted(out, key=lambda r: (r["stopped"], -r["monthly"]))


def show_price(p):
    return f"{p[0]} {p[1] / 100:,.2f}" if p[0] else "₹" + rupees(p[1])


def surprises(c, today=None):
    """[(key, title, detail, tx id)] for price rises, possible double charges and unusually large payments in the last 90 days."""
    today, out = today or date.today(), []
    since = (today - timedelta(days=RECENT)).isoformat()
    rows = _payments(c)
    if not rows or rows[-1]["date"] < since:
        return out
    regular = recurring(c, today)
    for r in regular:
        if r["rise"] and r["rise"]["date"] >= since:
            u = r["rise"]
            out.append((f"rise-{u['tx']}", f"{r['name']} went up to {show_price(u['to'])}", f"It was {show_price(u['from'])} before. {r['every']}, from {r['account']}.", u["tx"]))
    groups = _groups(rows)
    for ts in groups.values():
        for a, b in zip(ts, ts[1:]):
            if b["date"] >= since and a["amount"] == b["amount"] and -b["amount"] >= 500_00 and (date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days <= 1 \
                    and not c.execute("SELECT 1 FROM v WHERE account_id=? AND amount=? AND date BETWEEN ? AND ?", (b["account_id"], -b["amount"], a["date"], (date.fromisoformat(b["date"]) + timedelta(days=60)).isoformat())).fetchone():
                out.append((f"twice-{b['id']}", f"₹{rupees(-b['amount'])} may have been charged twice", f"{b['descr']} on {reports._day(a['date'])} and {reports._day(b['date'])}, from {b['bank']} {b['last4']}.", b["id"]))
    told = {tx for *_, tx in out}
    payee, category = {}, {}
    for ts in groups.values():
        for i, t in enumerate(ts):
            payee[t["id"]] = [-x["amount"] for x in ts[:i]]
    for t in rows:
        before, same, paid = category.setdefault((t["root"], t["category"]), []), payee.get(t["id"], []), -t["amount"]
        if t["date"] >= since and t["id"] not in told:
            if len(same) >= 3 and paid > 3 * median(same) and paid - median(same) >= 2_000_00:
                out.append((f"large-{t['id']}", f"₹{rupees(paid)} is far more than usual", f"{t['descr']} on {reports._day(t['date'])}. You normally pay about ₹{rupees(round(median(same)))}.", t["id"]))
            elif len(same) < 3 and len(before) >= 8 and paid >= 10_000_00 and paid > max(before) and paid > 5 * median(before):
                out.append((f"large-{t['id']}", f"₹{rupees(paid)} is your largest payment for {t['category']}", f"{t['descr']} on {reports._day(t['date'])}. A usual one is about ₹{rupees(round(median(before)))}.", t["id"]))
        before.append(paid)
    return out


# ---------- budgets and goals ----------

def _before(month, n):
    y, m = map(int, month.split("-"))
    y, m = divmod(y * 12 + m - 1 - n, 12)
    return f"{y}-{m + 1:02}"


def budgets(c, month):
    """Each monthly limit with what was spent of it and the average of up to three earlier months. Business costs are left out."""
    first = (c.execute("SELECT MIN(date) FROM v").fetchone()[0] or "9999")[:7]
    past = [m for m in (_before(month, n) for n in (1, 2, 3)) if m >= first]
    out = []
    for b in c.execute("SELECT b.*, COALESCE(e.merged_into,e.id) AS owner, o.name AS owner_name FROM budgets b LEFT JOIN entities e ON e.id=b.entity_id LEFT JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) ORDER BY b.entity_id, b.category<>?, b.category", (ALL,)).fetchall():
        def spent(start, end):
            return sum(v for k, v in reports.spending(c, start, end, "month", b["owner"], None, "personal")[1] if b["category"] in (k, ALL))
        now = spent(*reports.month_range(month))
        out.append({**dict(b), "spent": now, "left": b["amount"] - now, "pct": round(100 * now / b["amount"]),
                    "usual": round(spent(reports.month_range(past[-1])[0], reports.month_range(past[0])[1]) / len(past)) if past else None})
    return out


def over_budget(c, today=None):
    """[(key, title, detail)] for this month and the last one, because a statement often arrives after the month ends."""
    this = (today or date.today()).isoformat()[:7]
    return [(f"budget-{b['id']}-{m}-{b['amount']}", f"{b['category']} is over budget by ₹{rupees(-b['left'])}", f"{b['owner_name'] or 'All family'}: ₹{rupees(b['spent'])} spent of ₹{rupees(b['amount'])} in {date.fromisoformat(m + '-01'):%B %Y}.")
            for m in (this, _before(this, 1)) for b in budgets(c, m) if b["left"] < 0]


def goals(c, today=None):
    today, out = today or date.today(), []
    for g in c.execute("SELECT * FROM goals ORDER BY by_date, id"):
        by, left = date.fromisoformat(g["by_date"]), max(0, g["target"] - g["saved"])
        months = max(1, (by.year - today.year) * 12 + by.month - today.month)
        out.append({**dict(g), "left": left, "months": months, "monthly": -(-left // months), "late": bool(left) and by < today, "pct": min(100, 100 * g["saved"] // g["target"])})
    return out


def usual_left(c, today=None):
    """What the family had left over in an average month, from the last three full months with any income. None if there are none."""
    this = (today or date.today()).isoformat()[:7]
    got = [f["left"] for f in reports.cashflow(c, [_before(this, n) for n in (1, 2, 3)]) if f["income"]]
    return round(sum(got) / len(got)) if got else None
