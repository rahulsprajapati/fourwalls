"""Answers a question in plain words. The model built into macOS only picks the topic and category from a list.
Names and dates are read by ordinary code, and every figure is added up from the database, never by the model."""
import re
from datetime import date

from . import ledger, reports, suggest

# key: (what the user can choose, what the model picks, what the model is told about it, page with more)
TOPICS = {
    "spent": ("Money spent", "Spending", "how much was spent, paid or cost, in total or on one thing such as food, rent, fuel, doctors or a trip", "/spending"),
    "earned": ("Money earned", "Income", "money that came in: earnings, salary received, interest, dividends, clients", "/overview"),
    "left": ("Money left over", "Savings", "how much was saved or left over", "/overview"),
    "biggest": ("Largest payments", "Largest payments", "the biggest, top or most expensive payments", "/transactions"),
    "balance": ("Bank balances", "Bank balance", "how much money is in the bank or an account now", "/net-worth"),
    "bills": ("Card bills to pay", "Card bills", "credit card bills that are due, and when", "/overview"),
    "invested": ("Money invested", "Money invested", "how much was put into mutual funds, SIP, shares or gold", "/investments"),
    "tax": ("Tax paid", "Tax paid", "income tax, advance tax or TDS that was already paid", "/tax"),
    "charges": ("Bank and card charges", "Bank charges", "fees taken by banks and cards: forex, late, annual and ATM fees", "/charges"),
    "business": ("Business costs", "Business costs", "expenses of the business", "/business"),
    "worth": ("Net worth", "Net worth", "everything owned minus everything owed", "/net-worth"),
    "due": ("Tax still to pay", "Tax to pay", "tax that is still owed, and the next advance tax date", "/tax"),
    "regular": ("Regular payments", "Regular payments", "which subscriptions and bills repeat every month", "/plan"),
    "holdings": ("Investment value and gains", "Investment value", "what investments are worth now, profit, loss or returns", "/investments"),
    "pay": ("Salaries paid to employees", "Employee salaries", "salaries paid to employees or staff", "/salaries"),
}
ONLY_PAGE = ("worth", "due", "regular", "holdings", "pay")  # these pages already answer it, so nothing is calculated twice
NOW = ("balance", "bills")  # about today, whatever period is chosen
NONE = "None of these"
# Wordings that leave no doubt, and that the model often gets wrong
SURE = [("biggest", r"\b(biggest|largest|highest|most expensive|top \d+)\b.*\b(payments?|expenses?|purchases?|spend\w*|bills?|transactions?)\b"),
        ("invested", r"\b(put|went|go|goes|invest(ed)?)\b.*\b(in|into)\b.*\b(mutual|funds?|stocks?|shares|gold|sips?)\b|\btotal\b.*\bsips?\b|\bsips?\b.*\btotal\b"),
        ("regular", r"\b(recurring|repeat(s|ing)?)\b|\b(what|which|list|all)\b.*\bsubscriptions\b"),
        ("left", r"\bsurplus\b|\bleft over\b|\bmoney (is )?(\w+ )?left\b"),
        ("holdings", r"\b(investments?|portfolio|funds|stocks|shares)\b.*\b(profit|loss|gains?|returns?)\b")]
