"""Read-only totals. Amounts are paise."""
import calendar
import re
from datetime import date, timedelta

from . import messages
from .ledger import guess_payee, norm, payees, tax_years, tds_months
from .parse import rupees

CASH_DAY_LIMIT = 10_000_00
BIZ = "CAST(ROUND(amount*biz_pct/100.0) AS INTEGER)"


def scope(owner=None, account=None, only=None):
    """A person's view includes their businesses. An HUF or business stands alone.
    `only` is the person a phone is limited to: nothing but their own accounts, whatever else is asked for."""
    if only:
        return (" AND owner=? AND account_id=?", [only, account]) if account else (" AND owner=?", [only])
    if account:
        return " AND account_id=?", [account]
    if owner:
        return " AND (owner=? OR root=?)", [owner, owner]
    return "", []


def view(*chosen):
    """Employees are seen only when one person or account is asked for."""
    return "every" if any(chosen) else "v"


def counted(*chosen):
    """The same rows for adding up, with the charges inside a payment as rows of their own: what a card took for an income tax payment, and a forex fee with its GST."""
    cols = "id, date, account_id, acct_type, owner, root, owner_name, bank, last4, msg_id, biz_pct, biz_ok"
    return (f"(SELECT {cols}, kind, category, amount+tax_fee+(tax_fee=0)*(markup+markup_gst) AS amount FROM {view(*chosen)} UNION ALL "
            f"SELECT {cols}, 'charge', CASE acct_type WHEN 'card' THEN 'Card fee' ELSE 'Bank fee' END, -tax_fee FROM {view(*chosen)} WHERE tax_fee>0 UNION ALL "
            f"SELECT {cols}, 'charge', 'Forex markup', -markup FROM {view(*chosen)} WHERE markup>0 AND tax_fee=0 UNION ALL "
            f"SELECT {cols}, 'charge', 'GST on charges', -markup_gst FROM {view(*chosen)} WHERE markup_gst>0 AND tax_fee=0)")


def summary(c, start, end, owner=None, account=None):
    sql, args = scope(owner, account)
    r = c.execute(f"""SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount END),0) AS income,
      -COALESCE(SUM(CASE WHEN kind IN('expense','charge','refund') THEN {BIZ} END),0) AS business,
      -COALESCE(SUM(CASE WHEN kind='tax' THEN amount END),0) AS tax,
      -COALESCE(SUM(CASE WHEN kind='tax' AND category='Income tax' THEN amount END),0) AS income_tax,
      -COALESCE(SUM(CASE WHEN kind='tax' AND category='TDS' THEN amount END),0) AS tds,
      -COALESCE(SUM(CASE WHEN kind IN('expense','charge','refund') THEN amount-{BIZ} END),0) AS spent,
      -COALESCE(SUM(CASE WHEN kind='investment' THEN amount END),0) AS invested,
      -COALESCE(SUM(CASE WHEN kind='charge' THEN amount END),0) AS charges,
      COALESCE(SUM(CASE WHEN category='Cash withdrawal' AND acct_type<>'cash' THEN -amount END),0) AS atm,
      COALESCE(SUM(CASE WHEN amount>0 THEN amount END),0) AS money_in, -COALESCE(SUM(CASE WHEN amount<0 THEN amount END),0) AS money_out
      FROM {counted(owner, account)} WHERE date BETWEEN ? AND ?{sql}""", [start, end, *args]).fetchone()
    d = dict(r)
    d["available"] = d["income"] - d["business"] - d["tax"]
    d["left"] = d["available"] - d["spent"] - d["invested"]
    d["pct"] = {k: round(100 * d[k] / d["available"], 1) if d["available"] > 0 else None for k in ("spent", "invested", "left")}
    return d


