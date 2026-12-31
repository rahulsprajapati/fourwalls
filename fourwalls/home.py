"""The Home page: the last finished month in plain words, what is due soon, and what to do next."""
from datetime import date, timedelta

from . import costs, loans, plan, reports, suggest, tax
from .parse import rupees

SOON, TAX_SOON = 14, 30  # days


def story(c, today=None):
    """The newest finished month beside a usual one. None before the first statement."""
    u, last = plan.usual(c, today=today), c.execute("SELECT MAX(date) FROM v").fetchone()[0]
    if not last:
        return None
    month = u["months"][-1] if u else last[:7]
    s = reports.summary(c, *reports.month_range(month))
    out = {"month": month, "finished": bool(u), "s": s, "other": s["business"] + s["tax"] + s["invested"], "complete": not any(month in a["gaps"] for a in reports.missing(c, today)),
           "cats": [x for x in reports.spending(c, *reports.month_range(month), "month", part="personal")[1] if x[1] > 0][:5], "more": None}
    if u and len(u["months"]) >= 3:
        more = s["left"] - u["left"]
        out["more"] = more if abs(more) >= max(abs(u["left"]) // 20, 500_00) else 0  # a small difference is not news
    return out


def soon(c, today=None):
    """[(date, name, detail, paise or None, bill id or None)] for unpaid card bills, advance tax and regular payments, the soonest first."""
    today = today or date.today()
    out = [(d["due_date"], f"{d['bank']} card {d['last4']}", d["owner_name"], d["total_due"], d["id"]) for d in reports.dues(c, today) if not d["paid"]]
    for d in (date(y, m, 15) for y in (today.year, today.year + 1) for m in (3, 6, 9, 12)):
        if 0 <= (d - today).days <= TAX_SOON:
            out += [(d.isoformat(), "Advance tax", f"{name}, an estimate", p, None) for name, p in tax.due_on(c, d, today)]
    until = (today + timedelta(days=SOON)).isoformat()
    out += [(r["next"], _name(r["name"]), r["account"], r["amount"], None) for r in plan.recurring(c, today) if not r["stopped"] and today.isoformat() <= r["next"] <= until]
    return sorted(out, key=lambda x: x[0])


def _name(descr):
    return " ".join(suggest.words(descr)).title() or descr


def todo(c, today=None):
    """Everything waiting for the user, the most useful first. Only an item with a key can be dismissed."""
    found = [dict(i) for i in reports.attention(c)]
    add = lambda title, detail, link, do: found.append({"key": "", "title": title, "detail": detail, "link": link, "do": do})
    stale = reports.closed(c)
    gaps = [a for a in reports.missing(c, today) if a["id"] not in stale]
    if gaps:
        n = sum(len(a["gaps"]) for a in gaps)
        add(f"Add {n} missing {'statement' if n == 1 else 'statements'}", "Without them, income or spending looks too low. Missing: " + "; ".join(f"{a['bank']} {a['last4']} ({', '.join(map(_month, a['gaps'][:3]))}{' and more' if len(a['gaps']) > 3 else ''})" for a in gaps[:3]) + (" and others." if len(gaps) > 3 else "."), "/import", "Add statements")
    for g in loans.view(c)["found"][:3]:
        add(f"Is {_name(g['name'])} a loan?", f"₹{rupees(g['total'])} in {g['n']} {'payment' if g['n'] == 1 else 'payments'}. Say what it is for, so it is counted the right way.", "/loans", "Answer")
    if left := suggest.unsorted(c):
        n = len(left)
        add(f"Sort payments to {n} {'payee' if n == 1 else 'payees'}", f"₹{rupees(sum(g['total'] for g in left))} is under Other, so you cannot see what it was for. Fourwalls can suggest answers.", "/suggestions", "Sort them")
    waiting = c.execute(f"SELECT -SUM({reports.BIZ}) FROM v WHERE biz_pct>0 AND biz_ok=0 AND msg_id IS NULL AND amount<0 AND acct_type<>'cash' AND kind IN('expense','charge') AND {costs.WHO}").fetchone()[0]
    if waiting:
        add("Confirm your work expenses", f"₹{rupees(waiting)} may have been for work. What you confirm can lower your tax.", "/business", "Check them")
    return sorted(found, key=lambda i: i["key"].startswith("statement-"))  # unchecked statements last: there can be many


def _month(m):
    return date.fromisoformat(m + "-01").strftime("%b %Y")
