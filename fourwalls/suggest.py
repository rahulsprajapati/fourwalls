"""Suggests categories for payments left in "Other": first from what the user chose before, then from the model built into macOS.
The model runs on this Mac with its network access blocked. It only picks from a list, and nothing is saved until the user accepts it."""
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import ledger
from .messages import ROOT

SOURCE, BUILT = Path(__file__).parent / "reader/suggest.swift", ROOT / ".build"
OFFLINE = ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
CHOICES = [k for k in ledger.CATEGORIES[:ledger.CATEGORIES.index("Other")] if k not in ("Salaries paid", "Untracked cash")]
UNSURE = "Not sure"
MOST, BATCH = 120, 12  # payees looked at in one go, and per visit of the progress page
RULES = f"""You sort payments from Indian bank statements into categories, from the name of who was paid.
Food: restaurants, cafes, sweets, food delivery. Groceries: vegetables, milk, meat, supermarkets. Utilities: electricity, gas, phone, internet, TV. Travel: taxis, buses, flights, hotels, tolls, parking. Health: doctors, medicines, glasses, gyms. Shopping: clothes, shoes, electronics, furniture, jewellery, beauty. Entertainment: films, games, parks. Subscriptions: monthly media and apps. Software: work tools and web hosting.
Answer "{UNSURE}" when the name is only a person's name, a number, or a trading firm that does not say what it sells."""
NOISE = set("UPI POS IMPS NEFT RTGS ACH NACH ECS BBPS P2A P2M PAYMENT PAY PAID FROM PHONE VIA REF IN INDIA LTD PVT DR CR TO BY YBL PAYTM OKAXIS OKSBI OKICICI OKHDFC HDFCBANK HDFC ICICI SBI SBIN KVB AND THE".split())


