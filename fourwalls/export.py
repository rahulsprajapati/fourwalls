"""One taxpayer's year as an Excel file for a CA."""
import io
from datetime import date

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import invest, reports, tax


class Rs(int):
    """Paise that should appear as rupees."""


def _sheet(wb, title, heads, rows, total=()):
    ws = wb.create_sheet(title)
    ws.append(heads)
    rows = [list(r) for r in rows]
    if total and rows:
        rows.append(["Total" if i == 0 else Rs(sum(r[i] or 0 for r in rows)) if i in total else None for i in range(len(heads))])
    for y, row in enumerate(rows, 2):
        for x, v in enumerate(row, 1):
            cell = ws.cell(y, x)
            if isinstance(v, Rs):
                cell.value, cell.number_format = v / 100, "#,##0.00"
            elif isinstance(v, date):
                cell.value, cell.number_format = v, "dd-mmm-yyyy"
            elif isinstance(v, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", v)
                cell.data_type = "s"  # a description that starts with = must never run as a formula
            else:
                cell.value = v
    for cell in ws[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1B2A6B")
    if total and len(rows) > 1:
        for cell in ws[len(rows) + 1]:
            cell.font = Font(bold=True)
    for x in range(1, len(heads) + 1):
        ws.column_dimensions[get_column_letter(x)].width = min(60, max(len(str(c.value or "")) for c in ws[get_column_letter(x)]) + 4)
    ws.freeze_panes = "A2"


def workbook(c, who, fy, today=None):
    f = tax.view(c, who, fy, today)
    n, rows, day = f["now"], sorted(f["book"]["rows"], key=lambda r: (r["date"], r["id"])), date.fromisoformat
    account = lambda r: f"{r['bank']} {r['last4']}".strip()
    abroad = {r["id"]: r for r in reports.remittances(c) if r["root"] == who}
    fee = lambda r: round((abroad[r["id"]]["gross"] - r["fx_amt"]) * abroad[r["id"]]["rate"]) if r["id"] in abroad and abroad[r["id"]]["rate"] and r["category"] == "Business income" else 0
    by_hand = lambda *kinds: [i for i in f["items"] if i["kind"] in kinds]

    costs = [(day(r["date"]), r["owner_name"], account(r), r["descr"], r["category"], Rs(-r["amount"]), 100 if r["kind"] == "tax" else r["biz_pct"], Rs(v), r["note"]) for r in rows if (v := tax._cost(r))]
    costs += [(day(r["date"]), r["owner_name"], "Deel", "Deel fee", "Bank fee", Rs(v), 100, Rs(v), "") for r in rows if (v := fee(r))]
    blocked = {r["id"] for r in reports.cash_tax(c, "0000", "9999", who)[1]}
    costs += [(day(r["date"]), r["owner_name"], "Cash", f"{r['payee']}: {r['descr']}".strip(": "), r["category"], Rs(-r["amount"]), r["biz_pct"], Rs(round(-r["amount"] * r["biz_pct"] / 100)), r["note"])
              for r in rows if r["acct_type"] == "cash" and r["src"] == "cash" and r["amount"] < 0 and r["biz_pct"] and r["include_tax"] and r["id"] not in blocked]
    costs += [(day(i["date"]), f["name"], "Added by hand", i["name"] or "Business cost", "", Rs(i["amount"]), 100, Rs(i["amount"]), "") for i in by_hand("costs")]

    wb = Workbook()
    wb.remove(wb.active)
    so_far = lambda label, pair: (label, Rs(pair[0]), Rs(pair[1]), Rs(sum(pair)))
    whole = lambda label, v: (label, None, None, Rs(v))
    _sheet(wb, "Summary", ["", "So far", "Expected by March", "Year"], [
        (f"{f['name']}, April {fy} to March {int(fy) + 1}", None, None, None), (f"Made by Fourwalls on {day(f['today']):%d %b %Y}. An estimate from imported files, not a return.", None, None, None),
        *((f"CHECK: {text}", None, None, None) for text, _ in f["stop"] + f["warn"]), ("", None, None, None),
        so_far("Business receipts", f["receipts"]), so_far("Business costs", f["costs"]), whole("Business profit used", n["profit"]), whole("Salary after the standard deduction", n["salary"]),
        so_far("Salary received by an HUF", f["pay"]), so_far("Interest", f["interest"]), whole("Dividends", n["dividend"]), so_far("Other income", f["other"]), whole("Same-day share profit", n["day"]),
        whole("Short-term gains, equity", n["gains"]["st"]), whole("Long-term gains, equity", n["gains"]["lt"]), whole("Other short-term gains", n["gains"]["st_other"]), whole("Other long-term gains", n["gains"]["lt_other"]),
        whole("Old regime deductions", n["deduct"]), whole("Taxable income", n["total"]), ("", None, None, None),
        (f"Method: {'50% of receipts' if n['method'] == 'presumptive' else 'actual profit'}, {n['regime']} regime", None, None, None),
        whole("Estimated tax", n["payable"]), whole("TDS and TCS", f["credit"]), whole("Advance tax paid", sum(a for _, a in f["paid"]))])
    _sheet(wb, "Income", ["Date", "Whose", "Account", "Description", "Type", "Amount", "Currency", "Foreign amount", "Rate"],
           [(day(r["date"]), r["owner_name"], account(r), r["descr"], r["category"], Rs(r["amount"] + fee(r)), r["fx_cur"], r["fx_amt"] and (abroad[r["id"]]["gross"] if r["id"] in abroad else r["fx_amt"]) / 100,
             r["fx_amt"] and round(r["amount"] / r["fx_amt"], 4)) for r in rows if r["kind"] == "income" and r["category"] != "Gift"]
           + [(day(i["date"]), f["name"], "Added by hand", i["name"], tax.ITEMS[i["kind"]], Rs(i["amount"]), None, None, None) for i in by_hand("receipts", "income")], total=[5])
    _sheet(wb, "Business costs", ["Date", "Whose", "Account", "Description", "Category", "Paid", "Business %", "Business cost", "Note"], sorted(costs, key=lambda r: r[0]), total=[7])
    counted = {1: "Advance tax for this year", 2: "Not for this year"}
    _sheet(wb, "Tax and TDS", ["Date", "Whose", "Account", "Description", "Type", "Counted as", "Amount"],
           [(day(r["date"]), r["owner_name"], account(r), r["descr"], r["category"], counted.get(r["include_tax"], "Not answered yet") if r["category"] == "Income tax" else "", Rs(-r["amount"] - r["tax_fee"])) for r in sorted([r for r in rows if r["kind"] == "tax" and r["category"] != "Income tax" or r["category"] == "Income tax" and r["amount"] > 0] + f["payments"], key=lambda r: (r["date"], r["id"]))]
           + ([(date(int(fy) + 1, 3, 31), f["name"], "Added by hand", "TDS on salary for the year", "TDS", "Taken from you", Rs(f["p"]["tds"]))] if f["person"] and f["p"]["tds"] else [])
           + [(day(i["date"]), f["name"], "Added by hand", i["name"], tax.ITEMS[i["kind"]], "Taken from you" if i["kind"] == "credit" else counted[1], Rs(i["amount"])) for i in by_hand("credit", "advance")])
    who_for = reports.pay(c, f"{fy}-04-01", f"{int(fy) + 1}-03-31", who)[1]
    _sheet(wb, "Salaries and TDS", ["Date", "Paid for", "Type", "TDS for month", "Account", "Description", "Payment", "Their part"],
           [(day(r["date"]), s["name"], "TDS" if r["tds"] else r["category"], f"{day(s['month'] + '-01'):%b %Y}" if r["tds"] else "", account(r), r["descr"], Rs(-r["amount"]), Rs(s["amount"])) for r in reversed(who_for) for s in r["given"] if not r["tds"] or f"{fy}-04" <= s["month"] <= f"{int(fy) + 1}-03"]
           + [(day(r["date"]), "Not divided yet", "TDS" if r["tds"] else r["category"], "", account(r), r["descr"], Rs(-r["amount"]), Rs(r["left"])) for r in reversed(who_for) if r["left"] and (r["given"] or r["tds"] or r["category"] == "Salaries paid")], total=[7])
    _sheet(wb, "Capital gains", ["Sold", "Whose", "Name", "Kind", "Units", "Bought", "Sale value", "Cost", "Gain", "Term"],
           [(day(s["date"]), s["owner_name"], s["name"], invest.ASSETS[s["asset"]], s["qty"] / invest.UNIT, s["bought"] and day(s["bought"]), Rs(s["proceeds"]), None if s["cost"] is None else Rs(s["cost"]),
             None if s["gain"] is None else Rs(s["gain"]), invest.TERMS[s["term"]]) for s in reversed(f["sales"])]
           + [(day(i["date"]), f["name"], i["name"], tax.ITEMS[i["kind"]], None, None, None, None, Rs(i["amount"]), "Added by hand") for i in by_hand(*tax.GAINS, "loss_short", "loss_long")])
    _sheet(wb, "Gifts", ["Date", "Whose", "Account", "Description", "Amount"], [(day(r["date"]), r["owner_name"], account(r), r["descr"], Rs(r["amount"])) for r in f["gifts"]], total=[4])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
