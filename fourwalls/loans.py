"""Loans: which payments belong to each, and how much of them was interest."""
from difflib import SequenceMatcher

from . import costs, ledger
from .suggest import words

USES = {"home": "Home loan", "business": "Business loan", "other": "Other loan"}
EMI = "SELECT * FROM v WHERE kind='expense' AND category='Loan / EMI' AND amount<0 ORDER BY date DESC, id DESC"


def view(c):
    """{loans: each with its years, found: payments that look like a loan nobody has added yet}"""
    loans, found = [dict(r, years={}, payments=[]) for r in c.execute("SELECT * FROM loans ORDER BY name")], {}
    for t in c.execute(EMI).fetchall():
        if x := ledger.loan_of(loans, t["descr"]):
            x["payments"].append(t)
            y = x["years"].setdefault(ledger.fy_of(t["date"]), {"paid": 0, "n": 0, "cost": 0, "interest": None, "principal": None})
            y["paid"] -= t["amount"]
            y["n"] += 1
            y["cost"] += round(-t["amount"] * t["biz_pct"] / 100)
        else:
            g = found.setdefault(words(t["descr"]) or t["id"], {"name": t["descr"], "words": t["descr"], "root": t["root"], "n": 0, "total": 0, "last": t["date"], "account": f"{t['owner_name']}, {t['bank']} {t['last4']}"})
            g["words"] = _common(g["words"], t["descr"])
            g["n"] += 1
            g["total"] -= t["amount"]
    for x in loans:
        for r in c.execute("SELECT * FROM loan_years WHERE loan_id=?", (x["id"],)):
            x["years"].setdefault(r["fy"], {"paid": 0, "n": 0, "cost": 0}).update(interest=r["interest"], principal=r["principal"])
        x["years"] = sorted(x["years"].items(), reverse=True)
    return {"loans": loans, "found": sorted(found.values(), key=lambda g: -g["total"])}


def _common(a, b):
    """The longest piece of text in both, because the date or month in it changes with every payment."""
    m = SequenceMatcher(None, a, b, autojunk=False).find_longest_match()
    return a[m.a:m.a + m.size].strip(" -/:")


def add(c, name, pattern, use):
    name, pattern = name.strip()[:80], " ".join(pattern.split())
    if not name or use not in USES:
        raise ValueError("Give the loan a name and choose what it is for.")
    if len(pattern) < 4:
        raise ValueError("Use at least 4 letters or digits from the bank text.")
    if c.execute("SELECT 1 FROM loans WHERE upper(pattern)=upper(?)", (pattern,)).fetchone():
        raise ValueError("Another loan already uses those words.")
    has = "FROM v WHERE kind='expense' AND amount<0 AND instr(upper(descr), upper(?))"
    if not c.execute(f"SELECT 1 {has}", (pattern,)).fetchone():
        raise ValueError("No payment contains those words. Copy them from the payment's details on the Transactions page.")
    if use == "business" and c.execute(f"SELECT 1 {has} AND NOT ({costs.WHO})", (pattern,)).fetchone():
        raise ValueError("Someone who pays this loan has no business income, so its interest cannot be a business cost for them.")
    c.execute("INSERT INTO loans(name,pattern,use) VALUES(?,?,?)", (name, pattern, use))
    # An EMI sorted by hand earlier follows the loan from now on
    c.execute("UPDATE tx SET src='auto' WHERE src='user' AND category='Loan / EMI' AND amount<0 AND instr(upper(descr), upper(?))", (pattern,))
    _done(c)


def set_year(c, lid, fy, interest, principal):
    if not c.execute("SELECT 1 FROM loans WHERE id=?", (lid,)).fetchone() or not (fy.isdecimal() and len(fy) == 4):
        raise ValueError("That loan or year is not here.")
    if min(interest, principal) < 0 or not interest + principal:
        raise ValueError("Enter the interest and principal paid in the year, as amounts of zero or more.")
    c.execute("INSERT INTO loan_years VALUES(?,?,?,?) ON CONFLICT(loan_id,fy) DO UPDATE SET interest=excluded.interest, principal=excluded.principal", (lid, fy, interest, principal))
    _done(c)


def delete(c, lid):
    c.execute("DELETE FROM loans WHERE id=?", (lid,))
    _done(c)


def _done(c):
    ledger.refresh(c)
    c.commit()
