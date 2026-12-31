"""The kinds of spending that often count as a business cost, and the payments that look like each. Nothing counts until the user confirms it."""
import re

from .suggest import words

# (key, name, what to know, partly personal for most people, words in the payment, categories). First match wins, and words are tried before categories.
TYPES = [
    ("internet", "Internet", "Only the part you use for work.", True, r"BROADBAND|FIB(ER|RE)|HATHWAY|EXCITEL|XSTREAM|\bACTCORP|ATRIA CONVERGENCE|\bWI-?FI\b", ()),
    ("phone", "Phone", "Only the part you use for work.", True, r"AIRTEL|\bJIO\b|VODAFONE|\bBSNL\b|POSTPAID|PREPAID|MOBILE (BILL|RECHARGE)", ()),
    ("software", "Software, hosting and domains", "Tools and services you use for client work.", False, r"GODADDY|NAMECHEAP|HOSTINGER|BIGROCK|FIGMA|NOTION|\bSLACK\b|\bZOOM\b|CANVA|ATLASSIAN|JETBRAINS|VERCEL|DIGITALOCEAN|\bAZURE\b|DROPBOX|MICROSOFT", ("Software",)),
    ("fees", "Accountant, lawyer and other professionals", "Large fees can need TDS. Ask your CA.", False, r"CHARTERED ACCOUNTANT|\bADVOCATE\b", ("Professional fees",)),
    ("office", "Office and coworking", "A rented office, desk or meeting room.", False, r"COWORKING|WEWORK|AWFIS|REGUS|INNOV8|91SPRINGBOARD", ("Office",)),
    ("rent", "Rent of a home you also work from", "Only the share of the home used for work, and only rent you really pay.", True, r"\bRENT\b", ("Rent",)),
    ("power", "Electricity", "The same share as the space you work in.", True, r"ELECTRIC|MSEDCL|BESCOM|TATA POWER|TORRENT POWER|\bTNEB\b|\bBSES\b|PGVCL|UGVCL|DGVCL|MGVCL", ()),
    ("ads", "Advertising", "Ads and promotion for your work.", False, r"\b(GOOGLE|FACEBOOK|META|LINKEDIN) ?ADS?\b|ADVERTIS", ()),
    ("learning", "Courses and books for your work", "They must be about the work you already do.", True, r"COURSERA|UDEMY|PLURALSIGHT|O'?REILLY|LINKEDIN LEARNING", ()),
    ("post", "Printing, stationery and courier", "", True, r"STATIONER|\bPRINT(ING|ERS?|S)?\b|COURIER|BLUE ?DART|\bDTDC\b|DELHIVERY|INDIA ?POST|SPEED ?POST", ()),
    ("bank", "Bank and forex charges", "On accounts that receive or pay business money.", True, None, ("Bank fee", "Forex markup", "GST on charges")),
    ("travel", "Work travel", "Trips to clients or for work, not commuting or holidays.", True, None, ("Travel",)),
    ("fuel", "Fuel and vehicle", "Only the share of work trips.", True, None, ("Fuel",)),
    ("meals", "Meals with clients", "Not your own daily meals. Keep a note of who you met.", True, None, ()),
    ("cover", "Business insurance", "For example professional indemnity. Not life or family health insurance.", True, r"INDEMNITY|CYBER INSURANCE", ()),
    ("repairs", "Repairs and upkeep", "Of a work computer or office.", True, None, ()),
    ("members", "Professional memberships", "", True, None, ()),
    ("loan", "Interest on a business loan", "Only the interest. Paying back the loan itself is not a cost.", True, None, ()),
]
KEYS = {t[0]: t for t in TYPES}
# Salaries and TDS have a page of their own. A bank message is not proof enough for tax, and cash has its own rules.
CAN = "amount<0 AND acct_type<>'cash' AND statement_id IS NOT NULL AND (kind IN('expense','charge')) AND category<>'Salaries paid'"
# Someone who only earns a salary cannot deduct costs, and marking any would make the tax estimate treat them as a business
WHO = "root IN (SELECT root FROM v WHERE owner_kind='business' OR acct_type='current' OR category='Business income')"


def kind_of(t):
    """The type of cost a payment looks like, or the one the user chose for it."""
    if t["biz_type"]:
        return t["biz_type"]
    d = re.sub(r"\S*@\S*", " ", t["descr"].upper())  # "x@airtel" says which bank app was used, not what was bought
    return next((k for k, _, _, _, pat, _ in TYPES if pat and t["kind"] == "expense" and re.search(pat, d)), None) or next((k for k, *_, cats in TYPES if t["category"] in cats), None)


def checklist(c, start, end):
    """Every type of cost, with what is confirmed in this time and the payments that look like it, by payee. None if nobody here has a business."""
    if not c.execute(f"SELECT 1 FROM v WHERE {WHO}").fetchone():
        return None
    out = {k: {"key": k, "name": name, "note": note, "mixed": mixed, "found": {}, "done": [], "total": 0, "share": None if mixed else 100} for k, name, note, mixed, _, _ in TYPES}
    for t in c.execute(f"SELECT * FROM v WHERE {CAN} AND {WHO} ORDER BY date, id").fetchall():
        e = out.get(kind_of(t))
        if not e:
            continue
        if t["biz_ok"] and t["biz_pct"]:
            e["share"] = t["biz_pct"]  # the newest one is offered for the next payment
        if not start <= t["date"] <= end:
            continue
        if t["biz_ok"] and t["biz_pct"]:
            e["done"].insert(0, t)
            e["total"] += round(-t["amount"] * t["biz_pct"] / 100)
        elif not t["biz_ok"]:
            g = e["found"].setdefault((words(t["descr"]) or t["id"], t["owner"]), {"ids": [], "total": 0, "work": True})
            g["ids"].insert(0, t["id"])
            g["total"] -= t["amount"]
            g.update(name=t["descr"], date=t["date"], owner=t["owner_name"], account=f"{t['bank']} {t['last4']}", work=g["work"] and t["biz_pct"] == 100)
    for e in out.values():
        e["found"] = sorted(e["found"].values(), key=lambda g: -g["total"])
    return list(out.values())


def find(c, q, start, end):
    """Payments with all the typed words, newest first, that are not confirmed as business yet."""
    said = q.upper().split()
    if not said:
        return []
    like = " AND (instr(upper(descr), ?) OR instr(upper(note), ?))" * len(said)
    return c.execute(f"SELECT * FROM v WHERE {CAN} AND {WHO} AND NOT (biz_ok AND biz_pct) AND date BETWEEN ? AND ?{like} ORDER BY date DESC, id DESC LIMIT 200",
                     (start, end, *(x for w in said for x in (w, w)))).fetchall()


def names(c):
    """Who was paid, to complete what is typed in the search box."""
    return sorted({" ".join(w) for r in c.execute(f"SELECT DISTINCT descr FROM v WHERE {CAN} AND {WHO}") if (w := words(r["descr"]))})


def confirm(c, ids, key, pct):
    """`pct` 0 means personal: it is not suggested again."""
    if key not in KEYS or not 0 <= pct <= 100:
        raise ValueError("Enter the business share as a number from 1 to 100.")
    n = 0
    for i in ids:
        n += c.execute(f"UPDATE tx SET biz_pct=?, biz_ok=1, biz_type=?, src='user' WHERE id=? AND id IN (SELECT id FROM v WHERE {CAN} AND {WHO})", (pct, key if pct else "", i)).rowcount
    c.commit()
    return n
