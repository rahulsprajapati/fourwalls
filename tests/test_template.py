"""Reading a PDF from places pointed at, on a page whose headings say nothing useful."""
import json
import re

import pytest

from conftest import S
from fourwalls import readers, template
from fourwalls.parse import empty, parse, says_empty
from test_web import ready, upload, web  # noqa: F401  (fixtures)

W, H = 595, 842


def pdf(pages, lines=""):
    """A tiny PDF from [(x, y from the top, text), ...] per page. A "C" on its own is drawn as a rupee sign."""
    out = [b"<</Type/Catalog/Pages 2 0 R>>", b"", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>", b"<</Type/Font/Subtype/Type1/BaseFont/ITFRupee/FontDescriptor<</Type/FontDescriptor/FontName/ITFRupee/Flags 32/FontBBox[0 -200 1000 900]>>>>"]
    kids = []
    for items in pages:
        body = (lines + "".join(f"BT /{'R' if t == 'C' else 'F'} 8 Tf {x} {H - y} Td ({t}) Tj ET\n" for x, y, t in items)).encode()
        out += [b"<</Length %d>>stream\n%s\nendstream" % (len(body), body),
                b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]/Resources<</Font<</F 3 0 R/R 4 0 R>>>>/Contents %d 0 R>>" % (W, H, len(out) + 1)]
        kids.append(b"%d 0 R" % len(out))
    out[1] = b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" ".join(kids), len(kids))
    data, at = b"%PDF-1.4\n", []
    for i, o in enumerate(out, 1):
        at.append(len(data))
        data += b"%d 0 obj%s endobj\n" % (i, o)
    start = len(data)
    data += b"xref\n0 %d\n0000000000 65535 f \n" % (len(out) + 1) + b"".join(b"%010d 00000 n \n" % a for a in at)
    return data + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(out) + 1, start)


def statement(month="11", first=100, amounts=((-20, 80), (50, 130), (-30, 100))):
    """Odd headings, a credit card advert, an amount printed below its date, and a second page."""
    rows = [(40, 200, f"01/{month}/2026"), (130, 200, "Corner Shop"), (130, 210, "Pune"), (400, 210, f"{amounts[0][0]}.00"), (500, 210, f"{amounts[0][1]}.00"),
            (40, 240, f"02/{month}/2026"), (130, 240, "Refund"), (400, 240, f"{amounts[1][0]}.00"), (500, 240, f"{amounts[1][1]}.00")]
    more = [(40, 60, f"05/{month}/2026"), (130, 60, "Rent"), (400, 60, f"{amounts[2][0]}.00"), (500, 60, f"{amounts[2][1]}.00")]
    head = [(40, 40, "Apply for our credit card today"), (40, 80, "Asha Rao"), (300, 80, "000111222333"), (40, 180, "When"), (130, 180, "What happened"), (400, 180, "Moved"), (500, 180, "Left")]
    return pdf([head + rows, more])


def f(x0, y0, x1, y1):
    return [x0 / W, y0 / H, x1 / W, y1 / H]


COLUMNS = {"date": [30 / W, 100 / W], "desc": [120 / W, 300 / W], "amount": [380 / W, 450 / W], "balance": [480 / W, 560 / W]}
T = {"bank": "Test Bank", "kind": "savings", "columns": COLUMNS, "fields": {"holder": [0, *f(30, 65, 200, 85)], "number": [0, *f(290, 65, 400, 85)]}}


def test_reads_what_was_pointed_at():
    st = template.read(readers.read(statement(), "x.pdf"), T)
    assert (st.bank, st.kind, st.holder, st.last4, st.status, st.opening, st.closing) == ("Test Bank", "savings", "Asha Rao", "2333", "ok", 10000, 10000), st.problem
    assert [(r.amount, r.desc) for r in st.rows] == [(-2000, "Corner Shop Pune"), (5000, "Refund"), (-3000, "Rent")]


@pytest.mark.parametrize("name,columns,rows", [
    ("17_kotak_savings.pdf", {"date": (70, 150), "desc": (200, 325), "ref": (327, 398), "amount": (400, 465), "balance": (478, 530)}, 5),
])
def test_agrees_with_the_normal_reading(name, columns, rows):
    doc = readers.read((S / name).read_bytes(), name)
    st = template.read(doc, {"bank": "", "kind": "savings", "columns": {k: [a / W, b / W] for k, (a, b) in columns.items()}, "fields": {}})
    want = parse(doc)
    assert len(st.rows) == rows and st.status == "ok"
    assert [(r.date, r.amount, r.desc, r.ref) for r in st.rows] == [(r.date, r.amount, r.desc, r.ref) for r in want.rows]


