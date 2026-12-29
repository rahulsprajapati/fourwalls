"""Reads a PDF from places the user pointed at on its pages. Positions are fractions of the page, so page size does not matter."""
import re

from .parse import UNDATED_TAX, ANYDATE, TIME_RE, Statement, _facts, empty, parse_date, read_grid, score, signature, to_paise
from .readers import _lines

FIELDS = {"holder": "Account holder's name", "number": "Account or card number", "period": "Statement dates", "opening": "Opening or previous balance", "closing": "Closing balance",
          "total_due": "Card: total due", "min_due": "Card: minimum due", "due_date": "Card: payment due date"}
HEAD = ["fourwalls template"]
MONEY = ("debit", "credit", "amount", "drcr", "balance")
NUMBER = re.compile(r"[+-]?\(?(?:₹|Rs\.?|INR)?\s?-?\d[\d,]*(?:\.\d{1,2})?\)?(?:\s?(?:cr|dr|c|d)\b)?", re.I)


def _date(text, until=None):
    """The first date in a cell. A box is often drawn over the serial number or a second date as well."""
    words = text.split()
    return next((d for i in range(len(words)) if (d := parse_date(" ".join(words[i:]), until)[0])), None)


def cells(doc, columns):
    """Each page's lines as (middle, height, words cut into the columns, all letters on the line)."""
    roles, pages = list(columns), []
    for width, _, words in doc.pages:
        page = []
        for mid, line in _lines(words):
            row = [""] * len(roles)
            for w in line:
                over = [min(w["x1"] / width, columns[r][1]) - max(w["x0"] / width, columns[r][0]) for r in roles]
                if max(over) > 0:
                    at = over.index(max(over))
                    row[at] = (row[at] + " " + w["text"]).strip()
            page.append((mid, line[0]["bottom"] - line[0]["top"], row, re.sub(r"[^a-z]", "", " ".join(w["text"] for w in line).lower())))
        pages.append(page)
    return pages


def _split(first, lines, second, above, centred):
    """How many of the loose lines between two dates belong to the first date."""
    mids = [first["mid"], *(m for m, _ in lines), second["mid"]]
    gaps = [b - a for a, b in zip(mids, mids[1:])]
    widest = gaps.index(max(gaps))
    if all(g * 1.25 < gaps[widest] for i, g in enumerate(gaps) if i != widest):
        return widest
    return min(above, len(lines)) if centred else len(lines)  # evenly spaced: text centred on its date has as many lines below as above


