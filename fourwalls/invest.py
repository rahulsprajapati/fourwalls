"""Investments: reading Zerodha and mutual fund files, holdings, gains, SIPs and net worth.
Money is paise. Units are millionths, because funds use 3 decimals and digital gold 4. Buys and sells here never count as spending: only the bank entry does."""
import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache

from . import reports
from .parse import parse_date, rupees, to_paise

UNIT = 1_000_000
# "metal" is bought and shown with shares but taxed differently. "gold" is only digital gold, and "coin" what was delivered from it.
ASSETS = {"stock": "Stocks and ETFs", "metal": "Gold or silver ETF, or gold bond", "mf": "Mutual funds", "gold": "Digital gold", "coin": "Physical gold", "other": "Other"}
# The three things to compare on the Investments page: (name, kinds of asset, bank category of the money put in)
GROUPS = {"equity": ("Shares and ETFs", ("stock", "metal", "other"), "Stocks"), "mf": ("Mutual funds", ("mf",), "Mutual fund / SIP"), "gold": ("Digital gold and coins", ("gold", "coin"), "Gold")}
TERMS = {"long": "Long term", "short": "Short term", "day": "Same day", "": "Not known"}
# shortcut: every fund is treated as an equity fund (12 months), except gold and silver funds. Debt funds have other rules, in tax.py.
MONTHS_FOR_LONG = {"stock": 12, "metal": 12, "mf": 12, "gold": 24, "coin": 24, "other": 24}
METAL_FUND = r"\b(GOLD|SILVER)\b"
# shortcut: a file without ISINs shows only the trading symbol, so the known ETFs are listed. SKYGOLD and GOLDIAM are companies. Add new ETFs here.
METAL_ETF = r"(GOLD|SILVER) ?(BEES|I?ETF|CASE|SHARE|ADD|HALF|1$)|^(SETF|HDFC|AXIS|KOTAK|LICMF|BSL|ABSL|Q|IDBI|IVZIN|TATA|E|UNION|GROWW|UTI|MO)(GOLD|SILVER)"


def units(text):
    """'1,250.125' -> 1250125000. Brackets mean minus. None if it is not a number."""
    s = re.sub(r"[,\s]", "", str(text or ""))
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    return round(Decimal(s) * UNIT) if re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)", s) else None


def asset(isin, name):
    n = name.upper()
    fund = re.search(r"\b(FUND OF|FOF|GROWTH|DIRECT|IDCW|SAVINGS)\b", n) or re.search(r"\bFUND\b", n) and not re.search(r"\bETF\b|EXCHANGE TRADED", n)
    if not isin.startswith("INE") and not fund and (n.startswith("SGB") or isin.startswith("INF") and re.search("GOLD|SILVER", n) or re.search(METAL_ETF, n)):
        return "metal"
    if (isin.startswith("INF") or not isin) and re.search(r"\b(FUND|GROWTH|DIRECT|IDCW)\b", n):
        return "mf"
    return "stock"


# ---------- reading files ----------

def read(doc):
    """{kind, source, holder, as_of, start, end, positions, trades, problem, skipped}, or None for any other kind of file."""
    return _cas(doc) or _gold(doc) or _tables(doc)


def _blank(kind, source):
    return {"kind": kind, "source": source, "holder": "", "as_of": None, "start": None, "end": None, "positions": [], "trades": [], "problem": "", "skipped": 0}


def _key(cell):
    return re.sub(r"[^a-z]", "", str(cell).lower())


