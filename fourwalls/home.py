"""The Home page: the last finished month in plain words, what is due soon, and what to do next."""
import re
from datetime import date, timedelta

from . import costs, ledger, loans, plan, reports, suggest, tax
from .parse import rupees

SOON, TAX_SOON = 14, 30  # days
ASKED = 3  # questions of one kind at a time
WORK = [("100", "Yes, all of it"), ("50", "Half"), ("25", "A quarter"), ("0", "No, personal")]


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
    out += [(r["next"], suggest.clear(r["name"]), r["account"], r["amount"], None) for r in plan.recurring(c, today) if not r["stopped"] and today.isoformat() <= r["next"] <= until]
    return sorted(out, key=lambda x: x[0])


def todo(c, today=None):
    """Everything waiting for the user, the most useful first. An item with a key can be dismissed. One with `ask` [(value, label)] or `pick` [category] is answered in the list."""
    today, found = today or date.today(), [dict(i) for i in reports.attention(c)]
    gone = {r[0] for r in c.execute("SELECT key FROM dismissed")}
    add = lambda title, detail, link, do="", key="", **more: found.append({"key": key, "title": title, "detail": detail, "link": link, "do": do, **more})
    stale = reports.closed(c)
    gaps = [a for a in reports.missing(c, today) if a["id"] not in stale]
    if gaps:
        n = sum(len(a["gaps"]) for a in gaps)
        add(f"Add {n} missing {'statement' if n == 1 else 'statements'}", "Without them, income or spending looks too low. Missing: " + "; ".join(f"{a['bank']} {a['last4']} ({', '.join(map(_month, a['gaps'][:3]))}{' and more' if len(a['gaps']) > 3 else ''})" for a in gaps[:3]) + (" and others." if len(gaps) > 3 else "."), "/import", "Add statements")
    works = {r[0] for r in c.execute(f"SELECT DISTINCT root FROM v WHERE {costs.WHO}")}
    for g in [g for g in loans.view(c)["found"] if _key("loan", g["name"]) not in gone][:ASKED]:
        add(f"Is {suggest.clear(g['name'])} a loan?", f"You paid ₹{rupees(g['total'])} in {_times(g['n'])} from {g['account']}.", "/loans", key=_key("loan", g["name"]), group=g,
            ask=[(k, v) for k, v in loans.USES.items() if k != "business" or g["root"] in works] + [("no", "Not a loan")])
    left = [g for g in suggest.unsorted(c) if _key("sort", g["name"]) not in gone]
    suggest.remember(left[:ASKED], suggest.chosen(c)) if left else None
    for g in left[:ASKED]:
        add(f"What is {suggest.clear(g['descrs'][0])}?", f"You paid ₹{rupees(g['total'])} in {_times(len(g['ids']))}, last on {reports._day(g['last'])}. Your answer is used for later payments too.", f"/tx/{g['ids'][0]}", key=_key("sort", g["name"]), group=g, pick=[*suggest.CHOICES, "Other"], likely=g["category"])
    if more := len(left) - ASKED if len(left) > ASKED else 0:
        add(f"Sort payments to {more} more {'payee' if more == 1 else 'payees'}", "Fourwalls can suggest what they were for, and you confirm.", "/suggestions", "See suggestions")
    unknown = {_key("sort", g["name"]) for g in left}
    for key, g in [(k, g) for k, g in _maybe_work(c).items() if k not in gone and "sort-" + k.split("-", 2)[2] not in unknown][:ASKED]:
        add(f"Was {suggest.clear(g['name'])} for work?", f"{g['owner']} paid ₹{rupees(g['total'])} in {_times(len(g['ids']))}. A work cost can lower tax. If only part was for work, choose that part.", f"/tx/{g['ids'][0]}", key=key, group=g, ask=WORK)
    unmarked = [t for t in reports.pay(c, reports.fy_start(today), today.isoformat())[1] if not t["given"] and not t["advance"] and (t["ask"] or t["tds"] or t["category"] == "Salaries paid")]
    if unmarked:
        add(f"Say who {len(unmarked)} salary or tax {'payment was' if len(unmarked) == 1 else 'payments were'} for", "Then each person's pay, and the tax held back for them, is right.", "/salaries", "Choose")
    return sorted(found, key=lambda i: i["key"].startswith("statement-"))  # unchecked statements last: there can be many


def _key(kind, name):
    return f"{kind}-{' '.join(suggest.words(name)) or name}"


def _times(n):
    return f"{n} {'payment' if n == 1 else 'payments'}"


def _maybe_work(c):
    """{key: payments to one payee that may be a work cost}, the largest first. Nothing counts until the user says so."""
    out = {}
    for t in c.execute(f"SELECT * FROM v WHERE biz_pct>0 AND biz_ok=0 AND msg_id IS NULL AND {costs.CAN} AND {costs.WHO} ORDER BY date DESC").fetchall():
        g = out.setdefault(_key(f"work-{t['owner']}", t["descr"]), {"name": t["descr"], "owner": t["owner_name"], "ids": [], "total": 0, "type": costs.kind_of(t) or ""})
        g["ids"].append(t["id"])
        g["total"] -= t["amount"]
    return dict(sorted(out.items(), key=lambda x: -x[1]["total"]))


def answer(c, key, value):
    """Acts on one answer in the To do list. Works from the list as it is now, so an old page cannot change anything."""
    i = next((i for i in todo(c) if i["key"] == key and "group" in i), None)
    if not i or value not in [*(k for k, _ in i.get("ask", ())), *i.get("pick", ())]:
        raise ValueError("That question is no longer open, or no answer was chosen. Go back to the To do list.")
    g, kind = i["group"], key.split("-")[0]
    if kind == "loan":
        # One payment gives no way to tell which part of its text changes, so the numbers at the end are left out
        pattern = g["words"] if g["n"] > 1 else re.sub(r"[\d\s/-]+$", "", g["words"])
        if value != "no":
            return loans.add(c, suggest.clear(g["name"]), pattern, value)
        if len(pattern) < 4:  # it would match other payments too
            raise ValueError("The bank's text is too short to tell these payments apart. Open the payment and change its category there.")
        c.execute("INSERT INTO rules(pattern,kind,category,biz_pct) VALUES(?,'expense','Other',NULL) ON CONFLICT(pattern) DO NOTHING", (pattern,))
        c.execute("UPDATE tx SET src='auto' WHERE src='user' AND category='Loan / EMI' AND amount<0 AND instr(upper(descr), upper(?))", (pattern,))
    elif kind == "sort":
        if value != "Other":
            suggest.learn(c, g["descrs"], value)
        suggest.accept(c, g["ids"], value)
    else:
        c.executemany("UPDATE tx SET biz_pct=?, biz_ok=1, biz_type=?, src='user' WHERE id=?", [(int(value), g["type"] if value != "0" else "", x) for x in g["ids"]])
    if value in ("Other", "0"):  # asked once, not every month
        c.execute("INSERT OR IGNORE INTO dismissed VALUES(?)", (key,))
    ledger.refresh(c)
    c.commit()


def _month(m):
    return date.fromisoformat(m + "-01").strftime("%b %Y")