TABLE = {"bank": "ICICI", "kind": "savings", "fields": {}, "columns": {k: [a / W, b / W] for k, (a, b) in
         {"date": (75, 135), "desc": (200, 335), "debit": (345, 415), "credit": (420, 485), "balance": (490, 560)}.items()}}


def table(dates, parts, gap=40):
    """Three payments. `parts` gives, for each, how far above or below its date each line of remarks sits."""
    items = [(40, 150, "S No."), (80, 150, "Transaction Date"), (200, 150, "Transaction Remarks"), (350, 150, "Withdrawal"), (430, 150, "Deposit"), (500, 150, "Balance")]
    for n, (day, offsets, amounts) in enumerate(zip(dates, parts, [("20.00", "0.00", "80.00"), ("0.00", "50.00", "130.00"), ("30.00", "0.00", "100.00")])):
        y = 200 + n * gap
        items += [(40, y, str(n + 1)), *((80, y + 9 * k, d) for k, d in enumerate(day.split("|"))), *((200, y + k, f"P{n}") for k in offsets), *((x, y, a) for x, a in zip((350, 430, 500), amounts))]
    return pdf([items])


@pytest.mark.parametrize("style", ["{}/Nov/2026", "{}Nov2026", "{}.11.2026", "{}-Nov-|2026", "{} Nov|2026", "{}-11-|2026"])
def test_date_styles(style):
    doc = readers.read(table([style.format(d) for d in ("01", "02", "05")], [(0,)] * 3), "x.pdf")
    for columns in (TABLE["columns"], {**TABLE["columns"], "date": [35 / W, 140 / W]}):  # the second box also covers the serial number
        st = template.read(doc, {**TABLE, "columns": columns})
        assert st.status == "ok" and [r.date.isoformat() for r in st.rows] == ["2026-11-01", "2026-11-02", "2026-11-05"]


@pytest.mark.parametrize("parts,gap", [
    ([(-9, 0, 9)] * 3, 40), ([(-9, 0, 9)] * 3, 27), ([(-5, 5)] * 3, 40), ([(-18, -9, 0, 9, 18)] * 3, 55), ([(0,), (-9, 0, 9), (-5, 5)], 40),  # centred on the date
    ([(0, 9, 18)] * 3, 40), ([(0, 9, 18)] * 3, 27), ([(0,), (0, 9, 18), (0, 9)], 40),  # starting at the date
])
def test_wrapped_remarks_stay_with_their_payment(parts, gap):
    st = template.read(readers.read(table(["01-11-2026", "02-11-2026", "05-11-2026"], parts, gap), "x.pdf"), TABLE)
    assert st.status == "ok" and [r.desc for r in st.rows] == [" ".join([f"P{n}"] * len(p)) for n, p in enumerate(parts)]


def bill(a, b, above, head="SBI Card Monthly Statement", more=()):
    """A card bill whose amounts end in D or C, and whose line above the first row can name the month."""
    rows = [("20 " + a + " 26", "RAIL TICKETS", "2,745.00 D"), ("09 " + b + " 26", "PAYMENT RECEIVED", "6,310.00 C")]
    items = [(40, 60, head), *more, (40, 180, "Date"), (130, 180, "Transaction Details"), (450, 180, "Amount"), (130, 192, above.format(a=a, b=b))]
    return pdf([items + [(x, 210 + 20 * n, v) for n, r in enumerate(rows) for x, v in zip((40, 130, 450), r)]])


CARD = {"bank": "SBI", "kind": "card", "fields": {}, "columns": {"date": [30 / W, 100 / W], "desc": [120 / W, 400 / W], "amount": [440 / W, 540 / W]}}