def _grid(doc, columns, card=False, until=None):
    """(table rows, the heading above the first transaction, which later recognises the same layout)"""
    roles, heading = list(columns), ""
    date, desc = roles.index("date"), roles.index("desc")
    pages, between = [], []  # between: (date, description lines, next date), to be divided once the whole file is known
    for lines in cells(doc, columns):
        rows, now, loose, last, above, skip = [], None, [], 0, [], False
        for n, (mid, tall, row, letters) in enumerate(lines):
            if skip:  # already joined to the line before
                skip, last = False, mid
                continue
            near, last = mid - last <= 2.2 * tall + 6, mid
            if now and not near:
                now["tail"], now, loose = loose, None, []
            day, following = _date(row[date], until), lines[n + 1][2] if n + 1 < len(lines) else None
            if not day and row[date] and following and re.fullmatch(r"(19|20)?\d\d", following[date]) and (day := _date(row[date] + " " + following[date])):
                row, skip = [" ".join(x for x in pair if x) for pair in zip(row, following)], True  # the year was on the next line
            extra = [i for i, r in enumerate(roles) if row[i] and r not in ("date", "desc")]
            paid = lambda cells: any(roles[i] in MONEY and to_paise(x)[0] is not None for i, x in enumerate(cells))
            words = f"{row[date]} {row[desc]}".strip()
            if not day and now and UNDATED_TAX.match(words) and paid(row) and paid(now["cells"]):
                day, row[desc] = parse_date(now["cells"][date])[0], words
            if day:
                new = {"paid": "repayment" in letters or "refund" in letters, "mid": mid, "cells": [day.isoformat() if i == date else x for i, x in enumerate(row)], "above": [], "below": [], "tail": []}
                if now:
                    between.append((now, loose, new))
                else:
                    at = mid
                    for m, text in reversed(loose):  # only text that touches the date line
                        if at - m > 1.6 * tall:
                            break
                        new["above"].insert(0, text)
                        at = m
                    if any(row[i] for i in extra if roles[i] in MONEY):  # not a lone date in the summary
                        heading = heading or next((text for m, text in reversed(above) if m < at), "")  # not a merchant's name printed above its date
                rows.append(new)
                now, loose = new, []
                continue
            if len(letters) >= 8:
                above.append((mid, letters))
            if now and extra and not any(now["cells"][i] for i in extra if roles[i] in MONEY):  # an amount or reference printed lower than its date
                for i in extra:
                    now["cells"][i] = (now["cells"][i] + " " + row[i]).strip()
                extra = []
            if extra or row[date] and not TIME_RE.fullmatch(row[date]):  # a heading, total or footer
                if now:
                    now["tail"], now = loose, None
                loose = []
            elif row[desc]:
                loose.append((mid, row[desc]))
        if now:
            now["tail"] = loose
        pages.append(rows)
    centred = any(r["above"] for rows in pages for r in rows) or any(_split(a, lines, b, 0, False) < len(lines) for a, lines, b in between)
    for a, lines, b in between:
        n = _split(a, lines, b, len(a["above"]), centred)
        a["below"], b["above"] = [t for _, t in lines[:n]], [t for _, t in lines[n:]]
    amount = roles.index("amount") if "amount" in roles else None
    if card and amount is not None and "drcr" not in roles and not any(to_paise(r["cells"][amount])[1] == "CR" for rows in pages for r in rows):
        for r in (r for rows in pages for r in rows if r["paid"] and r["cells"][amount]):
            r["cells"][amount] += " Cr"  # the bill marks payments only by a word that may be outside the boxes
    grid = [HEAD]
    for rows in pages:
        grid.append([])  # a page's heading is not the end of the last page's description
        for r in rows:
            row = r["cells"]
            row[desc] = " ".join(x for x in [*r["above"], row[desc], *r["below"]] if x)
            for i, role in enumerate(roles):
                if role in MONEY and role != "drcr" and row[i] and to_paise(row[i])[0] is None:  # a stray word inside the box
                    found = re.findall(r"[+-]?[\d,]+\.\d{2}(?:\s?(?:cr|dr|c|d)\b)?", row[i], re.I)
                    row[i] = found[0] if len(found) == 1 else row[i]
            grid.append(row)
            grid += [[text if i == desc else "" for i in range(len(roles))] for _, text in r["tail"]]  # the reader drops page numbers and totals here
    return grid, heading


def _known(doc, t):
    """What the pointed-at details say. One that cannot be read is left to the normal search."""
    out = {"bank": t["bank"]} if t["bank"] else {}
    for field, (page, x0, y0, x1, y1) in t["fields"].items():
        if page >= len(doc.pages):
            continue
        width, height, words = doc.pages[page]
        inside = [w for w in words if x0 <= (w["x0"] + w["x1"]) / 2 / width <= x1 and y0 <= (w["top"] + w["bottom"]) / 2 / height <= y1]
        text = " ".join(w["text"] for _, line in _lines(inside) for w in line)
        if field == "holder":
            if name := text.split(":")[-1].strip(" -"):
                out["holder"] = name[:60]
        elif field == "number":
            if digits := re.findall(r"\d+", text):
                out["last4"] = digits[-1][-4:]
        elif field in ("period", "due_date"):
            days = [d for d in (parse_date(x)[0] for x in re.findall(ANYDATE, text)) if d]
            if days and field == "due_date":
                out["due_date"] = days[-1]
            elif days:
                out["end"] = days[-1]
                if len(days) > 1:
                    out["start"] = days[0]
        else:
            found = [v for v in (to_paise(n) for n in NUMBER.findall(text)) if v[0] is not None]
            if found:
                amount, side = found[-1]
                out[field] = -abs(amount) if side == ("CR" if t["kind"] == "card" else "DR") else amount
    return out


def _until(doc, t):
    """The statement's last day, which gives the year to dates printed without one."""
    st = Statement(doc.name)
    _facts(st, doc, t["kind"])
    return st.end


def read(doc, t):
    known = _known(doc, t)
    grid, _ = _grid(doc, t["columns"], t["kind"] == "card", known.get("end") or _until(doc, t))
    st = read_grid(doc, grid, {signature(HEAD): {r: i for i, r in enumerate(t["columns"])}}, t["kind"], known)
    if st:
        st.template = t
    return st