def _tables(doc):
    trades, held = _blank("trades", "Zerodha"), _blank("holdings", "Zerodha")
    seen, unsure, unread = set(), [], 0
    for grid in doc.candidates:
        keys = None
        for r in grid:
            k = [_key(x) for x in r]
            if {"symbol", "tradedate", "tradetype", "quantity", "price"} <= set(k):
                keys, book = k, True
            elif ({"instrument", "qty", "avgcost"} <= set(k)) or ({"symbol", "averageprice"} <= set(k) and any(x.startswith("quantity") for x in k)):
                keys, book = k, False
            elif keys:
                d = dict(zip(keys, (str(x).strip() for x in r)))
                name, isin = d.get("symbol") or d.get("instrument") or "", d.get("isin", "")
                if not name:
                    continue
                if book:
                    real = d["tradetype"].lower() in ("buy", "sell")  # a note or total under the table is not a trade
                    if real and d.get("segment", "EQ").upper() not in ("EQ", "MF"):
                        trades["skipped"] += 1  # futures and options are business income, not investments
                        continue
                    day, qty, price = parse_date(d["tradedate"])[0], units(d["quantity"]), units(d["price"])
                    if not day or not qty or price is None:
                        unread += real
                        continue
                    side = -1 if d["tradetype"].lower().startswith("s") else 1
                    trades["trades"].append({"folio": "", "name": name, "isin": isin, "asset": asset(isin, name), "date": day.isoformat(), "qty": side * qty,
                                             "amount": round(Decimal(qty) * price * 100 / UNIT / UNIT), "ref": d.get("tradeid", ""), "descr": "Sell" if side < 0 else "Buy"})
                elif (isin or name) not in seen:
                    qty, avg = units(d.get("qty") or d.get("quantityavailable") or d.get("quantity")), units(d.get("avgcost") or d.get("averageprice"))
                    last, pnl = units(d.get("ltp") or d.get("previousclosingprice")), to_paise(d.get("pl") or d.get("unrealizedpl"))[0]
                    if qty is None or avg is None:
                        continue
                    seen.add(isin or name)
                    # Pledged shares are still owned but may be listed apart. The file's own profit figure shows which reading is right.
                    more = sum(units(v) or 0 for k2, v in d.items() if k2.startswith("quantitypledged"))
                    fits = [q for q in dict.fromkeys((qty, qty + more)) if last is not None and pnl is not None and abs(q * (last - avg) * 100 / UNIT / UNIT - pnl) <= 100 + q / UNIT]
                    if last is not None and pnl is not None and not fits:
                        unsure.append(name)
                    qty = fits[0] if fits else qty + more
                    if qty > 0:
                        worth = lambda p: None if p is None else round(Decimal(qty) * p * 100 / UNIT / UNIT)
                        held["positions"].append({"folio": "", "name": name, "isin": isin, "asset": asset(isin, name), "qty": qty, "cost": worth(avg), "value": worth(last), "opening": None})
    if trades["trades"]:
        days = [t["date"] for t in trades["trades"]]
        if unread:
            trades["problem"] = f"{unread} {'trade' if unread == 1 else 'trades'} in this file could not be read and {'is' if unread == 1 else 'are'} left out, because the date, quantity or price is not clear. Profit can be wrong without them."
        return {**trades, "start": min(days), "end": max(days), "as_of": max(days)}
    if held["positions"]:
        on = re.search(r"\bas (?:on|of)\s*:?\s*(\S+(?: \w+ \d{4})?)", doc.text, re.I)
        day = parse_date(on[1])[0] if on else None
        if unsure:
            held["problem"] = "The quantity, price and profit do not agree for " + ", ".join(unsure[:5]) + "."
        return {**held, "as_of": day and day.isoformat()}
    return None


_N = r"(\(?-?[\d,]+\.\d+\)?)"