@pytest.mark.parametrize("above,head,more", [
    ("for Statement Period: 19 {a} 26 to 18 {b} 26", "SBI Card Monthly Statement", ()),
    ("for Statement Period: 19 {a} 26 to 18 {b} 26", "Monthly Statement", ()),  # no bank name to go by
    ("Offers for {a} shoppers in {b}, terms {a}{b}", "www.sbicard.com", ()),
    ("TRANSACTIONS FOR ASHA RAO", "SBI Card Monthly Statement", [(40, 120, "Start a SIP, one folio, best NAV")]),  # sounds like a fund statement
])
def test_marks_are_reused_next_month(ready, above, head, more):  # noqa: F811
    path = upload(ready, "a.pdf", bill("Nov", "Dec", above, head, more))
    assert "adds up" not in ready.post(path + "/map", data={"bank": "SBI", "kind": "card", **boxes(CARD)}).text
    ready.post(path + "/save", data={"bank": "SBI", "kind": "card", "last4": "72", "owner": "new", "new_name": "Asha", "new_kind": "person", "accept": "on"})
    assert [r[0] for r in ready.app_store.c.execute("SELECT amount FROM tx ORDER BY date")] == [-274500, 631000]
    for month, after in (("Dec", "Jan"), ("Jan", "Feb"), ("Apr", "May")):
        assert "Read with your own template for SBI" in ready.get(upload(ready, "b.pdf", bill(month, after, above, head, more))).text, month
    # Another bank's statement is not touched
    assert "your own template" not in ready.get(upload(ready, "01_hdfc_savings.pdf")).text


def test_fund_statement_is_not_taken_for_a_bank(ready):  # noqa: F811
    ready.app_store.c.execute("INSERT INTO layouts VALUES('pdf::datetransactionamountunitsnavunitbalance', ?)", (json.dumps(CARD),))
    assert "A mutual fund statement" in ready.get(upload(ready, "12_mutual_fund_cas.pdf")).text


def test_template_saved_before_months_were_ignored():
    doc = readers.read(bill("Dec", "Jan", "for Statement Period: 19 {a} 26 to 18 {b} 26"), "b.pdf")
    assert template.best(doc, {"pdf:SBI:forstatementperiodnovtodec": CARD}, None).template == CARD


def onecard(total="700.00"):
    """No years on the rows, amounts half a line high, a payment told only by its category, "total due" beside another figure, and a worked example on page 2."""
    one = [(80, 60, "BOBCARD One Credit Card Statement \\(15 Dec 2026 - 14 Jan 2027\\)"), (234, 100, "Opening Balance"), (590, 97, "500.00"), (40, 120, "Total Amount Due"), (234, 120, "Paid via points"), (590, 118, "0.00"),
           (40, 140, "Payment Due Date"), (40, 154, "02 Feb 2027"), (229, 180, "Total Amount Due"), (590, 178, total),
           (394, 240, "Transaction"), (42, 246, "Date"), (83, 246, "Merchant Name"), (560, 246, "Amount"), (394, 252, "Type"),
           (83, 288, "BOOKSHOP.COM"), (42, 300, "20 Dec"), (83, 300, "Online"), (250, 300, "Shopping"), (560, 296, "700.00"),
           (42, 340, "05 Jan"), (83, 340, "Paid Via Upi"), (250, 340, "Repayments"), (560, 340, "500.00")]
    return pdf([one, [(40, 100, "Statement Date: March 02, 2021"), (40, 115, "Total Amount Due: Rs.10,000"), (40, 130, "Payment Due Date: March 20, 2021")]])


ONE = {"bank": "OneCard", "kind": "card", "fields": {}, "columns": {"date": [38 / W, 80 / W], "desc": [81 / W, 235 / W], "amount": [540 / W, 594 / W]}}


def test_bill_without_years_or_credit_marks(ready):  # noqa: F811
    doc = readers.read(onecard(), "x.pdf")
    for st in (template.fuller(doc, parse(doc)), template.read(doc, ONE)):
        assert (st.bank, st.kind, st.status, st.opening, st.total_due) == ("OneCard", "card", "ok", 50000, 70000), st.problem
        assert [(r.date.isoformat(), r.amount) for r in st.rows] == [("2026-12-20", -70000), ("2027-01-05", 50000)]  # the year turns within the bill
        assert (st.end.isoformat(), st.due_date.isoformat()) == ("2027-01-14", "2027-02-02")
        assert st.rows[0].desc.startswith("BOOKSHOP.COM Online")
    assert template.key(doc, ONE) == "pdf:OneCard:datemerchantnameamount"
    assert "they add up" in ready.get(upload(ready, "x.pdf", onecard())).text
    assert parse(readers.read(onecard("900.00"), "x.pdf")).status == "mismatch"  # a wrong total is still caught