# No example questions here: with them, Apple's own filter refused every question
TOPIC_RULES = "You sort questions about a family's money in India by topic. The topics:\n" + "".join(f"{t[1]}: {t[2]}.\n" for t in TOPICS.values()) + f"""{NONE}: asks for advice, an opinion, a prediction, or something that is not about this family's money."""
CATEGORY_RULES = f"""You read a question about a family's spending in India. Choose the category that it asks about.
Food: eating out, restaurants, food delivery, coffee. Groceries: vegetables, milk, supermarkets. Utilities: electricity, gas, phone, internet, water. Fuel: petrol, diesel. Travel: taxis, trains, flights, hotels, trips. Health: doctors, medicines, hospitals. Education: school, college, courses. Entertainment: films, games. Subscriptions: streaming and apps.
Choose "{NONE}" when the question names no kind of spending."""
CATEGORIES, TOPIC_NAMES = suggest.CHOICES, [*(t[1] for t in TOPICS.values()), NONE]
KINDS = {"spent": ("expense", "charge", "refund"), "earned": ("income",), "invested": ("investment",), "tax": ("tax",), "charges": ("charge",), "biggest": ("expense", "charge")}
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
# Words of a question that also stand in bank descriptions, and so do not name who was paid
PLAIN = set("""A ABOUT ALL ALSO AM AN AND ANY ARE AT BANK BE BEEN BIG BIGGEST BILL BILLS BUY BY CAN CARD CARDS CASH CHARGE CHARGES COST COSTS CREDIT DAY DEBIT DID DO DOES DUE EACH EARN EARNED EVER EXPENSE EXPENSES FAMILY FAR FEE FEES
FINANCIAL FOR FOREX FROM FUND FUNDS FY GET GIVE GO GOLD GOT GST HAD HAS HAVE HOW HUF I IN INCOME INTEREST INVEST INVESTED INVESTMENT INVESTMENTS IS IT LARGEST LAST LATE LEFT LIST LOT MANY ME MONEY MONTH MONTHS MOST MUCH MUTUAL MY NET NEXT NOW OF ON ONLINE
OR ORDER OTHER OUR OUT OVER OWN PAID PAY PAYING PAYMENT PAYMENTS PEOPLE PER PURCHASE RECEIVE RECEIVED SALARIES SALARY SAVE SAVED SAVINGS SHARES SHOW SINCE SIP SO SPEND SPENDING SPENT STOCKS TAKE TAKEN TAX TDS THAT THE THERE THIS TIME TO TODAY TOTAL TRANSFER
US USED VALUE WAS WE WENT WERE WHAT WHEN WHERE WHICH WHO WIFE WITH WORK YEAR YEARS YOU ADVANCE BALANCE BUSINESS CARDS CLIENT DIVIDEND FOOD PHONE HOUSE HOME SHOP SHOPPING STORE MEDICAL SCHOOL PETROL FUEL RENT INTERNET MOBILE ELECTRICITY BROADBAND TRAVEL HOTEL HOTELS LOAN EMI""".split())


def period(q, today):
    """(period, whether the question asks for a time that is not a month, a year or all time)"""
    q, y, m = q.lower(), today.year, today.month
    fy, month = int(reports.fy_start(today)[:4]), lambda n: f"{(y * 12 + m - 1 - n) // 12}-{(y * 12 + m - 1 - n) % 12 + 1:02}"
    odd = bool(re.search(r"\b(weeks?|weekly|today|yesterday|quarters?|since|between|until|days?|compare|vs|versus)\b|\b(last|past) (\d+|two|three|four|six|few)\b", q))
    if r := re.search(r"\b(?:fy|financial year|f\.y\.)\s*'?(20)?(\d\d)(?:\s*[-/]\s*(?:20)?(\d\d))?\b", q):
        # "FY 27" alone is the year that ends in 2027; "FY 2026" and "FY 26-27" name the start
        return f"fy20{int(r[2]) - (not r[1] and not r[3]):02}", odd
    if re.search(r"\b(last|previous) (financial year|fy)\b", q):
        return f"fy{fy - 1}", odd
    if re.search(r"\bfinancial year\b|\bfy\b", q):
        return f"fy{fy}", odd
    names = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    found = [r for r in re.finditer(rf"(\b(?:in|for|of|during|this|last) )?\b{names}\b(?:,? '?((?:20)?\d\d)\b)?", q) if r[2] != "may" or r[1] or r[3]]
    if found:
        n = MONTHS.index(found[0][2][:3]) + 1
        year = int(found[0][3]) % 100 + 2000 if found[0][3] else y - (n > m)
        return f"{year}-{n:02}", odd or len(found) > 1
    if re.search(r"\b(last|previous) month\b", q):
        return month(1), odd
    if re.search(r"\bthis month\b", q):
        return month(0), odd
    if re.search(r"\b(last|previous) year\b", q):
        return str(y - 1), odd
    if re.search(r"\bthis year\b", q):
        return str(y), odd
    if r := re.search(r"\b20\d\d\b", q):
        return r[0], odd
    return "all" if re.search(r"\b(ever|all time|so far|overall)\b", q) else f"fy{fy}", odd


def person(q, owners):
    """The one owner whose name is in the question. An HUF has to be called an HUF."""
    said, best = set(ledger.norm(re.sub(r"['’]s\b", "", q)).split()), {}
    for o in owners:
        name = set(ledger.norm(o["name"]).split())
        if name & said and ("HUF" in name) == ("HUF" in said):
            best.setdefault((len((name - {"HUF"}) & said)), []).append(o["id"])
    top = best.get(max(best, default=0), []) if max(best, default=0) else []
    return top[0] if len(top) == 1 else None