def _cas(doc):
    """Detailed mutual fund statement (CAMS, KFintech or both together)."""
    if not re.search(r"\bfolio\b", doc.text, re.I) or not re.search(r"opening (unit balance|units)", doc.text, re.I):
        return None
    out, cur, folio = _blank("cas", "Mutual fund statement"), None, ""
    top = doc.text[:3000]
    who = re.search(r"^(?:investor|name)\s*:\s*(.{3,60})$", top, re.I | re.M)
    out["holder"] = who[1].strip() if who else ""
    if m := re.search(r"(\d{1,2}-[A-Za-z]{3}-\d{4})\s+to\s+(\d{1,2}-[A-Za-z]{3}-\d{4})", top, re.I):
        out["start"], out["end"] = (parse_date(x)[0].isoformat() for x in m.groups())
    schemes, wrong = [], []

    def new(name, isin=""):
        schemes.append({"folio": folio, "name": re.sub(r"\s+", " ", name).strip(" -"), "isin": isin, "opening": None, "closing": None, "cost": None, "value": None, "nav": None, "as_of": None, "demat": False, "moves": []})
        return schemes[-1]
    for line in (" ".join(x.split()) for x in doc.text.splitlines()):
        if m := re.search(r"\bFolio\s*(?:No\.?)?\s*:?\s*(\d[\d ]*(?:/ ?\d+)?)\s*(?:- (.+?) - Opening units)?", line, re.I):
            folio, cur = m[1].replace(" ", ""), None
            if m[2]:
                cur = new(m[2])
        if m := re.search(r"^(.+?)\s*-?\s*ISIN\s*:?\s*(IN[A-Z0-9]{10})\b", line):
            cur = new(re.sub(r"^\w{2,12}-(?=[A-Z])", "", re.sub(r"\((?:non-?)?demat\)", "", m[1], flags=re.I)), m[2])
            cur["demat"] = bool(re.search(r"\(demat\)", line, re.I))
        if not cur:
            continue
        if m := re.search(rf"opening (?:unit balance|units)\s*:?\s*{_N}", line, re.I):
            cur["opening"] = units(m[1])
        elif m := re.match(rf"(\d{{1,2}}-[A-Za-z]{{3}}-\d{{4}})\s+(.+?)\s+{_N}\s+{_N}\s+{_N}\s+{_N}$", line):
            day, amt, qty = parse_date(m[1])[0], units(m[3]), units(m[4])
            if day and amt is not None and qty:
                cur["moves"].append({"folio": folio, "name": cur["name"], "isin": cur["isin"], "asset": "mf", "date": day.isoformat(), "qty": qty, "amount": abs(round(Decimal(amt) * 100 / UNIT)), "ref": m[6], "descr": m[2]})
        if m := re.search(rf"closing (?:unit balance|units)\s*:?\s*{_N}", line, re.I):
            cur["closing"] = units(m[1])
        if m := re.search(rf"\bNAV on (\S+?)\s*:?\s*(?:INR|Rs\.?)?\s*{_N}", line, re.I):
            day = parse_date(m[1].rstrip(":"))[0]
            cur["as_of"], cur["nav"] = day and day.isoformat(), units(m[2])
        if m := re.search(rf"(?:market value|valuation)(?: on \S+)?\s*:?\s*(?:INR|Rs\.?)?\s*{_N}", line, re.I):
            cur["value"] = to_paise(m[1])[0]
        if m := re.search(rf"total cost value\s*:?\s*(?:INR|Rs\.?)?\s*{_N}", line, re.I):
            cur["cost"] = to_paise(m[1])[0]
    for s in schemes:
        if s["opening"] is None or s["closing"] is None or abs(s["opening"] + sum(m["qty"] for m in s["moves"]) - s["closing"]) > UNIT // 500:
            wrong.append(s["name"])
        if s["closing"] is None:
            continue
        if s["value"] is None and s["nav"] is not None:
            s["value"] = round(Decimal(s["closing"]) * s["nav"] * 100 / UNIT / UNIT)
        if s["cost"] is None and s["opening"] == 0 and all(m["qty"] > 0 for m in s["moves"]):
            s["cost"] = sum(m["amount"] for m in s["moves"])
        out["positions"].append({k: s[k] for k in ("folio", "name", "isin", "cost", "value", "opening", "as_of", "demat")} | {"asset": "mf", "qty": s["closing"]})
        out["trades"] += s["moves"]
    if not out["positions"]:
        return None
    if wrong:
        out["problem"] = "The units do not add up for " + ", ".join(wrong[:5]) + "."
    out["as_of"] = out["end"] or max((p["as_of"] for p in out["positions"] if p["as_of"]), default=None)
    return out