def test_sbi_fee_with_an_undated_tax_row(ready):  # noqa: F811
    from fourwalls import reports
    def fee_bill(last="118.00"):
        return pdf([[(40, 40, "SBI Card Monthly Statement"), (320, 98, "*Total Amount Due \\( ` \\)"), (340, 116, last), (60, 306, "Previous Balance"), (150, 306, "Payments"), (240, 306, "Purchases"), (320, 306, "Fee, Taxes"), (400, 306, "Total Outstanding"),
                     *((x, 336, v) for x, v in zip((60, 150, 240, 320, 400), ("50.00", "50.00", "0.00", "117.82", last))),
                     (35, 435, "Date"), (179, 435, "Transaction Details"), (371, 435, "Amount"), (157, 445, "for Statement Period: 19 Mar 26 to 18 Apr 26"),
                     (26, 462, "02 Apr 26"), (71, 462, "PAYMENT RECEIVED"), (381, 462, "50.00 C"),
                     (26, 474, "18 Apr 26"), (71, 474, "ANNUAL FEE \\(EXCL TAX 17.97\\)"), (381, 474, "99.85 D"), (71, 486, "IGST DB @ 18.00%"), (385, 486, "17.97 D")]])
    doc = readers.read(fee_bill(), "x.pdf")
    mine = {**CARD, "columns": {"date": [20 / W, 68 / W], "desc": [69 / W, 300 / W], "amount": [370 / W, 430 / W]}}
    for s in (template.fuller(doc, parse(doc)), template.read(doc, mine)):
        assert (s.status, s.opening, s.total_due) == ("ok", 5000, 11800), s.problem
        assert [(r.date.isoformat(), r.amount) for r in s.rows] == [("2026-04-02", 5000), ("2026-04-18", -9985), ("2026-04-18", -1797)]
        assert "IGST DB @ 18.00%" in s.rows[2].desc and "IGST" not in s.rows[1].desc
    assert parse(readers.read(fee_bill("900.00"), "x.pdf")).status != "ok"
    ready.post(upload(ready, "x.pdf", fee_bill()) + "/save", data={"bank": "SBI", "kind": "card", "last4": "1", "owner": "new", "new_name": "Rohan", "new_kind": "person"})
    assert {r["category"]: r["total"] for r in reports.charges(ready.app_store.c, "2026-04-01", "2027-03-31")} == {"Card fee": 9985, "GST on charges": 1797}


