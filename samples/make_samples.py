"""Generates made-up statements used to design and test imports.

Every person, account and amount is fictional. Layouts approximate each bank's
column names and quirks; they are not copies of real statements.
Needs: reportlab openpyxl pypdf cryptography
"""
import csv
from decimal import Decimal as D
from pathlib import Path

from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).parent
NOTE = "MADE-UP SAMPLE FOR TESTING - NOT ISSUED BY ANY BANK"
STY = getSampleStyleSheet()


def money(x):
    """Indian digit grouping: 1,23,456.78"""
    whole, frac = f"{abs(D(x)):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ("-" if D(x) < 0 else "") + ",".join(groups + [tail]) + "." + frac


def running(opening, rows):
    """rows: (day, text, ref, amount) with money out negative. Adds the balance."""
    bal, out = D(opening), []
    for day, text, ref, amt in rows:
        amt = D(amt)
        bal += amt
        assert bal >= 0, (text, bal)
        out.append((day, text, ref, -amt if amt < 0 else None, amt if amt > 0 else None, bal))
    return out, bal


def pdf(name, title, facts, sections, footer=()):
    """sections: (heading, header row, rows, column widths)"""
    def stamp(c, doc):
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(colors.HexColor("#b00020"))
        c.drawCentredString(A4[0] / 2, 20, f"{NOTE}   |   Page {doc.page}")
    cell = STY["BodyText"].clone("cell", fontSize=7.5, leading=9)
    grid = [("FONTSIZE", (0, 0), (-1, -1), 7.5), ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e4e8ee")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("VALIGN", (0, 0), (-1, -1), "TOP")]
    flow = [Paragraph(title, STY["Heading2"])]
    flow += [Paragraph(f"<b>{k}:</b> {v}", STY["BodyText"]) for k, v in facts]
    for heading, head, rows, widths in sections:
        flow += [Spacer(1, 8), Paragraph(heading, STY["Heading4"])]
        body = [[Paragraph(str(c), cell) if len(str(c)) > 24 else c for c in r] for r in rows]
        flow.append(Table([head] + body, colWidths=widths, repeatRows=1, style=TableStyle(grid)))
    flow += [Spacer(1, 6)] + [Paragraph(f, STY["BodyText"]) for f in footer]
    SimpleDocTemplate(str(OUT / name), pagesize=A4, leftMargin=30, rightMargin=30,
                      topMargin=30, bottomMargin=40, title=f"{title} (sample)").build(
        flow, onFirstPage=stamp, onLaterPages=stamp)


def xlsx(name, rows):
    wb = Workbook()
    for r in rows:
        wb.active.append([float(c) if isinstance(c, D) else c for c in r])
    wb.save(OUT / name)


def card(name, title, holder, number, opening, payments, spends, charges, stmt, due, extra=(), sections=None):
    """Card statement whose total due = previous dues - payments + spends + charges."""
    total = D(opening) - sum(D(p[2]) for p in payments) + sum(D(s[2]) for s in spends) + sum(D(c[2]) for c in charges)
    head, w = ["Date", "Transaction details", "Amount (Rs.)"], [70, 350, 110]
    row = lambda t, cr="": (t[0], t[1], money(t[2]) + cr)
    groups = sections or [("Purchases", spends)]
    pdf(name, title,
        [("Name", holder), ("Card number", number), ("Statement date", stmt), ("Payment due date", due),
         ("Previous balance", money(opening)), ("Total amount due", money(total)),
         ("Minimum amount due", money((total * D("0.05")).quantize(D("1")))), *extra],
        [("Payments and credits", head, [row(p, " Cr") for p in payments], w)]
        + [(h, head, [row(s) for s in g], w) for h, g in groups]
        + [("Fees, interest and taxes", head, [row(c) for c in charges], w)])


# 1. HDFC savings: PDF, narration wraps over lines, dd/mm/yy dates
rows, close = running("84210.55", [
    ("01/11/26", "NEFT CR-HDFC0000123-MEHTA DIGITAL SERVICES-OWNER TRANSFER", "N305260011", "150000"),
    ("02/11/26", "UPI-SHARMA PROPERTIES-RENT NOV-SHARMA@OKBANK-630611223344", "630611223344", "-32000"),
    ("03/11/26", "UPI-ROHAN MEHTA-SELF SBI-630700554433", "630700554433", "-5000"),
    ("04/11/26", "UPI-FRESHBASKET GROCERS-FRESH@OKBANK-630822334455-UPI", "630822334455", "-2846.50"),
    ("05/11/26", "ACH D- EXAMPLE MUTUAL FUND SIP-0012345", "0000511001", "-10000"),
    ("06/11/26", "UPI-TICKERTAPE GOLD SIP-GOLD@OKBANK-631055667788", "631055667788", "-1000"),
    ("08/11/26", "CC 000652925XXXXXX4417 AUTOPAY SI-TAD", "0000811002", "-18450"),
    ("09/11/26", "UPI-ONECARD BILL-ONECARD@OKBANK-631333445566", "631333445566", "-4120"),
    ("10/11/26", "UPI-SCAPIA CARD BILL-SCAPIA@OKBANK-631444556677", "631444556677", "-7845"),
    ("12/11/26", "IMPS-631612345678-SURESH MEHTA-GIFT FROM FATHER", "631612345678", "25000"),
    ("15/11/26", "NWD-512967XXXXXX8821-ATM PUNE", "0000631900", "-5000"),
    ("16/11/26", "ATM WDL CHARGE INCL GST 161126", "0000631901", "-27.14"),
    ("20/11/26", "UPI-CITY ELECTRICITY-BILL@OKBANK-632455667788", "632455667788", "-3180"),
    ("30/11/26", "INTEREST PAID TILL 30-NOV-2026", "000000000000", "312"),
])
pdf("01_hdfc_savings.pdf", "HDFC BANK - Statement of Account (Savings)",
    [("Account holder", "MR ROHAN MEHTA"), ("Account No", "XXXXXXXXXX1234"), ("Statement From", "01/11/2026 To 30/11/2026"),
     ("Opening Balance", "84,210.55"), ("Closing Balance", money(close))],
    [("Transactions", ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"],
      [(d, t, r, d, money(o) if o else "", money(i) if i else "", money(b)) for d, t, r, o, i, b in rows],
      [45, 175, 72, 45, 68, 62, 68])])

# 2. HDFC current: Excel, metadata rows above the header and a summary below
rows, close = running("261500", [
    ("01/11/26", "NEFT DR-ROHAN MEHTA-OWNER TRANSFER", "N305260011", "-150000"),
    ("03/11/26", "INWARD REMITTANCE DEEL INC USD 4795.00 @ 90.1000 PURPOSE P0802", "FIR2611030001", "432029.50"),
    ("03/11/26", "INWARD REMITTANCE CHARGES", "FIR2611030001", "-500"),
    ("03/11/26", "GST ON INWARD REMITTANCE CHARGES", "FIR2611030001", "-90"),
    ("05/11/26", "NEFT DR-ANIL KUMAR-SALARY OCT 2026", "N309260021", "-25000"),
    ("05/11/26", "NEFT DR-PRIYA NAIR-SALARY OCT 2026", "N309260022", "-25000"),
    ("05/11/26", "NEFT DR-IMRAN SHAIKH-SALARY OCT 2026", "N309260023", "-25000"),
    ("05/11/26", "NEFT DR-VERMA HUF-SALARY OCT 2026", "N309260024", "-25000"),
    ("06/11/26", "INCOME TAX PAYMENT TDS ON SALARY OCT 2026", "CBDT26110601", "-4000"),
    ("10/11/26", "ACH D- EXAMPLE CLOUD HOSTING", "0000511077", "-6490"),
    ("18/11/26", "UPI-DESKWORKS COWORKING-OFFICE RENT NOV", "632200112233", "-12000"),
    ("25/11/26", "NEFT DR-MEHTA DIGITAL SERVICES-ICICI CURRENT", "N329260033", "-40000"),
])
xlsx("02_hdfc_current.xlsx", [[NOTE], ["HDFC BANK Ltd. - Statement of accounts"], ["M/S. MEHTA DIGITAL SERVICES", None, None, None, "Account No : XXXXXXXXXX5678 CURRENT"],
     ["Statement From : 01/11/2026 To : 30/11/2026"], [], ["********"] * 7,
     ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"], ["********"] * 7,
     *[(d, t, r, d, o, i, b) for d, t, r, o, i, b in rows], ["********"] * 7, ["STATEMENT SUMMARY :-"],
     ["Opening Balance", D("261500"), "Closing Balance", close]])

# 3. HDFC card: PDF with separate domestic and international sections
dom = [("03/11/2026", "FRESHBASKET GROCERS PUNE", "3412.00"), ("11/11/2026", "METRO FUEL STATION PUNE", "2500.00"),
       ("19/11/2026", "EMI 03/06 EXAMPLE ELECTRONICS", "4999.00")]
intl = [("07/11/2026", "EXAMPLE SOFTWARE INC, SAN FRANCISCO   USD 20.00", "1808.00"),
        ("22/11/2026", "HOTEL EXAMPLE, SINGAPORE   SGD 180.00", "12456.00")]
card("03_hdfc_credit_card.pdf", "HDFC BANK Credit Card Statement", "ROHAN MEHTA", "6529 25XX XXXX 4417", "18450",
     [("08/11/2026", "AUTOPAY PAYMENT RECEIVED - THANK YOU", "18450")], dom + intl,
     [("07/11/2026", "FCY MARKUP FEE 3.5%", "63.28"), ("07/11/2026", "GST 18% ON MARKUP", "11.39"),
      ("22/11/2026", "FCY MARKUP FEE 3.5%", "435.96"), ("22/11/2026", "GST 18% ON MARKUP", "78.47")],
     "25/11/2026", "15/12/2026", [("Credit limit", "3,00,000.00")],
     [("Domestic transactions", dom), ("International transactions", intl)])

# 4. Kotak savings: CSV, one amount column plus a DR/CR column
rows, close = running("47320", [
    ("01-11-2026", "NEFT EXAMPLE TECH PVT LTD SALARY OCT 2026", "NEFTINW-0091", "95400"),
    ("05-11-2026", "NACH-EXAMPLE MUTUAL FUND-SIP", "NACH-7781", "-5000"),
    ("07-11-2026", "UPI/KOTAK CARD BILL/631100998877", "UPI-631100998877", "-9200"),
    ("09-11-2026", "UPI/SBI CARD BILL/631300887766", "UPI-631300887766", "-6310"),
    ("14-11-2026", "UPI/STYLE STREET/631800776655/SHOPPING", "UPI-631800776655", "-4299"),
    ("21-11-2026", "EXAMPLE HEALTH INSURANCE PREMIUM", "NACH-7802", "-14160"),
    ("30-11-2026", "CHRG: DEBIT CARD ANNUAL FEE INCL GST", "CHG-0031", "-305.62"),
])
with open(OUT / "04_kotak_savings.csv", "w", newline="") as f:
    csv.writer(f).writerows([[NOTE], ["Name", "KAVYA MEHTA"], ["Account No", "XXXXXX2468"], ["Period", "01-11-2026 to 30-11-2026"], [],
        ["Sl. No.", "Transaction Date", "Value Date", "Description", "Chq / Ref No.", "Amount", "Dr / Cr", "Balance", "Dr / Cr"],
        *[(n, d, d, t, r, money(o or i), "DR" if o else "CR", money(b), "CR") for n, (d, t, r, o, i, b) in enumerate(rows, 1)],
        [], ["Opening balance", "47,320.00"], ["Closing balance", money(close)]])

# 5. Kotak card
card("05_kotak_credit_card.pdf", "Kotak Mahindra Bank Credit Card Statement", "KAVYA MEHTA", "4166 XXXX XXXX 9035", "9200",
     [("07/11/2026", "PAYMENT RECEIVED-UPI", "9200"), ("16/11/2026", "REFUND STYLE STREET", "1299")],
     [("04/11/2026", "STYLE STREET MUMBAI", "3798"), ("13/11/2026", "CITY CABS", "642"), ("20/11/2026", "MOVIEHOUSE PUNE", "980")],
     [("24/11/2026", "ANNUAL FEE", "499"), ("24/11/2026", "GST", "89.82")], "24-Nov-2026", "12-Dec-2026")

# 6. SBI savings: tab-separated text with an .xls name, and a longer form of the same person's name
rows, close = running("22875.40", [
    ("3 Nov 2026", "BY TRANSFER-UPI/CR/630700554433/ROHAN ME", "TRANSFER FROM 4897", "5000"),
    ("6 Nov 2026", "TO TRANSFER-UPI/DR/631000443322/MOBILE RECHARGE", "TRANSFER TO 5093", "-799"),
    ("17 Nov 2026", "BY CLEARING-DIVIDEND EXAMPLE INDUSTRIES", "ACH 88120", "1240"),
    ("30 Nov 2026", "SMS CHARGES INCL GST", "", "-17.70"),
])
with open(OUT / "06_sbi_savings.xls", "w") as f:
    f.write("\n".join("\t".join(map(str, r)) for r in [
        [NOTE], ["Account Name", ": Mr. ROHAN K MEHTA"], ["Account Number", ": _XXXXXXX1357"], ["Balance as on 1 Nov 2026", ": 22,875.40"], [],
        ["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"],
        *[(d, d, t, r, money(o) if o else " ", money(i) if i else " ", money(b)) for d, t, r, o, i, b in rows],
        [], ["Closing Balance", money(close)]]))

# 7. SBI card: password-protected PDF
card("07_sbi_credit_card.pdf", "SBI Card Monthly Statement", "KAVYA MEHTA", "XXXX XXXX XXXX XX72", "6310",
     [("09 Nov 26", "PAYMENT RECEIVED UPI", "6310")],
     [("05 Nov 26", "RAIL TICKETS ONLINE NEW DELHI", "2745"), ("12 Nov 26", "PHARMACY PLUS PUNE", "868.50")],
     [("20 Nov 26", "FUEL SURCHARGE", "10"), ("20 Nov 26", "GST", "1.80")], "20 Nov 2026", "10 Dec 2026")
w = PdfWriter(clone_from=PdfReader(OUT / "07_sbi_credit_card.pdf"))
w.encrypt("sample123", algorithm="AES-256")
w.write(OUT / "07_sbi_credit_card.pdf")

# 8. ICICI current: Excel, table starts in column B
rows, close = running("35000", [
    ("12/11/2026", "UPI/631600332211/CLIENT EXAMPLE STUDIO/INVOICE 14", "-", "18000"),
    ("20/11/2026", "GST PAYMENT/CPIN26112000001", "-", "-2746"),
    ("25/11/2026", "NEFT-N329260033-MEHTA DIGITAL SERVICES", "-", "40000"),
    ("28/11/2026", "CA FEES-EXAMPLE AND ASSOCIATES", "000142", "-8850"),
    ("30/11/2026", "MONTHLY SERVICE CHARGE INCL GST", "-", "-295"),
])
xlsx("08_icici_current.xlsx", [[None, NOTE], [None, "DETAILED STATEMENT"], [None, "Account Number", "XXXXXXXX8642 (INR) - MEHTA DIGITAL SERVICES"],
     [None, "Transaction Period", "01/11/2026 to 30/11/2026"], [],
     [None, "S No.", "Value Date", "Transaction Date", "Cheque Number", "Transaction Remarks", "Withdrawal Amount (INR )", "Deposit Amount (INR )", "Balance (INR )"],
     *[(None, n, d, d, r, t, o or D(0), i or D(0), b) for n, (d, t, r, o, i, b) in enumerate(rows, 1)]])

# 9. OneCard
card("09_bob_onecard.pdf", "BOBCARD One - Credit Card Statement", "Rohan Mehta", "XXXX 7781", "4120",
     [("09-Nov-2026", "Repayment via UPI", "4120")],
     [("02-Nov-2026", "Example Streaming subscription", "649"), ("15-Nov-2026", "Corner Cafe", "530"), ("15-Nov-2026", "Corner Cafe", "530")],
     [], "18 Nov 2026", "05 Dec 2026")

# 10. Scapia: one bill, two networks
visa = [("06-11-2026", "AIRLINE EXAMPLE BOOKING", "8420"), ("23-11-2026", "CAFE EXAMPLE SINGAPORE  SGD 24.00 @ 69.20 (0% markup)", "1660.80")]
rupay = [("08-11-2026", "UPI - TEA STALL PUNE", "60"), ("17-11-2026", "UPI - FRESHBASKET GROCERS", "1275")]
card("10_scapia_visa_rupay.pdf", "Scapia Federal Credit Card Statement", "ROHAN MEHTA", "Visa XX3306 / RuPay XX3314", "7845",
     [("10-11-2026", "Bill payment received", "7845")], visa + rupay, [], "25-11-2026", "13-12-2026",
     sections=[("Visa XX3306", visa), ("RuPay XX3314", rupay)])

# 11. Deel withdrawals: links gross USD income to the INR bank credit
with open(OUT / "11_deel_transactions.csv", "w", newline="") as f:
    csv.writer(f).writerows([["Date", "Type", "Description", "Currency", "Amount", "Fee", "Net", "Note"],
        ["2026-10-31", "payment", "Invoice INV-2026-10 EXAMPLE CLIENT INC", "USD", "4800.00", "0.00", "4800.00", NOTE],
        ["2026-11-02", "withdrawal", "Bank transfer to XXXXXXXXXX5678", "USD", "-4800.00", "5.00", "-4795.00", NOTE]])

# 12-13. Investments
nav = [("05-Oct-2026", "SIP Purchase - Instalment 10", "10000", "80.0000"), ("05-Nov-2026", "SIP Purchase - Instalment 11", "10000", "78.1250")]
units, lines = D("1250.000"), []
for d, t, amt, n in nav:
    u = (D(amt) / D(n)).quantize(D("0.001"))
    units += u
    lines.append((d, t, money(amt), u, n, units))
pdf("12_mutual_fund_cas.pdf", "Consolidated Account Statement - Mutual Funds", [("Investor", "ROHAN MEHTA"), ("Period", "01-Oct-2026 to 30-Nov-2026")],
    [("Folio 12345678/90 - Example Flexi Cap Fund - Direct Growth - Opening units 1,250.000",
      ["Date", "Transaction", "Amount", "Units", "NAV", "Unit balance"], lines, [70, 190, 70, 65, 65, 75])],
    [f"Closing units {units} | NAV on 30-Nov-2026: 81.0000 | Valuation: {money((units * 81).quantize(D('0.01')))}"])
with open(OUT / "13_stock_holdings.csv", "w", newline="") as f:
    csv.writer(f).writerows([["Instrument", "Qty.", "Avg. cost", "LTP", "Invested", "Cur. val", "P&L"],
        ["EXAMPLEIND", 40, "1210.00", "1345.00", "48400.00", "53800.00", "5400.00"], ["SAMPLEBANK", 100, "415.50", "398.00", "41550.00", "39800.00", "-1750.00"]])
# 14. ICICI savings held by an HUF: a separate taxpayer, not another account of Rohan's
rows, close = running("52000", [
    ("05-11-2026", "NEFT-N309265511-GUPTA TRADERS-SALARY OCT 2026", "", "25000"),
    ("16-11-2026", "ACH/EXAMPLE MUTUAL FUND/SIP", "", "-5000"),
    ("30-11-2026", "INT.PD:01-09-2026 TO 30-11-2026", "", "388"),
])
pdf("14_icici_huf_savings.pdf", "ICICI Bank - Statement of Transactions in Savings Account",
    [("Name", "ROHAN MEHTA HUF"), ("Account number", "XXXXXXXX9753"), ("Period", "November 01, 2026 - November 30, 2026"),
     ("Opening balance", "52,000.00"), ("Closing balance", money(close))],
    [("Transactions", ["DATE", "MODE", "PARTICULARS", "DEPOSITS", "WITHDRAWALS", "BALANCE"],
      [(d, r, t, money(i) if i else "", money(o) if o else "", money(b)) for d, t, r, o, i, b in rows],
      [65, 45, 215, 70, 75, 70])])

# 15. Zerodha tradebook: buys and sells, needed for holding periods and capital gains
with open(OUT / "15_zerodha_tradebook.csv", "w", newline="") as f:
    csv.writer(f).writerows([["symbol", "isin", "trade_date", "exchange", "segment", "series", "trade_type", "auction", "quantity", "price", "trade_id", "order_id", "order_execution_time"],
        ["EXAMPLEIND", "INE000X01010", "2025-08-12", "NSE", "EQ", "EQ", "buy", "false", "60", "1210.00", "900001", "1100000000000001", "2025-08-12T10:15:02"],
        ["SAMPLEBANK", "INE000Y01019", "2026-04-20", "NSE", "EQ", "EQ", "buy", "false", "100", "415.50", "900002", "1100000000000002", "2026-04-20T11:02:41"],
        ["EXAMPLEIND", "INE000X01010", "2026-11-10", "NSE", "EQ", "EQ", "sell", "false", "20", "1338.00", "900003", "1100000000000003", "2026-11-10T14:21:09"]])
# 16. Bank messages. The last column is the result the app should reach, not part of a message.
with open(OUT / "16_bank_messages.csv", "w", newline="") as f:
    csv.writer(f).writerows([["received", "sender", "message", "expected"],
        ["2026-11-04 18:12", "VM-HDFCBK-S", "Sent Rs.2846.50 From HDFC Bank A/C *1234 To FRESHBASKET GROCERS On 04/11/26 Ref 630822334455", "matched"],
        ["2026-11-01 10:05", "AD-KOTAKB-S", "Rs.95400.00 credited to Kotak Bank A/c XX2468 on 01-11-26 NEFT EXAMPLE TECH PVT LTD Ref NEFTINW-0091", "matched"],
        ["2026-11-22 21:40", "VM-HDFCBK-S", "Spent SGD 180.00 on HDFC Bank Card 4417 at HOTEL EXAMPLE on 22/11/26", "matched: currency and amount, INR from statement"],
        ["2026-11-20 09:15", "VM-HDFCBK-S", "Sent Rs.3080.00 From HDFC Bank A/C *1234 To CITY ELECTRICITY On 20/11/26 Ref 632455667788", "flag: statement says 3180.00, statement wins"],
        ["2026-11-19 13:30", "VM-HDFCBK-S", "Sent Rs.1999.00 From HDFC Bank A/C *1234 To GADGET EXAMPLE On 19/11/26 Ref 632399001122", "flag: message has no statement entry"],
        ["2026-11-25 08:00", "VM-HDFCBK-S", "HDFC Bank Card 4417 statement: Total due Rs.25764.10, Min due Rs.1288, Due date 15/12/2026", "card due, no transaction"],
        ["2026-11-19 13:29", "VM-HDFCBK-T", "123456 is your OTP for Rs.1999.00 at GADGET EXAMPLE. Do not share it.", "ignored: OTP"],
        ["2026-11-19 14:02", "+910000000000", "HDFC Bank: Rs.49999 debited from A/C *1234. Not you? Click example.invalid/verify", "ignored: not a bank sender, warn user"],
        ["2026-12-27 19:20", "VM-HDFCBK-S", "Sent Rs.1450.00 From HDFC Bank A/C *1234 To FRESHBASKET GROCERS On 27/12/26 Ref 636111223344", "pending: December statement not imported"]])
# 17. Kotak savings PDF, 2026 layout: bold text drawn twice, one signed amount column, newest first,
# the time under the date, no label before the name, and the table running on to a page without a heading
rows, close = running("47320", [
    ("01 Nov 2026", "NEFT EXAMPLE TECH PVT LTD|SALARY OCT 2026", "NEFTINW-0091", "95400"),
    ("05 Nov 2026", "NACH-EXAMPLE MUTUAL FUND-SIP", "NACH-7781", "-5000"),
    ("14 Nov 2026", "UPI/Style Street|Clothing/631800776655/Paid via example|app", "UPI-631800776655", "-4299"),
    ("14 Nov 2026", "UPI/STYLE STREET/631800776699|/REFUND", "UPI-631800776699", "1299.50"),
    ("30 Nov 2026", "CHRG: DEBIT CARD ANNUAL FEE", "CHG-0031", "-305.62"),
])
c = Canvas(str(OUT / "17_kotak_savings.pdf"), pagesize=A4)


def put(x, y, text, size=7, bold=False):
    c.setFont("Helvetica", size)
    for dy in (0, 1.68) if bold else (0,):
        c.drawString(x, y + dy, text)


put(56, 730, "Account Statement", 20)
put(334, 728, "Account # 9000002468 SAVINGS", 10, True)
put(334, 714, "Branch Pune - Example Road")
put(56, 698, "01 Nov 2026 - 30 Nov 2026", 7, True)
put(56, 657, "Kavya Mehta", 8, True)
for n, (left, right) in enumerate([("CRN XXXXXX246", ""), ("12 Example Road", "Nominee Registered"), ("Pune", "IFSC KKBK0000000"), ("Maharashtra", "MICR 000000000")]):
    put(56, 642 - 12 * n, left)
    put(282, 642 - 12 * n, right)
for x, t in ((62, "#"), (76, "TRANSACTION DATE"), (153, "VALUE DATE"), (202, "TRANSACTION DETAILS"), (329, "CHQ / REF NO."), (400, "DEBIT/CREDIT"), (484, "BALANCE")):
    put(x, 543, t)
y = 517
for n, (d, t, r, o, i, b) in enumerate(reversed(rows), 1):
    if n == 4:
        put(56, 40, f"{NOTE}   Page 1 of 2")
        c.showPage()
        y = 780
    for x, v in ((62, str(n)), (76, d), (153, d), (329, r)):
        put(x, y, v)
    put(76, y - 10, "09:15 AM")
    for k, part in enumerate(t.split("|")):
        put(202, y - 10 * k, part)
    amount = f"-{money(o)}" if o else f"+{money(i)}"
    put(461 - c.stringWidth(amount, "Helvetica", 7), y, amount)
    put(523 - c.stringWidth(money(b), "Helvetica", 8), y, money(b), 8, True)
    y -= 40
put(56, 40, f"{NOTE}   Page 2 of 2")
c.save()
print("wrote", len(list(OUT.glob("[0-9]*"))), "samples")