def words(descr):
    """The words that name who was paid, without bank codes, UPI handles and reference numbers."""
    d = re.sub(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", " ", descr.upper())
    return _names(re.sub(r"[^\s/-]*@[A-Z0-9.]*", " ", d)) or _names(re.sub(r"@[A-Z0-9.]*", " ", d))  # a UPI ID counts only when there is no name


def _names(d):
    return tuple(dict.fromkeys(w for w in re.findall(r"[A-Z0-9]*[A-Z][A-Z0-9]*", d) if len(w) > 1 and w not in NOISE and not re.search(r"\d{4}", w)))


def unsorted(c):
    """Family payments nobody has sorted yet, one entry per payee, the largest first."""
    found = {}
    for t in c.execute("SELECT id, date, descr, amount FROM v WHERE kind='expense' AND category='Other' AND src='auto' AND amount<0 AND acct_type<>'cash' ORDER BY date DESC").fetchall():
        key = words(t["descr"])
        g = found.setdefault(key or t["id"], {"words": key, "name": " ".join(key) or t["descr"], "ids": [], "descrs": [], "total": 0, "last": t["date"]})
        g["ids"].append(t["id"])
        g["descrs"].append(t["descr"])
        g["total"] -= t["amount"]
    return sorted(found.values(), key=lambda g: -g["total"])


CHANNEL = re.compile(r"^(?:(?:UPI|NEFT|IMPS|RTGS|NACH|ACH|ECS|BBPS|POS|MMT|INF|BIL|VPS|P2A|P2M|BY TRANSFER|TO TRANSFER|BY CLEARING|DR|CR|D|C)\b[\s/:-]*)+", re.I)
CASH = re.compile(r"^(?:ATW|NWD|EAW)\b", re.I)
SHORT = set("GST CGST SGST IGST TDS TCS EMI ATM HUF SIP LIC FCY SBI HDFC ICICI BOB UPI NEFT IMPS RTGS INR USD EUR GBP LLP CA TV FY".split())


def clear(descr):
    """The bank's text without its codes and numbers: "UPI-CITY CAFE-CAFE@OKBANK-6324" is "City Cafe". For reading only, never for matching."""
    d = re.sub(r"\b[A-Z]{4}0[A-Z0-9]{6}\b|[^\s/-]*@\S*?(?=[\s/-]|$)", " ", descr)
    cash, left = CASH.match(d), CHANNEL.sub("", d)
    coded = cash or left != d
    d = CASH.sub("ATM ", d) if cash else left
    d = re.sub(r"[-/|:_]+", " ", d) if coded else re.sub(r"\b[A-Z]*\d{6,}\w*", " ", d)
    out = []
    for w in d.split():
        digits = sum(x.isdigit() for x in w)
        if coded and (digits >= 4 and not re.fullmatch(r"20\d\d", w) or w.isdigit() and len(w) < 4 or not re.search(r"\w", w) or digits > 1 and len(w) > 6):
            continue
        if not out or w.upper() != out[-1].upper():
            out.append(w)
    if coded and len(out) > 1 and out[-1].upper() == "UPI":
        out.pop()
    if not any(re.search(r"[A-Za-z]{2}", w) for w in out):
        handle = re.search(r"\b([a-z]{4,})@", descr, re.I)
        return handle[1].capitalize() if handle else descr
    text = " ".join(out)
    if text.isupper() or text.islower():
        text = " ".join(w.upper() if re.sub(r"\W", "", w).upper() in SHORT else w.capitalize() for w in out)
    return text.strip(" -/|:")


def learn(c, descrs, category):
    """Remembers a payee's category for later payments, if one piece of the bank's text names that payee and nothing more."""
    c.executemany("DELETE FROM rules WHERE biz_pct IS NULL AND instr(upper(?), upper(pattern))", [(d,) for d in descrs])
    key, d = words(descrs[0]), descrs[0].upper()
    if not key or key[0] not in d or key[-1] not in d:
        return
    name = d[d.index(key[0]):d.rindex(key[-1]) + len(key[-1])]
    if len(name) >= 4 and words(name) == key and all(name in x.upper() for x in descrs):
        c.execute("INSERT INTO rules(pattern,kind,category,biz_pct) VALUES(?,'expense',?,NULL) ON CONFLICT(pattern) DO NOTHING", (name, category))


def chosen(c):
    """{payee's words: (category, a transaction)} from payments the user sorted by hand."""
    seen = {}
    for t in c.execute(f"SELECT id, descr, category FROM v WHERE src='user' AND kind='expense' AND category IN ({','.join('?' * len(CHOICES))}) ORDER BY id DESC", CHOICES).fetchall():
        if key := words(t["descr"]):
            seen.setdefault(key, []).append((t["category"], t["id"]))
    return {k: (top := Counter(cat for cat, _ in v).most_common(1)[0][0], next(i for cat, i in v if cat == top)) for k, v in seen.items()}


def alike(key, past):
    """[(how alike from 0 to 1, words, category, a transaction)], best first."""
    a = set(key)
    return sorted(((len(a & set(k)) / len(a | set(k)), k, *v) for k, v in past.items() if a & set(k)), key=lambda x: -x[0])[:3]


def remember(groups, past):
    """Fills in what the user's own choices already answer. Gives back the groups that are still open."""
    left = []
    for g in groups:
        g.update(category=None, like=None, same=False)
        near = alike(g["words"], past)
        if near and near[0][0] >= 0.5:
            g.update(category=near[0][2], like=(" ".join(near[0][1]), near[0][3]), same=near[0][0] == 1)
        elif g["words"]:
            examples = "".join(f"{' '.join(k)}: {cat}\n" for score, k, cat, _ in near if score >= 0.3)
            g["prompt"] = (f"The user sorted these before:\n{examples}\n" if examples else "") + "Payment to: " + g["name"]
            left.append(g)
    return left


def build():
    exe = BUILT / f"suggest-{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]}"
    if exe.exists():
        return exe
    if sys.platform != "darwin":
        raise ValueError("The AI needs a Mac.")
    BUILT.mkdir(exist_ok=True)
    try:
        r = subprocess.run(["swiftc", "-O", "-o", str(exe) + ".new", str(SOURCE)], capture_output=True, text=True, timeout=120)
    except FileNotFoundError as e:
        raise ValueError("Apple's Command Line Tools are needed for the AI. Install them with: xcode-select --install") from e
    if r.returncode:
        raise ValueError("The AI could not be set up. It needs macOS 26 or later and up-to-date Command Line Tools.")
    Path(str(exe) + ".new").replace(exe)
    return exe


def ask(groups):
    """The model's category for each group, or None where it is not sure."""
    return [x if x in CHOICES else None for x in pick([(RULES, [*CHOICES, UNSURE], g["prompt"]) for g in groups])]


def pick(questions, text=False):
    """The model's answer to each (instructions, choices, question), always one of its choices, or None."""
    items = [{"id": i, "instructions": rules, "choices": choices, "prompt": q, "text": text} for i, (rules, choices, q) in enumerate(questions)]
    try:
        r = subprocess.run([*OFFLINE, str(build())], input=json.dumps({"items": items}), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as e:
        raise ValueError("The AI took too long to answer.") from e
    rows = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{")]
    if any("error" in x for x in rows):
        raise ValueError("The AI is not ready on this Mac. Turn on Apple Intelligence in System Settings, wait for it to download, and try again.")
    if len(rows) < len(items):
        raise ValueError("The AI stopped before it finished.")
    said = {x["id"]: x.get("answer") for x in rows}
    return [next((k for k in i["choices"] if k.lower() == (said.get(i["id"]) or "").strip(" .\n").lower()), None) for i in items]


def accept(c, ids, category):
    """Counts as sorted by hand, so it is learned from. Business use is left as it is, still to be confirmed."""
    if category not in [*CHOICES, "Other"]:
        raise ValueError("Choose a category from the list.")
    c.executemany("UPDATE tx SET category=?, src='user' WHERE id=? AND kind='expense' AND category='Other' AND src='auto'", [(category, i) for i in ids])