@pytest.mark.parametrize("total,status", [("4,000.00", "ok"), ("4,500.00", "unchecked")])
def test_hdfc_bill_with_rupee_signs_drawn_as_a_letter(total, status):
    def row(y, desc, amount, points="+ 12", plus=()):
        return [(25, y, "0%d/04/2026| 14:05" % (y // 20 - 14)), *([(110, y, desc)] if desc else []), *([(400, y, points)] if points else []), *plus, (470, y, "C"), (478, y, amount), (560, y, "l")]
    items = [(40, 40, "HDFC Bank Credit Card Statement"), (40, 60, "Billing Period"), (140, 60, "01 Apr, 2026 - 30 Apr, 2026"),
             (30, 100, "PREVIOUS STATEMENT DUES"), (180, 100, "PAYMENTS"), (270, 100, "PURCHASES"), (360, 100, "FINANCE CHARGES"), (460, 100, "TOTAL AMOUNT DUE"),
             *(i for x, v in zip((30, 180, 270, 360, 460), ("5,000.00", "5,000.00", "4,000.00", "0.00", total)) for i in ((x, 118, "C"), (x + 7, 118, v))),
             (330, 150, "MINIMUM DUE"), (450, 150, "DUE DATE"), (330, 168, "C"), (337, 168, "200.00"), (450, 168, "20 May, 2026"),
             (25, 280, "DATE & TIME"), (110, 280, "TRANSACTION DESCRIPTION"), (400, 280, "REWARDS"), (478, 280, "AMOUNT"), (555, 280, "PI"),
             *row(300, "CORNER SHOP", "1,500.00"), (110, 316, "CREDIT CARD PAYMENT \\(Ref#"), *row(320, "", "5,000.00", "", [(462, 320, "+")]), (110, 324, "0012345\\)"),
             *row(340, "RAIL TICKETS", "2,500.00")]
    doc = readers.read(pdf([items]), "x.pdf")
    st = parse(doc)
    assert (st.status, st.min_due, st.due_date.isoformat()) == (status, 20000, "2026-05-20"), st.problem
    mine = {"bank": "HDFC", "kind": "card", "fields": {}, "columns": {"date": [20 / W, 105 / W], "desc": [106 / W, 390 / W], "amount": [455 / W, 540 / W]}}
    for st in (st, template.read(doc, mine)):
        assert st.status == status and [r.amount for r in st.rows] == [-150000, 500000, -250000]
        assert ["CREDIT CARD PAYMENT" in r.desc for r in st.rows] == [False, True, False] and "0012345" in st.rows[1].desc


def fees(ready, page=1):  # noqa: F811
    head = [(42, 246, "Date"), (83, 246, "Merchant Name"), (380, 246, "Type"), (480, 246, "Points"), (560, 246, "Amount")]
    one = [(80, 60, "BOBCARD One Credit Card Statement \\(15 Dec 2026 - 14 Jan 2027\\)"), (234, 100, "Opening Balance"), (590, 100, "0.00"), (229, 180, "Total Amount Due"), (590, 180, "1,600.00"), *head,
           (83, 290, "SEASIDE HOTEL"), (42, 300, "20 Dec"), (83, 300, "Forex Fee = 10.00"), (261, 300, "Travel"), (480, 300, "7.00"), (560, 300, "1,000.00")]
    gst = [(83, 310, "GST @ 18% = 1.80"), (560, 322, "162,000.00")]
    two = [(42, 400, "05 Jan"), (83, 400, "BOOKSHOP"), (261, 400, "Shopping"), (480, 400, "2.00"), (560, 400, "600.00")]
    return pdf([one + gst + two] if page == 1 else [one, head + gst + two])


@pytest.mark.parametrize("page", [1, 2])
def test_forex_fee_inside_the_amount(ready, page):  # noqa: F811
    from fourwalls import reports
    raw = fees(ready, page)
    doc = readers.read(raw, "x.pdf")
    for s in (template.fuller(doc, parse(doc)), template.read(doc, ONE)):
        assert s.status == "ok" and [(r.amount, r.markup, r.markup_gst) for r in s.rows] == [(-100000, 1000, 180), (-60000, 0, 0)]
        assert "SEASIDE HOTEL" in s.rows[0].desc and "Fee" not in s.rows[0].desc and "GST" not in s.rows[0].desc
    path = upload(ready, "x.pdf", raw)
    assert ready.post(path + "/save", data={"bank": "OneCard", "kind": "card", "last4": "1", "owner": "new", "new_name": "Rohan", "new_kind": "person"}).status_code == 200
    c, year = ready.app_store.c, ("2026-04-01", "2027-03-31")
    assert {r["category"]: r["total"] for r in reports.charges(c, *year)} == {"Forex markup": 1000, "GST on charges": 180}
    cats, s = dict(reports.spending(c, *year, "month")[1]), reports.summary(c, *year)
    assert cats["Travel"] == 98820 and sum(cats.values()) == s["spent"] == s["money_out"] == 160000 and s["charges"] == 1180
    f = reports.forex(c, *year)
    assert [(r["markup"], r["gst"], r["total"], round(r["cost_pct"], 2)) for r in f] == [(1000, 180, 100000, 1.19)]
    tid = f[0]["id"]
    assert "Includes forex fee ₹10, GST ₹1.80" in ready.get("/transactions?m=all").text
    assert "₹988.20 for the purchase, ₹10 forex fee and ₹1.80 GST" in ready.get(f"/tx/{tid}").text
    assert "Not known" in ready.get("/charges?m=all").text
    # A corrected amount that cannot hold the fee drops it
    from fourwalls import ledger
    rows = {r["id"]: {k: r[k] for k in ("date", "descr", "amount", "balance")} for r in ledger.statement_rows(c, 1)}
    rows[tid]["amount"] = 100000
    ledger.fix(c, 1, rows, set(), [], 0, 160000)
    assert reports.charges(c, *year) == []


def test_refund_told_only_by_its_points():
    def bill(total):
        return pdf([[(80, 60, "BOBCARD One Credit Card Statement \\(15 Dec 2026 - 14 Jan 2027\\)"), (234, 100, "Opening Balance"), (590, 100, "0.00"), (229, 180, "Total Amount Due"), (590, 180, total),
                     (42, 246, "Date"), (83, 246, "Merchant Name"), (480, 246, "Points"), (560, 246, "Amount"),
                     (42, 300, "20 Dec"), (83, 300, "BOOKSHOP"), (480, 300, "7.00"), (560, 300, "700.00"),
                     (42, 340, "05 Jan"), (83, 340, "BOOKSHOP"), (480, 340, "-2.00"), (560, 340, "200.00")]])
    doc = readers.read(bill("500.00"), "x.pdf")
    for st in (parse(doc), template.read(doc, ONE)):
        assert (st.status, [r.amount for r in st.rows]) == ("ok", [-70000, 20000]), st.problem
    st = parse(readers.read(bill("650.00"), "x.pdf"))  # it does not explain this total, so nothing is guessed
    assert (st.status, [r.amount for r in st.rows]) == ("mismatch", [-70000, -20000])


@pytest.mark.parametrize("name", ["01_hdfc_savings.pdf", "03_hdfc_credit_card.pdf", "05_kotak_credit_card.pdf", "09_bob_onecard.pdf", "10_scapia_visa_rupay.pdf", "14_icici_huf_savings.pdf", "17_kotak_savings.pdf"])
def test_fuller_leaves_complete_descriptions_alone(name):
    doc = readers.read((S / name).read_bytes(), name)
    want = [r.desc for r in parse(doc).rows]
    assert [r.desc for r in template.fuller(doc, parse(doc)).rows] == want


HEAD = [(40, 60, "SBI Card Monthly Statement"), (40, 180, "Date"), (130, 180, "Transaction Details"), (450, 180, "Amount"), (130, 192, "for Statement Period: 19 Dec 26 to 18 Jan 27")]
WHO = {"bank": "SBI", "kind": "card", "last4": "72", "owner": "new", "new_name": "Asha", "new_kind": "person"}


def test_empty_bill_needs_no_marks(ready):  # noqa: F811
    ready.app_store.c.execute("INSERT INTO layouts VALUES('pdf:SBI:forstatementperiodto', ?)", (json.dumps(CARD),))
    path = upload(ready, "e.pdf", pdf([HEAD + [(40, 80, "Previous Balance 0.00"), (40, 95, "Total Amount Due 0.00")]]))
    text = ready.get(path).text
    assert "has no transactions, and its balance did not change" in text and "Save empty statement" in text
    assert ready.post(path + "/save", data=WHO).status_code == 400  # dates are needed
    assert ready.post(path + "/save", data={**WHO, "start": "2027-01-18", "end": "2026-12-19"}).status_code == 400
    assert ready.post(path + "/save", data={**WHO, "start": "2026-12-19", "end": "2027-01-18"}).status_code == 200
    s = ready.app_store.c.execute("SELECT * FROM statements").fetchone()
    assert (s["start"], s["end"], s["total_due"], s["status"]) == ("2026-12-19", "2027-01-18", 0, "ok")
    for p in ("/", "/import", "/people", "/attention", "/tax", "/plan"):
        assert ready.get(p).status_code == 200, p


def test_empty_bill_seen_for_the_first_time(ready):  # noqa: F811
    path = upload(ready, "e.pdf", pdf([HEAD + [(40, 80, "Previous Balance 0.00"), (40, 95, "Total Amount Due 0.00")]]))
    text = ready.get(path).text
    assert "credit card bill" in text and "has no transactions, and its balance did not change" in text


def test_empty_bill_without_totals_or_a_template(ready):  # noqa: F811
    ready.app_store.c.execute("INSERT INTO layouts VALUES('pdf:SBI:forstatementperiodto', ?)", (json.dumps(CARD),))
    assert "No transactions in this statement" in ready.get(upload(ready, "e.pdf", pdf([HEAD]))).text  # known layout, nothing to check it with
    ready.app_store.c.execute("DELETE FROM layouts")
    path = upload(ready, "f.pdf", pdf([HEAD + [(40, 400, "Page 1")]]))
    assert "It has no transactions" in ready.get(path).text
    assert "No transactions in this statement" in ready.post(path + "/empty").text
    switched = ready.post(path + "/kind", data={"kind": "savings"}).text
    assert "bank account statement" in switched and "Save empty statement" in switched


def test_unread_transactions_are_not_called_empty(ready):  # noqa: F811
    ready.app_store.c.execute("INSERT INTO layouts VALUES('pdf:SBI:forstatementperiodto', ?)", (json.dumps(CARD),))
    no_year = [(40, 210, "20 Dec"), (130, 210, "RAIL TICKETS"), (450, 210, "2,745.00")]
    moved = [(40, 80, "Previous Balance 100.00"), (40, 95, "Total Amount Due 900.00")]
    for extra in (no_year, moved):
        assert "Save empty statement" not in ready.get(upload(ready, "e.pdf", pdf([HEAD + extra]))).text
    # One quiet section does not hide the other's payments
    card = parse(readers.read(b"Credit Card Statement\nInternational: no transactions found\nDate,Details,Amount\n01/11/2026,A,20.00\n", "x.csv"))
    assert len(card.rows) == 1


@pytest.mark.parametrize("text,yes", [("No transactions found", 1), ("There were no transactions during this period", 1), ("NO TRANSACTIONS", 1), ("No transaction fee on UPI", 0), ("No transaction charges", 0)])
def test_words_for_empty(text, yes):
    doc = readers.read(f"Kotak Bank\n{text}\n".encode(), "x.csv")
    assert says_empty(doc, empty(doc)) == bool(yes)


def test_failed_marks_are_explained_and_layout_is_masked(ready):  # noqa: F811
    path = upload(ready, "x.pdf", statement())
    form = {"bank": "B", "kind": "savings", **boxes(T), "box_date": boxes(T)["box_desc"], "box_desc": boxes(T)["box_date"]}
    text = ready.post(path + "/map", data=form).text
    assert "What was inside your boxes" in text and "Corner Shop" in text
    layout = re.search(r"<textarea[^>]*>(.*?)</textarea>", text, re.S)[1]
    assert "99/99/9999" in layout and not re.search(r"[0-8]", re.sub(r"(?m)^(page .*|\d+:)|\b\d+-\d+ ", "", layout)) and "Asha" not in layout and "Corner" not in layout


def test_used_only_for_the_same_heading():
    doc = readers.read(statement(), "x.pdf")
    saved = {template.key(doc, T): T}
    assert template.best(readers.read(statement("12"), "y.pdf"), saved, None).template == T
    other = readers.read((S / "01_hdfc_savings.pdf").read_bytes(), "a.pdf")
    st = parse(other)
    assert template.best(other, saved, st) is st


def test_details_that_cannot_be_read_are_skipped():
    doc = readers.read(statement(), "x.pdf")
    st = template.read(doc, {**T, "fields": {"opening": [0, *f(30, 65, 200, 85)], "due_date": [0, *f(30, 65, 200, 85)], "closing": [9, 0, 0, 1, 1]}})
    assert st.status == "ok" and st.due_date is None


def test_bank_statement_that_mentions_credit_cards():
    head = "Date,Narration,Withdrawal,Deposit,Balance\n01/11/2026,A,20.00,,80.00\n02/11/2026,B,,5.00,85.00\n"
    assert parse(readers.read(("Get a credit card now\n" + head).encode(), "x.csv")).kind == "savings"
    assert parse(readers.read(("Payment due date reminder service\n" + head).encode(), "x.csv")).kind == "savings"
    card = parse(readers.read((S / "05_kotak_credit_card.pdf").read_bytes(), "x.pdf"))
    assert card.kind == "card" and card.status == "ok"


def boxes(t):
    return {**{f"box_{k}": f"0,{a:.4f},0.1,{b:.4f},0.2" for k, (a, b) in t["columns"].items()}, **{f"box_{k}": ",".join([str(b[0]), *(f"{v:.4f}" for v in b[1:])]) for k, b in t["fields"].items()}}


def test_point_save_and_remember(ready):  # noqa: F811
    path = upload(ready, "x.pdf", statement())
    assert path.startswith("/import/") and "Point at the data on the page" in ready.get(path).text
    assert "Just scroll" in ready.get(path + "/map").text
    r = ready.get(path + "/page/0")
    assert r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    assert ready.get(path + "/page/7").status_code == 400
    form = {"bank": "Test Bank", "kind": "savings", **boxes(T)}
    assert ready.post(path + "/map", data={**form, "box_date": "0,0.9,0,0.1,1"}).status_code == 400
    r = ready.post(path + "/map", data={k: v for k, v in form.items() if k != "box_date"})
    assert r.status_code == 400 and "Choose the date" in r.text and form["box_balance"] in r.text  # what was drawn is kept
    assert "they add up" in ready.post(path + "/map", data=form).text
    # Changing the type keeps the marks, and back again
    assert "credit card bill" in ready.post(path + "/kind", data={"kind": "card"}).text
    assert "bank account statement" in ready.post(path + "/kind", data={"kind": "savings"}).text
    owner = {"last4": "2333", "owner": "new", "new_name": "Asha Rao", "new_kind": "person"}
    ready.post(path + "/save", data={"bank": "Test Bank", "kind": "savings", **owner})
    assert "Your PDF templates" in ready.get("/import").text
    assert upload(ready, "y.pdf", statement("12")) == "/import" and "Added 1 file" in ready.get("/import").text  # read with the template, and the account is known
    key = re.search(r'name="key" value="([^"]+)"', ready.get("/import").text)[1]
    ready.post("/templates/delete", data={"key": key})
    assert "Your PDF templates" not in ready.get("/import").text


def test_wrong_type_can_be_switched(ready):  # noqa: F811
    path = upload(ready, "03_hdfc_credit_card.pdf")
    assert "credit card bill" in ready.get(path).text
    assert "bank account statement" in ready.post(path + "/kind", data={"kind": "savings"}).text
    assert "they add up" in ready.post(path + "/kind", data={"kind": "card"}).text


def test_locked_pdf_can_be_shown(ready):  # noqa: F811
    path = upload(ready, "07_sbi_credit_card.pdf")
    assert ready.get(path + "/map").status_code == 400
    ready.post(path + "/password", data={"password": "sample123"})
    assert ready.get(path + "/page/0").content[:4] == b"\x89PNG"
    assert ready.get(upload(ready, "04_kotak_savings.csv") + "/map").status_code == 400


def test_pages_asked_for_together(ready):  # noqa: F811
    """A browser asks for every page at once, and drawing two at the same time crashes the PDF library."""
    from concurrent.futures import ThreadPoolExecutor
    path = upload(ready, "17_kotak_savings.pdf")
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda n: ready.get(f"{path}/page/{n % 2}").status_code, range(16)))
    assert got == [200] * 16


def hdfc(last="37,330.00"):
    """Lines between the columns but none between the rows, headings centred over their columns, details over several lines, and a heading on the first page only."""
    pages = [[("01/06/26", ("UPI-FRESH BASKET GROCERS-FRESHBASKET", "@OKBANK-ABCD0000001-600000000001-UPI"), "0000600000000001", "450.00", "", "9,550.00"),
              ("02/06/26", ("NEFT CR-ABCD0000002-EXAMPLE SERVICES-", "SALARY JUNE"), "ABCDN000000002", "", "30,000.00", "39,550.00"),
              ("03/06/26", ("UPI-CITY CAFE-CITYCAFE@OKBANK-ABCD000", "0001-600000000003-LUNCH"), "0000600000000003", "220.00", "", "39,330.00")],
             [("05/06/26", ("ATW-400000XXXXXX0000-S1ANPU01-PUNE",), "0000000000001234", "2,000.00", "", last)]]
    out = []
    for n, rows in enumerate(pages):
        page = [(36, 40, "HDFC BANK Ltd. Statement of account"), (36, 55, "MR ASHA EXAMPLE"), (340, 55, "Account No : 50100000001234"), (340, 70, "From : 01/06/2026 To : 30/06/2026")]
        if not n:
            page += [(42, 113, "Date"), (155, 113, "Narration"), (292, 113, "Chq./Ref.No."), (364, 113, "Value Dt"), (403, 113, "Withdrawal Amt."), (468, 113, "Deposit Amt."), (531, 113, "Closing Balance")]
        y = 135
        for day, words, ref, paid, got, left in rows:
            page += [(36, y, day), (72, y, words[0]), (284, y, ref), (362, y, day)] + [(x - 4.2 * len(v), y, v) for x, v in ((462, paid), (526, got), (590, left)) if v]
            page += [(72, y + 10, w) for w in words[1:]]
            y += 10 * len(words) + 2
        out.append(page)
    lines = "0.5 w " + "".join(f"{x} {H - 100} m {x} {H - 400} l S " for x in (34, 70, 282, 360, 400, 464, 528, 592)) + "".join(f"34 {H - y} m 592 {H - y} l S " for y in (100, 120, 400))
    return pdf(out, lines)


def test_page_with_no_lines_between_rows(ready):  # noqa: F811
    doc = readers.read(hdfc(), "x.pdf")
    st = template.fuller(doc, parse(doc))
    assert (st.bank, st.kind, st.status, st.last4) == ("HDFC", "savings", "ok", "1234"), st.problem
    assert [(r.date.day, r.amount) for r in st.rows] == [(1, -45000), (2, 3000000), (3, -22000), (5, -200000)]
    assert "FRESH BASKET GROCERS" in st.rows[0].desc and st.rows[0].desc.endswith("600000000001-UPI") and st.rows[1].desc.endswith("SALARY JUNE")
    assert "CITY CAFE" in st.rows[2].desc and "LUNCH" in st.rows[2].desc and st.rows[0].ref == "0000600000000001"
    assert "4 transactions found, and they add up" in ready.get(upload(ready, "x.pdf", hdfc())).text
    assert parse(readers.read(hdfc("30,000.00"), "x.pdf")).status == "mismatch"