def _gold(doc):
    """SafeGold's statement of digital gold, which covers its partners' apps such as Tickertape. Each app has its own running balance."""
    out, last, moved, wrong, unknown = _blank("safegold", "SafeGold"), {}, {}, 0, []
    for grid in doc.candidates:
        keys = None
        for r in grid:
            k = [_key(x) for x in r]
            if {"date", "transactiontype", "particulars", "goldgrams", "closingbalancegrams"} <= set(k):
                keys = k
            elif keys and any(r):
                d = dict(zip(keys, (str(x).strip() for x in r)))
                day, qty, left, kind = parse_date(d["date"])[0], units(d["goldgrams"]), units(d["closingbalancegrams"]), d["transactiontype"].upper()
                if not day or not qty or left is None:
                    wrong += 1
                    continue
                qty, app, sign = abs(qty), d.get("distributor", ""), -1 if re.search(r"\bS[EO]LL?D?\b|DELIVER|REDE|SENT|DEBIT", kind) else 1
                before = last.get(app, (left - sign * qty,))[0]
                last[app] = (left, last[app][1] if app in last else before)
                if abs(left - before + sign * qty) <= UNIT // 1000:  # the balance knows better than the wording
                    sign = -sign
                elif abs(left - before - sign * qty) > UNIT // 1000:
                    wrong += 1
                paid = re.search(r"\bfor (?:₹|Rs\.?|INR) ?([\d,]+(?:\.\d+)?)", d["particulars"], re.I)
                if "TRANSFER" in kind:  # between the owner's own apps, so both sides are in the file
                    moved[d.get("transactionid")] = moved.get(d.get("transactionid"), 0) + sign * qty
                    continue
                if sign < 0 and re.search("DELIVER|REDE", kind):
                    what, amount = "Delivery", 0
                elif sign > 0 and re.search("GIFT|REWARD|BONUS", kind):
                    what, amount = "Gift", 0  # nothing was paid for it
                elif paid and re.search(r"BUY|BOUGHT|PURCHASE|SIP" if sign > 0 else r"SELL|SOLD", kind):
                    what, amount = "Buy" if sign > 0 else "Sell", to_paise(paid[1])[0]
                else:
                    unknown.append(d["transactiontype"][:40])
                    continue
                out["trades"].append({"folio": "", "name": "Digital gold", "isin": "", "asset": "gold", "date": day.isoformat(), "qty": sign * qty, "amount": amount, "ref": d.get("transactionid", ""), "descr": what})
    if not out["trades"]:
        return None
    if wrong:
        out["problem"] += f"The balance does not follow in {wrong} {'row' if wrong == 1 else 'rows'}. "
    if unknown or any(abs(x) > UNIT // 1000 for x in moved.values()):
        out["problem"] += "Some entries are left out because Fourwalls does not know them: " + ", ".join(dict.fromkeys(unknown or ["a transfer with only one side"])) + "."
    days = [t["date"] for t in out["trades"]]
    out.update(start=min(days), end=max(days), as_of=max(days))
    out["positions"] = [{"folio": "", "name": "Digital gold", "isin": "", "asset": "gold", "qty": sum(x[0] for x in last.values()), "cost": None, "value": None, "opening": max(0, sum(x[1] for x in last.values()))}]
    return out


def is_profit_report(doc):
    """A broker's profit and loss file. It is not read, because the tradebook has the same sales with their dates."""
    return bool(re.search(r"\bP ?& ?L (?:statement|report)|\btax ?P ?& ?L\b|profit (?:and|&) loss", doc.text, re.I)) or any({"symbol", "buyvalue", "sellvalue"} <= {_key(x) for x in r} for g in doc.candidates for r in g)


# ---------- saving ----------

def save(c, got, file, entity, digest, as_of=None):
    if c.execute("SELECT 1 FROM invest_files WHERE hash=?", (digest,)).fetchone():
        raise ValueError("This exact file has already been imported.")
    day = as_of or got["as_of"]
    if not day or date.fromisoformat(day) > date.today() + timedelta(days=1):
        raise ValueError("Enter the date of these holdings. It cannot be in the future.")
    fid = c.execute("INSERT INTO invest_files(entity_id,kind,source,file,hash,as_of,start,end,problem,imported_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (entity, got["kind"], got["source"], file, digest, day, got["start"], got["end"], got["problem"], datetime.now().isoformat(timespec="seconds"))).lastrowid
    c.executemany("INSERT INTO positions(file_id,folio,name,isin,asset,qty,cost,value,opening,as_of,demat) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  [(fid, p["folio"], p["name"], p["isin"], p["asset"], p["qty"], p["cost"], p["value"], p["opening"], p.get("as_of") or day, int(p.get("demat", False))) for p in got["positions"]])
    _add(c, fid, got["trades"])
    c.commit()
    return len(got["trades"]) or len(got["positions"])


def _add(c, fid, trades):
    c.executemany("INSERT INTO trades(file_id,folio,name,isin,asset,date,qty,amount,ref,descr) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  [(fid, t["folio"], t["name"], t["isin"], t["asset"], t["date"], t["qty"], t["amount"], t["ref"], t["descr"]) for t in trades])


def drop(c, fid):
    for t in ("trades", "positions"):
        c.execute(f"DELETE FROM {t} WHERE file_id=?", (fid,))
    c.execute("DELETE FROM invest_files WHERE id=? AND kind<>'gold'", (fid,))
    c.commit()


def add_gold(c, entity, day, grams, amount, sell=False):
    """Gold bought in an app that gives no statement, so the grams are typed in."""
    qty = units(grams)
    if not qty or qty < 0 or amount <= 0 or day > date.today().isoformat():
        raise ValueError("Enter the grams and the amount, with a date that is not in the future.")
    f = c.execute("SELECT id FROM invest_files WHERE entity_id=? AND kind='gold'", (entity,)).fetchone()
    fid = f[0] if f else c.execute("INSERT INTO invest_files(entity_id,kind,source,file,as_of,imported_at) VALUES(?,'gold','Digital gold','Entered by hand',?,?)", (entity, day, day)).lastrowid
    _add(c, fid, [{"folio": "", "name": "Digital gold", "isin": "", "asset": "gold", "date": day, "qty": -qty if sell else qty, "amount": amount, "ref": "", "descr": "Sell" if sell else "Buy"}])
    c.commit()


# ---------- holdings and gains ----------

_OWNER = "SELECT x.*, f.kind, f.source, f.as_of AS file_as_of, o.id AS owner, o.name AS owner_name, COALESCE(o.parent,o.id) AS root FROM {} x JOIN invest_files f ON f.id=x.file_id JOIN entities e ON e.id=f.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) AND o.staff=0"


def _sorted_out(c, rows):
    """Kite's files have no ISIN and Console's do, so one ETF could look like two things. The ISIN from any file is used for all, and the kind is worked out from it."""
    isins = {}
    for table in ("trades", "positions"):
        for name, isin in c.execute(f"SELECT DISTINCT upper(x.name), x.isin FROM {table} x JOIN invest_files f ON f.id=x.file_id WHERE f.kind IN('trades','holdings') AND x.isin<>''"):
            isins.setdefault(name, set()).add(isin)
    for r in map(dict, rows):
        if r["kind"] in ("trades", "holdings"):
            known = isins.get(r["name"].upper(), ())
            r["isin"] = r["isin"] or (next(iter(known)) if len(known) == 1 else "")
            r["asset"] = asset(r["isin"], r["name"])
        yield r


def _trades(c):
    """Every buy and sell once. Files may overlap, so for each distinct row the file that lists it most often decides how many there are."""
    per = {}
    for t in _sorted_out(c, c.execute(_OWNER.format("trades") + " ORDER BY x.date, x.id").fetchall()):
        k = (t["owner"], t["kind"], t["folio"], t["isin"] or t["name"].upper(), t["date"], t["qty"], t["amount"], t["ref"])
        per.setdefault(k, {}).setdefault(t["file_id"], []).append(t)
    rows = [t for files in per.values() for t in max(files.values(), key=len)]
    known = [t for t in rows if t["kind"] == "safegold"]
    for t in [t for t in rows if t["kind"] == "gold"]:  # typed in earlier, and now in a statement too
        if same := next((x for x in known if x["root"] == t["root"] and x["date"] == t["date"] and x["qty"] * t["qty"] > 0 and abs(x["amount"] - t["amount"]) <= max(100, t["amount"] // 100)), None):
            known.remove(same)
            rows.remove(t)
    return sorted(rows, key=lambda t: (t["date"], t["id"]))


def _later(day, months):
    y, m = divmod(day.month - 1 + months, 12)
    y, m = day.year + y, m + 1
    return date(y, m, min(day.day, (date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)).day))


def _take(lots, qty):
    """Removes units from the oldest lots. Yields (units, cost or None, date or None)."""
    while qty > 0 and lots:
        lot = lots[0]
        n = min(qty, lot["qty"])
        cost = None if lot["cost"] is None else round(Decimal(lot["cost"]) * n / lot["qty"])
        yield n, cost, lot["date"]
        qty -= n
        lot["qty"] -= n
        if cost is not None:
            lot["cost"] -= cost
        if not lot["qty"]:
            lots.pop(0)
    if qty > 0:
        yield qty, None, None


def gains(c):
    """(sales, lots). First bought is first sold, as Indian tax rules require. Shares bought and sold on one day are matched to each other first.
    shortcut: no brokerage or other charges, and no bonus or split (the units are compared with the holdings file instead). Both matter for tax."""
    books = {}
    for t in _trades(c):
        books.setdefault((t["owner"], "gold" if t["asset"] == "gold" else t["kind"], t["folio"], t["isin"] or t["name"].upper()), []).append(t)
    opening = {}
    for p in c.execute(_OWNER.format("positions") + " WHERE x.opening>0 ORDER BY f.start DESC"):  # the earliest statement is written last
        opening[(p["owner"], "cas", p["folio"], p["isin"] or p["name"].upper())] = p["opening"]
    sales, lots = [], {}
    for k, ts in books.items():
        have, coins = [{"qty": opening[k], "cost": None, "date": None}] if k in opening else [], []
        for day in dict.fromkeys(t["date"] for t in ts):
            today = [t for t in ts if t["date"] == day]
            buys = [{"qty": t["qty"], "cost": t["amount"], "date": day} for t in today if t["qty"] > 0]
            if today[0]["asset"] not in ("stock", "metal"):
                have, buys = have + buys, []
            for t in today:
                if t["qty"] > 0:
                    continue
                if t["descr"] == "Delivery" and t["kind"] == "safegold":  # still owned, with the same cost and date. shortcut: a later sale of the coins has to be added on the Tax page
                    coins += [{"qty": n, "cost": cost, "date": bought} for n, cost, bought in _take(have, -t["qty"])]
                    continue
                left, sold = -t["qty"], []
                same = min(left, sum(b["qty"] for b in buys))
                sold += [("day", *x) for x in _take(buys, same)] if same else []
                for n, cost, bought in _take(have, left - same) if left > same else []:
                    # Held for more than the limit, so the first long-term day is the one after the anniversary
                    long = bought and date.fromisoformat(day) > _later(date.fromisoformat(bought), 24 if t["asset"] == "mf" and re.search(METAL_FUND, t["name"].upper()) else MONTHS_FOR_LONG[t["asset"]])
                    sold.append(("" if not bought else "long" if long else "short", n, cost, bought))
                got, rest = t["amount"], left
                for term, n, cost, bought in sold:
                    part = round(Decimal(got) * n / rest)
                    got, rest = got - part, rest - n
                    sales.append({**{x: t[x] for x in ("owner", "owner_name", "root", "name", "asset", "date")}, "qty": n, "proceeds": part, "cost": cost, "bought": bought,
                                  "gain": None if cost is None else part - cost, "term": term})
            have += buys
        for key, what, parts in ((k, {}, have), ((*k[:3], "PHYSICAL GOLD"), {"name": "Physical gold", "asset": "coin"}, coins)):
            if parts or not what:
                lots[key] = {**ts[-1], **what, "parts": parts, "qty": sum(x["qty"] for x in parts), "cost": None if any(x["cost"] is None for x in parts) else sum(x["cost"] for x in parts)}
    return sorted(sales, key=lambda s: s["date"], reverse=True), lots


def holdings(c, gold_price=None, gold_on=None):
    """What each person holds now, from the newest file of each kind."""
    _, lots = gains(c)
    out, brokers = [], {}
    for p in _sorted_out(c, c.execute(_OWNER.format("positions") + " WHERE f.kind='holdings' AND f.id=(SELECT g.id FROM invest_files g JOIN entities z ON z.id=g.entity_id WHERE g.kind='holdings' AND g.source=f.source "
                       "AND COALESCE(z.merged_into,z.id)=o.id ORDER BY g.as_of DESC, g.id DESC LIMIT 1)").fetchall()):
        out.append(p)
        brokers.setdefault(p["owner"], set()).add(p["isin"])
    listed = set(brokers) | {r[0] for r in c.execute("SELECT COALESCE(e.merged_into,e.id) FROM invest_files f JOIN entities e ON e.id=f.entity_id WHERE f.kind='holdings'")}
    newest = {}
    for p in c.execute(_OWNER.format("positions") + " WHERE f.kind='cas' ORDER BY x.as_of, x.id"):
        newest[(p["owner"], p["folio"], p["isin"] or p["name"].upper())] = dict(p)
    # Funds held in demat form are in the broker's list too, and count once
    out += [p for p in newest.values() if p["qty"] > 0 and not (p["demat"] and p["isin"] in brokers.get(p["owner"], ()))]
    for lot in lots.values():
        if lot["qty"] <= 0 or lot["kind"] == "cas" or (lot["kind"] == "trades" and lot["owner"] in listed):
            continue
        worth = round(Decimal(lot["qty"]) * gold_price / UNIT) if lot["asset"] in ("gold", "coin") and gold_price else None
        out.append({**lot, "value": worth, "as_of": gold_on if worth is not None else lot["date"]})
    for p in out:
        p["gain"] = None if p["value"] is None or p["cost"] is None else p["value"] - p["cost"]
        p["pct"] = round(100 * p["gain"] / p["cost"], 1) if p["gain"] is not None and p["cost"] else None
    return sorted(out, key=lambda p: (p["root"], p["owner"], list(ASSETS).index(p["asset"]), -(p["value"] or 0)))


def overview(held, sales):
    """One row for each group that is owned or was sold. `gain` counts only holdings with a known cost and value, and `unknown` says how many have not."""
    out = []
    for key, (name, assets, _) in GROUPS.items():
        now, sold = [p for p in held if p["asset"] in assets], [s for s in sales if s["asset"] in assets]
        if not now and not sold:
            continue
        both = [p for p in now if p["gain"] is not None]
        cost, gain = sum(p["cost"] for p in both), sum(p["gain"] for p in both)
        out.append({"key": key, "name": name, "invested": sum(p["cost"] or 0 for p in now), "value": sum(p["value"] or 0 for p in now), "gain": gain if both else None, "pct": 100 * gain / cost if cost else None,
                    "unknown": len(now) - len(both), "sold": sum(s["gain"] or 0 for s in sold) if sold else None, "unsold": sum(s["gain"] is None for s in sold)})
    return out


def problems(c):
    """[(key, title, detail)] where the files disagree or something is missing."""
    out, (sales, lots) = [], gains(c)
    for s in sales:
        if s["cost"] is None and s["asset"] != "mf":
            out.append((f"nobuy-{s['owner']}-{s['name']}-{s['date']}", f"{s['name']}: the purchase of {show(s['qty'])} sold on {reports._day(s['date'])} is missing", "Import older tradebooks. Until then the gain is not known."))
    book = {(x["owner"], x["isin"] or x["name"].upper()): x for x in lots.values() if x["kind"] == "trades"}
    named = {(x["owner"], x["name"].upper()): x for x in book.values()}
    for p in holdings(c):
        t = p["kind"] == "holdings" and (book.get((p["owner"], p["isin"])) or named.get((p["owner"], p["name"].upper())))
        if t and t["date"] <= p["as_of"] and t["qty"] != p["qty"]:
            out.append((f"units-{p['owner']}-{p['name']}-{p['qty']}-{t['qty']}", f"{p['name']}: {show(p['qty'])} held, but the tradebook leads to {show(t['qty'])}", "A tradebook may be missing, or there was a bonus, split or transfer. Gains for it may be wrong."))
    for p in _sorted_out(c, c.execute(_OWNER.format("positions").replace("SELECT x.*", "SELECT x.*, f.start") + " WHERE f.kind='safegold' AND x.opening>0").fetchall()):
        if sum(t["qty"] for t in _trades(c) if t["asset"] == "gold" and t["owner"] == p["owner"] and t["date"] < p["start"]) < p["opening"] - UNIT // 1000:
            out.append((f"gold-{p['owner']}-{p['start']}", f"Gold bought before {reports._day(p['start'])} is missing", f"The SafeGold statement starts with {show(p['opening'])} g. Add the statements for the earlier years, so that your gold and its cost are right."))
    for s in sips(c):
        if s["state"] == "missed":
            out.append((f"sip-{s['account_id']}-{s['next']}-{s['amount']}", f"No SIP payment of ₹{rupees(s['amount'])} around {reports._day(s['next'])}", f"{s['name']} from {s['account']}. It may have been stopped, or the payment failed."))
    return out


def show(qty):
    return f"{Decimal(qty) / UNIT:,.6f}".rstrip("0").rstrip(".")


# ---------- SIPs ----------

@lru_cache(maxsize=50_000)
def words(descr):
    """A description without its dates and numbers, so that the same payment looks the same each month."""
    d = re.sub(r"\b\w*\d\w*\b", " ", descr.upper())
    d = re.sub(r"\b(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(UARY|RUARY|CH|IL|E|Y|UST|T|TEMBER|OBER|EMBER)?\b", " ", d)
    return " ".join(re.findall(r"[A-Z]+", d))


def sips(c, today=None):
    """Monthly investments found in bank entries, each with its next date and whether the purchase is in an imported file."""
    today, groups = today or date.today(), {}
    for t in c.execute("SELECT * FROM v WHERE kind='investment' AND amount<0 AND acct_type NOT IN('cash') ORDER BY date, id"):
        groups.setdefault((t["account_id"], words(t["descr"]), t["amount"]), []).append(t)
    bought = [t for t in _trades(c) if t["qty"] > 0]
    out = []
    for (account, _, amount), ts in groups.items():
        last = ts[-1]
        months = {t["date"][:7] for t in ts}
        if not re.search(r"\bSIP\b", last["descr"], re.I) and len(months) < 2:
            continue
        day = date.fromisoformat(last["date"])
        due = _later(day, 1)
        # A gap counts as missed only when a statement covers the days it should have been in
        covered = c.execute("SELECT 1 FROM statements WHERE account_id=? AND start<=? AND end>=?", (account, due.isoformat(), (due + timedelta(days=7)).isoformat())).fetchone()
        ended = (today - due).days > 75
        hit = next((t for t in bought if t["owner"] in (last["owner"], last["root"]) and abs(t["amount"] + amount) <= max(-amount // 100, 100)
                    and -1 <= (date.fromisoformat(t["date"]) - day).days <= 6), None)
        if hit:
            bought.remove(hit)
        out.append({"account_id": account, "account": f"{last['bank']} {last['last4']}", "owner": last["owner"], "owner_name": last["owner_name"], "root": last["root"], "name": last["descr"], "amount": -amount, "day": day.day,
                    "last": last["date"], "tx": last["id"], "next": due.isoformat(), "count": len(ts), "state": "ended" if ended else "missed" if covered else "late" if due < today else "due", "category": last["category"],
                    "fund": hit and hit["name"]})
    return sorted(out, key=lambda s: s["day"])


def gold_waiting(c):
    """Gold payments in the bank with no grams entered yet."""
    have = Counter((t["owner"], t["date"], t["amount"]) for t in _trades(c) if t["kind"] == "gold" and t["qty"] > 0)
    listed, out = [t for t in _trades(c) if t["kind"] == "safegold" and t["descr"] == "Buy"], []
    for t in c.execute("SELECT * FROM v WHERE kind='investment' AND category='Gold' AND amount<0 AND acct_type<>'cash' ORDER BY date").fetchall():
        k = (t["owner"], t["date"], -t["amount"])
        if have[k]:
            have[k] -= 1
        elif hit := next((x for x in listed if x["root"] == t["root"] and abs(x["amount"] + t["amount"]) <= 100 and abs((date.fromisoformat(x["date"]) - date.fromisoformat(t["date"])).days) <= 5), None):
            listed.remove(hit)
        else:
            out.append(t)
    return out


# ---------- net worth ----------

def net_worth(c, held):
    """One row per person, business and HUF. Uses the latest figure Fourwalls has for each account."""
    rows = {}
    row = lambda i, name, root: rows.setdefault(i, {"id": i, "name": name, "root": root, "bank": 0, "cash": 0, "invested": 0, "other": 0, "cards": 0, "loans": 0})
    unknown = []
    # A bill marked paid by hand is still owed here until a bank statement shows the money leaving, or it would be counted twice
    bills = {(b["bank"].upper(), b["last4"]): b for b in reports.dues(c)}
    for a in reports.accounts(c):
        if a["type"] == "deel":
            continue
        r = row(a["owner"], a["owner_name"], a["root"])
        if a["type"] == "card":
            b = bills.get((a["bank"].upper(), a["last4"]))
            owed = 0 if b and b["seen"] else b["total_due"] if b else -(reports.balance(c, a, "9999-12-31") or 0)
            r["cards"] -= owed
            continue
        v = reports.balance(c, a, "9999-12-31")
        if v is None:
            unknown.append(f"{a['bank']} {a['last4']}")
        r["cash" if a["type"] == "cash" else "bank"] += v or 0
    for p in held:
        if p["value"] is None:
            unknown.append(p["name"])
        row(p["owner"], p["owner_name"], p["root"])["invested"] += p["value"] or 0
    for x in others(c):
        row(x["owner"], x["owner_name"], x["root"])["loans" if x["amount"] < 0 else "other"] += x["amount"]
    for r in rows.values():
        r["total"] = sum(r[k] for k in ("bank", "cash", "invested", "other", "cards", "loans"))
    return sorted(rows.values(), key=lambda r: (r["root"], r["id"] != r["root"], r["id"])), unknown


def others(c):
    return [dict(r) for r in c.execute("SELECT x.*, o.id AS owner, o.name AS owner_name, COALESCE(o.parent,o.id) AS root FROM others x JOIN entities e ON e.id=x.entity_id JOIN entities o ON o.id=COALESCE(e.merged_into,e.id) AND o.staff=0 ORDER BY x.amount<0, x.name")]