def usual_month(c, only=None):
    """What a month brings in on average, or takes out if nothing was earned. (paise, which of the two)"""
    sql, args = scope(only=only)
    r = c.execute(f"SELECT SUM(CASE WHEN kind='income' THEN amount END), -SUM(CASE WHEN amount<0 THEN amount END), MIN(date), MAX(date) FROM {view(only)} WHERE 1{sql}", args).fetchone()
    n = len(_periods(r[2], r[3], "month")) if r[2] else 1
    return ((r[0] or 0) // n, "the earnings of an average month") if (r[0] or 0) > 0 else ((r[1] or 0) // n, "the payments of an average month")


def balance(c, acc, end):
    if acc["type"] == "cash":
        return c.execute("SELECT COALESCE(SUM(amount),0) FROM v WHERE account_id=? AND date<=?", (acc["id"], end)).fetchone()[0]
    if acc["type"] == "card":
        r = c.execute("SELECT -total_due FROM statements WHERE account_id=? AND end<=? AND total_due IS NOT NULL ORDER BY end DESC LIMIT 1", (acc["id"], end)).fetchone()
        return r[0] if r else None
    return bank_balance(c, acc["id"], end)[0]


def follows(day, start):
    """Whether a statement from `start` carries on from `day`. With a whole month missing between them, adding up would be wrong."""
    n = lambda d: int(d[:4]) * 12 + int(d[5:7])
    return n(start) - n(day) <= 1


def bank_balance(c, account, end):
    """(balance, the day it is for, whether it was calculated), or (None, None, False).
    Starts from the newest balance a statement gave and adds the transactions of later statements that have none."""
    r = c.execute("SELECT date, balance AS had, 1 AS first, COALESCE(pos,id) AS id FROM v WHERE account_id=? AND date<=? AND balance IS NOT NULL "
                  "UNION ALL SELECT end, closing, 0, id FROM statements WHERE account_id=? AND end<=? AND closing IS NOT NULL ORDER BY 1 DESC, 3 DESC, 4 DESC LIMIT 1", (account, end, account, end)).fetchone()
    if not r:
        return None, None, False
    day = upto = r["date"]
    for s in c.execute("SELECT start, end FROM statements WHERE account_id=? AND end>? AND start<=? ORDER BY start", (account, day, end)):
        if not follows(upto, s["start"]):
            break
        upto = max(upto, min(s["end"], end))
    more = c.execute("SELECT COALESCE(SUM(amount),0) FROM v WHERE account_id=? AND statement_id IS NOT NULL AND date>? AND date<=?", (account, day, upto)).fetchone()[0]
    return r["had"] + more, upto, upto > day


def bank_balances(c):
    """Every bank account with its newest balance. `ask` is its newest statement, when that one gave no balance and the user can type it."""
    out = []
    for a in accounts(c):
        if a["type"] in ("savings", "current"):
            value, day, calculated = bank_balance(c, a["id"], "9999-12-31")
            s = c.execute("SELECT * FROM statements WHERE account_id=? AND end IS NOT NULL ORDER BY end DESC, id DESC LIMIT 1", (a["id"],)).fetchone()
            ask = s and s["status"] != "ok" and not c.execute("SELECT 1 FROM tx WHERE statement_id=? AND balance IS NOT NULL", (s["id"],)).fetchone()
            out.append({**a, "value": value, "day": day, "calculated": calculated, "ask": s if ask else None})
    return out


def accounts(c, staff=False):
    return [dict(r) for r in c.execute("SELECT a.id, a.bank, a.type, a.last4, a.cash_limit, o.id AS owner, o.name AS owner_name, o.kind AS owner_kind, COALESCE(o.parent,o.id) AS root "
            "FROM accounts a JOIN entities e ON e.id=a.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) WHERE o.staff IN (0,?) ORDER BY o.staff, root, o.parent IS NOT NULL, o.id, a.type='cash', a.id", (int(staff),))]


def overview(c, start, end):
    """[{owner, accounts, totals}] for every person, business and HUF"""
    groups = {}
    for a in accounts(c):
        if a["type"] == "deel":
            continue
        g = groups.setdefault(a["owner"], {"id": a["owner"], "name": a["owner_name"], "kind": a["owner_kind"], "accounts": []})
        g["accounts"].append({**a, **summary(c, start, end, account=a["id"]), "balance": balance(c, a, end)})
    for g in groups.values():
        known = [a["balance"] for a in g["accounts"] if a["balance"] is not None]
        for k in ("income", "spent", "business", "tax", "invested", "atm"):
            g[k] = sum(a[k] for a in g["accounts"])
        g["balance"] = sum(known) if known else None
    return list(groups.values())


def spending(c, start, end, group, owner=None, account=None, part="all", only=None):
    """([(label, paise)] over time, [(category, paise)])"""
    label = {"day": "date", "week": "date(date,'weekday 0','-6 days')", "month": "substr(date,1,7)", "year": "substr(date,1,4)"}[group]
    amt = {"all": "amount", "personal": f"amount-{BIZ}", "business": BIZ}[part]
    sql, args = scope(owner, account, only)
    where = f"FROM {counted(owner, account, only)} WHERE kind IN('expense','charge','refund') AND date BETWEEN ? AND ?{sql}"
    a = [start, end, *args]
    over = dict((r[0], r[1]) for r in c.execute(f"SELECT {label}, -SUM({amt}) {where} GROUP BY 1", a))
    cats = [(r[0], r[1]) for r in c.execute(f"SELECT category, -SUM({amt}) {where} GROUP BY 1 HAVING SUM({amt})<>0 ORDER BY 2 DESC", a)]
    return [(p, over.get(p, 0)) for p in _periods(start, end, group)], cats


def _periods(start, end, group):
    d, last, out = date.fromisoformat(start), date.fromisoformat(end), []
    if group == "week":
        d -= timedelta(days=d.weekday())
    while d <= last:
        if group == "day":
            out.append(d.isoformat()); d += timedelta(days=1)
        elif group == "week":
            out.append(d.isoformat()); d += timedelta(days=7)
        elif group == "month":
            out.append(d.isoformat()[:7]); d = _next_month(d)
        else:
            out.append(str(d.year)); d = date(d.year + 1, 1, 1)
    return out


def _next_month(d):
    return date(d.year + d.month // 12, d.month % 12 + 1, 1)


def fy_start(d):
    return date(d.year - (d.month < 4), 4, 1).isoformat()


def _day(s):
    return date.fromisoformat(s).strftime("%d %b %Y").lstrip("0")


def month_range(month):
    y, m = map(int, month.split("-"))
    return f"{month}-01", f"{month}-{calendar.monthrange(y, m)[1]}"


def period_range(key):
    """First and last day of "2026-11", "2026", "fy2026" (April 2026 to March 2027) or "all"."""
    if key == "all":
        return "0000-01-01", "9999-12-31"
    if key.startswith("fy"):
        return f"{key[2:]}-04-01", f"{int(key[2:]) + 1}-03-31"
    return month_range(key) if "-" in key else (f"{key}-01-01", f"{key}-12-31")


def cashflow(c, periods, owner=None, account=None):
    out = []
    for m in periods:
        s = summary(c, *period_range(m), owner, account)
        out.append({"month": m, **s})
    return out


def charges(c, start, end):
    return c.execute(f"SELECT owner_name, bank, last4, category, -SUM(amount) AS total, COUNT(*) AS n FROM {counted()} WHERE kind='charge' AND date BETWEEN ? AND ? "
                     "GROUP BY account_id, category ORDER BY total DESC", (start, end)).fetchall()


CHARGED = ", ".join(f"-SUM(CASE WHEN x.kind='charge' AND {cond} THEN x.amount ELSE 0 END) AS {name}" for name, cond in {
    "forex": "x.category='Forex markup'", "gst": "x.category='GST on charges'", "interest": "x.category='Interest charged'",
    "other": "x.category NOT IN ('Forex markup','GST on charges','Interest charged')", "total": "1"}.items())


def card_charges(c, start, end):
    """What each credit card used in this time took, by sort of charge. A card that took nothing is listed too."""
    return c.execute(f"SELECT x.account_id, x.owner_name, x.bank, x.last4, {CHARGED} FROM {counted()} x WHERE x.acct_type='card' AND x.date BETWEEN ? AND ? "
                     "GROUP BY x.account_id ORDER BY total DESC, x.bank, x.last4", (start, end)).fetchall()


def card_charge_rows(c, account, start, end):
    """The transactions behind one card's charges."""
    return c.execute(f"SELECT x.id, x.date, v.descr, {CHARGED} FROM {counted()} x JOIN v ON v.id=x.id WHERE x.kind='charge' AND x.acct_type='card' AND x.account_id=? AND x.date BETWEEN ? AND ? "
                     "GROUP BY x.id ORDER BY x.date DESC, x.id DESC", (account, start, end)).fetchall()


def forex(c, start, end):
    """Foreign card spending with its markup: the one printed under the purchase and inside its amount, or else the fees on the same card and day, shared out by amount."""
    rows = [dict(r) for r in c.execute("SELECT * FROM v WHERE (fx_cur IS NOT NULL OR markup>0) AND amount<0 AND kind='expense' AND date BETWEEN ? AND ? ORDER BY date", (start, end))]
    apart = [r for r in rows if not r["markup"]]
    for r in rows:
        r["gst"], price = r["markup_gst"], -r["amount"] - r["markup"] - r["markup_gst"]
        if r in apart:
            same = sum(-x["amount"] for x in apart if x["account_id"] == r["account_id"] and x["date"] == r["date"])
            fee = lambda cat: -c.execute("SELECT COALESCE(SUM(amount),0) FROM v WHERE account_id=? AND date=? AND kind='charge' AND category=?", (r["account_id"], r["date"], cat)).fetchone()[0]
            r["markup"], r["gst"] = (round(fee(cat) * price / same) for cat in ("Forex markup", "GST on charges"))
        r["total"] = price + r["markup"] + r["gst"]
        r["rate"] = price / r["fx_amt"] if r["fx_amt"] else None
        r["true_rate"] = r["total"] / r["fx_amt"] if r["fx_amt"] else None
        r["cost_pct"] = 100 * (r["markup"] + r["gst"]) / price
    return rows


def remittances(c):
    """Foreign income: the bank credit, its bank charges, and the matching Deel withdrawal."""
    out = []
    for r in c.execute("SELECT * FROM v WHERE fx_cur IS NOT NULL AND amount>0 AND kind='income' ORDER BY date DESC").fetchall():
        d = dict(r)
        d["bank_charges"] = -c.execute("SELECT COALESCE(SUM(amount),0) FROM v WHERE account_id=? AND ref=? AND ref<>'' AND kind='charge'", (r["account_id"], r["ref"])).fetchone()[0]
        w = c.execute("SELECT * FROM deel WHERE cur=? AND net=? AND type LIKE 'withdraw%' AND abs(julianday(date)-julianday(?))<=10 ORDER BY abs(julianday(date)-julianday(?)) LIMIT 1",
                      (r["fx_cur"], -r["fx_amt"], r["date"], r["date"])).fetchone()
        d["deel_fee"] = w["fee"] if w else None
        d["gross"] = -w["amount"] if w else r["fx_amt"]
        d["rate"] = r["amount"] / r["fx_amt"] if r["fx_amt"] else None
        d["net"] = r["amount"] - d["bank_charges"]
        out.append(d)
    return out


# ---------- cash ----------

def atm_table(c, months):
    out = []
    for a in accounts(c):
        if a["type"] in ("cash", "deel"):
            continue
        cells = [c.execute("SELECT COALESCE(-SUM(amount),0) FROM v WHERE account_id=? AND category='Cash withdrawal' AND substr(date,1,7)=?", (a["id"], m)).fetchone()[0] for m in months]
        out.append({**a, "months": cells, "total": sum(cells), "over": [bool(a["cash_limit"] and x > a["cash_limit"]) for x in cells]})
    return out


def wallets(c, start, end):
    out = []
    for a in accounts(c):
        if a["type"] != "cash":
            continue
        q = lambda cond: c.execute(f"SELECT COALESCE(SUM(amount),0) FROM v WHERE account_id=? AND date BETWEEN ? AND ? AND {cond}", (a["id"], start, end)).fetchone()[0]
        opening = c.execute("SELECT COALESCE(SUM(amount),0) FROM v WHERE account_id=? AND date<?", (a["id"], start)).fetchone()[0]
        w = {**a, "opening": opening, "withdrawn": q("category='Cash withdrawal'"), "deposited": -q("category='Cash deposit'"),
             "received": q("src='cash' AND amount>0"), "spent": -q("src='cash' AND amount<0")}
        w["unaccounted"] = opening + w["withdrawn"] + w["received"] - w["spent"] - w["deposited"]
        out.append(w)
    return out


def cash_tax(c, start, end, root=None):
    """Cash business costs marked for tax: (allowed paise, [over the daily limit])"""
    rows = c.execute("SELECT * FROM v WHERE acct_type='cash' AND src='cash' AND amount<0 AND biz_pct>0 AND date BETWEEN ? AND ?", (start, end)).fetchall()
    rows = [r for r in rows if root in (None, r["root"])]
    day = {}
    for r in rows:
        k = (r["owner"], r["date"], norm(r["payee"]))
        day[k] = day.get(k, 0) - r["amount"]
    allowed, blocked = 0, []
    for r in rows:
        if not r["include_tax"]:
            continue
        if day[(r["owner"], r["date"], norm(r["payee"]))] > CASH_DAY_LIMIT and not r["cash_ok"]:
            blocked.append(r)
        else:
            allowed += round(-r["amount"] * r["biz_pct"] / 100)
    return allowed, blocked


# ---------- salaries and TDS paid for others ----------

def pay(c, start, end, root=None):
    """([{name, salary, tds, total}], [payments with who they were for, newest first]). A payment not yet given to anyone has `left` and maybe a `guess`.
    Salaries count on the day they are paid, TDS in the month it is for, so a payment just outside the period can be listed too."""
    inside = lambda month: start[:7] <= month <= end[:7]
    credits = c.execute("SELECT * FROM every WHERE amount>0 AND statement_id IS NOT NULL AND date BETWEEN COALESCE(date(?,'-3 days'),'') AND COALESCE(date(?,'+3 days'),'9999')", (start, end)).fetchall()
    shares, people, rows = {}, {}, []
    for s in c.execute("SELECT s.tx_id, s.amount, s.month, o.id, o.name FROM shares s JOIN entities e ON e.id=s.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id)"):
        shares.setdefault(s["tx_id"], []).append(s)
    for t in c.execute("SELECT * FROM v WHERE amount<0 AND statement_id IS NOT NULL AND kind IN('expense','tax','transfer') AND (date BETWEEN ? AND ? "
                       "OR category='TDS' AND id IN (SELECT tx_id FROM shares WHERE month BETWEEN ? AND ?)) ORDER BY date DESC, id DESC", (start, end, start[:7], end[:7])).fetchall():
        if root not in (None, t["root"]):
            continue
        given, tds = shares.get(t["id"], []), t["category"] == "TDS"
        left = -t["amount"] - sum(s["amount"] for s in given)
        # The bank's own TDS on interest is also called TDS, but it is not paid for anyone else
        ours = t["category"] == "Salaries paid" or tds and (t["biz_pct"] or t["acct_type"] == "current" or t["owner_kind"] == "business")
        guess = None
        if not given and not tds and t["category"] != "Income tax" and (ours or t["src"] != "user"):
            guess = guess_payee(t, [p for p in payees(c, t["root"]) if p["staff"] or ours], credits)
        ask = t["category"] == "Income tax" and not t["include_tax"]  # banks describe TDS and advance tax alike
        advance = t["category"] == "Income tax" and t["include_tax"] == 1  # the payer's own, so there is nothing to divide
        if given or ours or guess or ask or advance:
            rows.append({**dict(t), "tds": tds, "given": given, "left": 0 if advance else left, "guess": guess, "ask": ask, "advance": advance and (t["tax_fy"] or tax_years(t["date"])[0]), "years": tax_years(t["date"]), "month": given[0]["month"] if tds and given else None, "months": tds_months(t["date"])})
        for s in given:
            if tds and not inside(s["month"]):
                continue
            p = people.setdefault(s["id"], {"id": s["id"], "name": s["name"], "salary": 0, "tds": 0, "months": {}})
            p["tds" if tds else "salary"] += s["amount"]
            if tds:
                p["months"][s["month"]] = p["months"].get(s["month"], 0) + s["amount"]
    return sorted(({**p, "total": p["salary"] + p["tds"]} for p in people.values()), key=lambda p: -p["total"]), rows


# ---------- card bills ----------

def dues(c, today=None):
    """The latest bill of each card. It counts as paid when marked by hand or when a bank payment of the exact amount follows it."""
    today, out, used = today or date.today(), [], set()
    for s in c.execute("SELECT s.*, a.bank, a.last4, o.name AS owner_name FROM statements s JOIN accounts a ON a.id=s.account_id JOIN entities e ON e.id=a.entity_id "
                       "JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) WHERE o.staff=0 AND a.type='card' AND s.due_date IS NOT NULL AND s.total_due>0 "
                       "AND s.id=(SELECT id FROM statements WHERE account_id=a.id ORDER BY end DESC, id DESC LIMIT 1) ORDER BY s.due_date, s.id").fetchall():
        d = dict(s)
        d["days"] = (date.fromisoformat(s["due_date"]) - today).days
        hit = next((r for r in c.execute("SELECT id, date FROM v WHERE acct_type<>'card' AND category='Card bill payment' AND pair IS NULL AND msg_id IS NULL AND amount=? AND date BETWEEN ? AND ? ORDER BY date",
                                         (-s["total_due"], s["end"], (date.fromisoformat(s["due_date"]) + timedelta(days=30)).isoformat())) if r["id"] not in used), None)
        if hit:
            used.add(hit["id"])
        d["seen"] = bool(hit)
        d["paid"] = s["paid_on"] or (hit and hit["date"])
        out.append(d)
    return sorted(_bill_messages(c, out, today), key=lambda d: d["due_date"])


def _bill_messages(c, bills, today):
    """Adds bills known only from a bank message. A statement for the same bill always replaces the message."""
    for m in c.execute("SELECT * FROM messages m WHERE type='bill' AND dismissed=0 AND total_due>0 AND id=(SELECT id FROM messages WHERE type='bill' AND bank=m.bank AND last4=m.last4 ORDER BY due_date DESC, id DESC LIMIT 1)").fetchall():
        same = [b for b in bills if b["bank"].upper() == m["bank"].upper() and b["last4"] and m["last4"] and (b["last4"].endswith(m["last4"]) or m["last4"].endswith(b["last4"]))]
        if any((date.fromisoformat(m["due_date"]) - date.fromisoformat(b["due_date"])).days <= 10 for b in same):
            continue
        # The newer bill includes whatever was left of the older one
        bills = [b for b in bills if b not in same]
        bills.append({"id": f"m{m['id']}", "bank": m["bank"], "last4": m["last4"], "owner_name": "From a bank message", "due_date": m["due_date"], "total_due": m["total_due"], "min_due": m["min_due"],
                      "days": (date.fromisoformat(m["due_date"]) - today).days, "paid_on": m["paid_on"], "paid": m["paid_on"], "seen": False})
    return bills


# ---------- things to look at ----------

def closed(c):
    """{account: its last covered day} where the newest statement is over 100 days older than the family's newest. Probably no longer used."""
    ends = {r[0]: r[1] for r in c.execute("SELECT account_id, MAX(end) FROM statements WHERE end IS NOT NULL GROUP BY 1")}
    limit = (date.fromisoformat(max(ends.values())) - timedelta(days=100)).isoformat() if ends else ""
    return {k: v for k, v in ends.items() if v < limit}


def missing(c, today=None):
    """Months without a statement, from each account's first one to the last full month."""
    today = today or date.today()
    out = []
    for a in accounts(c):
        spans = c.execute("SELECT start, end FROM statements WHERE account_id=? AND start IS NOT NULL", (a["id"],)).fetchall()
        if not spans or a["type"] == "deel":
            continue
        gaps, d = [], date.fromisoformat(min(s["end"] if a["type"] == "card" else s["start"] for s in spans)).replace(day=1)
        while d < today.replace(day=1):
            m, (first, last) = d.isoformat()[:7], month_range(d.isoformat()[:7])
            if a["type"] == "card":
                ok = any(s["end"][:7] == m for s in spans)
            else:
                ok = any(s["start"] <= last and s["end"] >= first for s in spans)
            if not ok:
                gaps.append(m)
            d = _next_month(d)
        if gaps:
            out.append({**a, "gaps": gaps})
    return out


def attention(c):
    items = []
    add = lambda key, title, detail, link: items.append({"key": key, "title": title, "detail": detail, "link": link})
    for s in c.execute("SELECT * FROM statements WHERE status<>'ok'"):
        add(f"statement-{s['id']}", f"{s['file']} was not fully checked", s["problem"] or "", f"/statements/{s['id']}")
    for key, title, detail in messages.flags(c):
        add(key, title, detail, "/messages")
    for t in c.execute("SELECT * FROM v WHERE descr LIKE '%SALARY%' AND (descr LIKE '%HUF%' OR owner_kind='huf')").fetchall():
        if t["amount"] < 0:
            add(f"huf-{t['id']}", f"₹{rupees(-t['amount'])} \"salary\" paid to an HUF", "An HUF cannot be an employee. Record this as fees for services, and only as a business cost if there is real work and an invoice.", f"/tx/{t['id']}")
        else:
            add(f"huf-{t['id']}", f"₹{rupees(t['amount'])} \"salary\" received by {t['owner_name']}", "Pay for a member's own work is normally that member's income, not the HUF's. Ask your CA.", f"/tx/{t['id']}")
    for t in c.execute("SELECT a.*, b.owner_name AS other FROM v a JOIN v b ON b.id=a.pair WHERE a.amount<0 AND a.src<>'mirror' AND b.src<>'mirror' AND (a.owner_kind='huf')<>(b.owner_kind='huf')").fetchall():
        add(f"huf-transfer-{t['id']}", f"₹{rupees(-t['amount'])} moved from {t['owner_name']} to {t['other']}", "Money between a person and an HUF can have tax effects. Ask your CA.", f"/tx/{t['id']}")
    for r in cash_tax(c, "0000", "9999")[1]:
        add(f"cash-limit-{r['id']}", f"Cash to {r['payee']} on {_day(r['date'])} is over ₹\u206010,000", "Business cash payments above ₹\u206010,000 to one person in a day are normally not deductible, so this is left out of tax.", "/cash")
    for a in accounts(c):
        if a["type"] == "cash":
            bal = 0
            for r in c.execute("SELECT date, SUM(amount) AS s FROM v WHERE account_id=? GROUP BY date ORDER BY date", (a["id"],)):
                bal += r["s"]
                if bal < 0:
                    add(f"cash-below-{a['id']}-{r['date']}", f"{a['owner_name']}'s cash goes below zero on {_day(r['date'])}", "A withdrawal or cash received is missing, or an expense is wrong.", "/cash")
                    break
        elif a["cash_limit"]:
            for r in c.execute("SELECT substr(date,1,7) AS m, -SUM(amount) AS s FROM v WHERE account_id=? AND category='Cash withdrawal' GROUP BY 1 HAVING s>?", (a["id"], a["cash_limit"])):
                add(f"atm-{a['id']}-{r['m']}", f"{a['bank']} {a['last4']}: ₹{rupees(r['s'])} cash in {r['m']}", f"Your monthly limit is ₹{rupees(a['cash_limit'])}.", "/cash")
    from . import invest  # it uses this module too
    for key, title, detail in invest.problems(c):
        add(key, title, detail, "/investments")
    from . import plan
    for key, title, detail, tx in plan.surprises(c):
        add(key, title, detail, f"/tx/{tx}")
    for key, title, detail in plan.over_budget(c):
        add(key, title, detail, "/plan")
    gone = {r[0] for r in c.execute("SELECT key FROM dismissed")}
    return [i for i in items if i["key"] not in gone]