def payee(q, c, skip=()):
    """Words of the question that name who was paid, going by the payments in the database."""
    seen = [set(suggest.words(r["descr"])) for r in c.execute("SELECT DISTINCT descr FROM v WHERE kind<>'transfer'")]
    known = set().union(*seen)
    said = [w for w in re.findall(r"[A-Z0-9]{3,}", re.sub(r"['’]S\b", "", q.upper())) if w in known and w not in PLAIN and w not in skip and w[:3].lower() not in MONTHS]
    said = list(dict.fromkeys(said))
    return " ".join(said) if any(set(said) <= s for s in seen) else max(said, key=len, default="") if said else ""


def category(q):
    """A category named in so many words needs no model."""
    return next((k for k in CATEGORIES if re.search(rf"\b{re.escape(k)}\b", q, re.I)), None)


def sure(q):
    return None if re.search(r"\bshould\b", q, re.I) else next((k for k, pat in SURE if re.search(pat, q, re.I)), None)


def understand(c, q, today=None):
    """What a question asks for, as the choices on the page."""
    q = " ".join(q.split())[:300]
    if not q:
        raise ValueError("Type a question first.")
    owners = ledger.owners(c)
    m, odd = period(q, today or date.today())
    who, named = person(q, owners), {w for o in owners for w in ledger.norm(o["name"]).split()}
    to, cat = payee(q, c, named), category(q)
    asked = [(TOPIC_RULES, TOPIC_NAMES, "Question: " + q)] + ([(CATEGORY_RULES, [*CATEGORIES, NONE], "Question: " + q)] if not to and not cat else [])
    return dict(q=q, m=m, odd=odd, who=who, to=to, cat=cat, sure=sure(q), asked=asked)


def settle(u, said):
    """Adds the model's answers. Gives back only what the page needs."""
    what = u["sure"] or next((k for k, t in TOPICS.items() if t[1] == said[0]), "")
    if said[0] is None and not u["sure"]:
        raise ValueError("The AI did not answer.")
    cat = u["cat"] or (said[1] if len(said) > 1 and said[1] in CATEGORIES else "")
    return {k: v for k, v in dict(q=u["q"], what=what, m=u["m"], owner=u["who"], category=(cat if what == "spent" else u["cat"] or "") if what in ("spent", "biggest") else "", to=u["to"] if what in KINDS else "", odd="1" if u["odd"] and what not in NOW else "").items() if v}


def answer(c, what, start, end, owner=None, category="", to=""):
    """{total, n, rows, split} for the topics that are added up here."""
    if what == "balance":
        rows = [a for a in reports.bank_balances(c) if not owner or owner in (a["owner"], a["root"])]
        return {"accounts": rows, "total": sum(a["value"] or 0 for a in rows)}
    if what == "bills":
        names = {o["name"] for o in ledger.owners(c) if not owner or owner in (o["id"], o["parent"])}
        rows = [d for d in reports.dues(c) if not d["paid"] and d["owner_name"] in names]
        return {"bills": rows, "total": sum(d["total_due"] for d in rows)}
    if what in ("left", "business"):
        s = reports.summary(c, start, end, owner)
        return {"total": s[what], "s": s}
    sql, args = reports.scope(owner)
    kinds = f"kind IN({','.join('?' * len(KINDS[what]))}) AND date BETWEEN ? AND ?{sql}"
    args = [*KINDS[what], start, end, *args]
    if category:
        kinds += " AND category=?"
        args.append(category)
    for w in to.upper().split():
        kinds += " AND instr(upper(descr), ?)"
        args.append(w)
    rows = c.execute(f"SELECT * FROM {reports.view(owner)} WHERE {kinds} ORDER BY {'amount' if what == 'biggest' else 'date DESC'}, id DESC", args).fetchall()
    if what == "biggest":
        return {"rows": rows[:10], "n": len(rows), "total": -rows[0]["amount"] if rows else 0}
    # Without a payee this is the same sum as on the Spending page, with fees that sit inside a payment under their own category
    source = reports.view(owner) if to else reports.counted(owner)
    split = [(r[0], abs(r[1])) for r in c.execute(f"SELECT category, SUM(amount) FROM {source} WHERE {kinds} GROUP BY 1 HAVING SUM(amount)<>0 ORDER BY ABS(SUM(amount)) DESC", args)]
    total = c.execute(f"SELECT COALESCE(SUM(amount),0) FROM {source} WHERE {kinds}", args).fetchone()[0]
    return {"rows": rows[:10], "n": len(rows), "total": total if what == "earned" else -total, "split": split if len(split) > 1 else []}