def nothing(doc, saved):
    """An empty statement in a layout the user has marked before, or None."""
    lines = _headings(doc)
    for name, t in reversed(saved.items()):
        if _timeless(name.split(":", 2)[2]) not in lines:
            continue
        roles = list(t["columns"])
        rows = [row for page in cells(doc, t["columns"]) for _, _, row, _ in page]
        if any(re.search(r"\d", row[roles.index("date")]) and any(row[i] and to_paise(row[i])[0] is not None for i, r in enumerate(roles) if r in MONEY) for row in rows):
            continue  # there is a transaction, but it could not be read
        st = empty(doc, t["kind"], _known(doc, t))
        if st.status != "mismatch":
            return st


def _headings(doc):
    return {_timeless(re.sub(r"[^a-z]", "", " ".join(w["text"] for w in line).lower())) for _, _, words in doc.pages for _, line in _lines(words)} - {""}


def _timeless(heading):
    """A heading without its months: "statement period Nov to Dec" must match next month's."""
    return re.sub("january|february|march|april|june|july|august|september|october|november|december|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec", "", heading)


def fuller(doc, st):
    """Adds description lines printed above the date, which the normal reading misses. Dates and amounts must agree exactly."""
    if not st or not doc.pages or not doc.heading or "desc" not in doc.heading[1]:
        return st
    heads, roles = doc.heading
    width = doc.pages[0][0]
    ends = [h["x0"] - 3 for h in heads[1:]] + [width]
    again = read(doc, {"bank": st.bank, "kind": st.kind, "fields": {}, "columns": {r: [(heads[i]["x0"] - 3) / width, ends[i] / width] for r, i in roles.items()}})
    if again and [(r.date, r.amount) for r in again.rows] == [(r.date, r.amount) for r in st.rows]:
        for old, new in zip(st.rows, again.rows):
            if set(old.desc.split()) < set(new.desc.split()):
                old.desc = new.desc
    return st


def key(doc, t):
    """Where a template is stored: the bank named on the page and the table's heading."""
    st = Statement(doc.name)
    _facts(st, doc)
    return f"pdf:{st.bank}:{_timeless(_grid(doc, t['columns'], until=_known(doc, t).get('end') or st.end)[1])}"


def best(doc, saved, st):
    """The reading to use: the user's own template for this heading, unless only the normal reading adds up.
    When the normal reading does not add up, a template for the same bank and kind of account is tried too."""
    if not doc.pages or not saved:
        return st
    plain = Statement(doc.name)
    _facts(plain, doc)
    lines, found = _headings(doc), []
    for n, (name, t) in enumerate(saved.items()):
        _, bank, heading = name.split(":", 2)
        same = _timeless(heading) in lines and (not bank or not plain.bank or bank == plain.bank)
        alike = plain.bank and plain.bank in (bank, t["bank"]) and (plain.kind == "card") == (t["kind"] == "card")
        if (same or alike) and (got := read(doc, t)):
            found.append((same, *score(got), n, got))  # among equals, the one saved last
    if not found:
        return st
    same, _, _, _, got = max(found, key=lambda f: f[:4])
    if st is None or st.status != "ok" and same:
        return got
    return got if score(got) > score(st) or same and score(got) == score(st) else st


# Words that describe a table, never a person or a payment
PLAIN = set("""date value transaction posting txn description narration particulars remarks details mode cheque chq ref reference no number withdrawal withdrawals deposit deposits debit credit
 amount balance opening closing total page of inr rs dr cr b f s sl serial am pm jan feb mar apr may jun jul aug sep oct nov dec""".split())


def masked(doc):
    """The page layout with letters as x and digits as 9, safe to show someone who can help."""
    hide = lambda s: re.sub(r"[^\W\d_]+", lambda m: m[0] if m[0].lower() in PLAIN else re.sub(r".", "x", m[0]), re.sub(r"\d", "9", s))
    out = []
    for n, (width, height, words) in enumerate(doc.pages[:3], 1):
        out.append(f"page {n} of {len(doc.pages)}, {width:.0f} x {height:.0f}")
        out += [f"{mid:.0f}: " + " | ".join(f"{w['x0']:.0f}-{w['x1']:.0f} {hide(w['text'])}" for w in line) for mid, line in _lines(words)[:70]]
    return "\n".join(out)
