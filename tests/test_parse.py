from datetime import date
from pathlib import Path

import pytest

from fourwalls import readers
from fourwalls.parse import check, header_roles, is_investment, parse, parse_date, parse_deel, rupees, to_paise

S = Path(__file__).parent.parent / "samples"


def load(name, password=None):
    return readers.read((S / name).read_bytes(), name, password)


@pytest.mark.parametrize("name,pw,bank,kind,holder,last4,rows,final", [
    ("01_hdfc_savings.pdf", None, "HDFC", "savings", "MR ROHAN MEHTA", "1234", 14, 17005391),
    ("02_hdfc_current.xlsx", None, "HDFC", "current", "M/S. MEHTA DIGITAL SERVICES", "5678", 12, 38044950),
    ("03_hdfc_credit_card.pdf", None, "HDFC", "card", "ROHAN MEHTA", "4417", 10, 2576410),
    ("04_kotak_savings.csv", None, "Kotak", "savings", "KAVYA MEHTA", "2468", 7, 10344538),
    ("05_kotak_credit_card.pdf", None, "Kotak", "card", "KAVYA MEHTA", "9035", 7, 470982),
    ("06_sbi_savings.xls", None, "SBI", "savings", "Mr. ROHAN K MEHTA", "1357", 4, 2829870),
    ("07_sbi_credit_card.pdf", "sample123", "SBI", "card", "KAVYA MEHTA", "72", 5, 362530),
    ("08_icici_current.xlsx", None, "ICICI", "current", "MEHTA DIGITAL SERVICES", "8642", 5, 8110900),
    ("09_bob_onecard.pdf", None, "OneCard", "card", "Rohan Mehta", "7781", 4, 170900),
    ("10_scapia_visa_rupay.pdf", None, "Scapia", "card", "ROHAN MEHTA", "3306", 5, 1141580),
    ("14_icici_huf_savings.pdf", None, "ICICI", "savings", "ROHAN MEHTA HUF", "9753", 3, 7238800),
])
def test_samples(name, pw, bank, kind, holder, last4, rows, final):
    st = parse(load(name, pw))
    assert (st.bank, st.kind, st.holder, st.last4, len(st.rows)) == (bank, kind, holder, last4, rows)
    assert st.status == "ok", st.problem
    assert (st.total_due if kind == "card" else st.closing) == final


def test_kotak_pdf_with_double_printed_text():
    """The file name says nothing here, so bank, name and number must come from the page."""
    st = parse(readers.read((S / "17_kotak_savings.pdf").read_bytes(), "statement.pdf"))
    assert (st.bank, st.kind, st.holder, st.last4, st.status) == ("Kotak", "savings", "Kavya Mehta", "2468", "ok"), st.problem
    assert (st.start.isoformat(), st.end.isoformat(), st.opening, st.closing) == ("2026-11-01", "2026-11-30", 4732000, 13441488)
    assert [r.amount for r in st.rows] == [9540000, -500000, -429900, 129950, -30562]
    assert st.rows[2].desc == "UPI/Style Street Clothing/631800776655/Paid via example app"


def test_payments_do_not_name_the_bank_or_type():
    st = parse(readers.read(b"Kotak Bank\nNo,Date,Details,Amount,Dr/Cr\n1,01/11/2026,ICICI CREDIT CARD STATEMENT TOTAL AMOUNT DUE,20.00,DR\n", "x.csv"))
    assert (st.bank, st.kind) == ("Kotak", "savings")


def test_date_without_a_year():
    end = date(2027, 1, 14)
    assert [parse_date(x, end)[0] for x in ("20 Dec", "05 Jan", "14Jan", "15 Jan", "31 Feb", "10 Rent")] == [date(2026, 12, 20), date(2027, 1, 5), end, date(2026, 1, 15), None, None]
    assert parse_date("20 Dec")[0] is None and parse_date("05 Jan 99.50", end) == (date(2027, 1, 5), "99.50")


def test_debit_credit_heading():
    assert header_roles(["Date", "Details", "Debit/Credit(₹)", "Balance"]) == {"date": 0, "desc": 1, "amount": 2, "balance": 3}
    assert header_roles(["Date", "Details", "Amount", "Debit/Credit"]) == {"date": 0, "desc": 1, "amount": 2, "drcr": 3}


def test_every_way_of_reading_a_pdf_agrees():
    """Word positions and plain lines must work alone: real PDFs often have no ruled lines."""
    for name in ("01_hdfc_savings.pdf", "03_hdfc_credit_card.pdf", "14_icici_huf_savings.pdf", "10_scapia_visa_rupay.pdf"):
        doc = load(name)
        want = [(r.date, r.amount) for r in parse(doc).rows]
        for grid in list(doc.candidates):
            doc.candidates = [grid]
            st = parse(doc)
            assert st.status == "ok", (name, st.problem)
            assert [(r.date, r.amount) for r in st.rows] == want


def test_card_dates():
    st = parse(load("03_hdfc_credit_card.pdf"))
    assert (st.due_date.isoformat(), st.end.isoformat(), st.min_due) == ("2026-12-15", "2026-11-25", 128800)


def test_password():
    with pytest.raises(readers.NeedPassword):
        load("07_sbi_credit_card.pdf")
    with pytest.raises(readers.NeedPassword):
        load("07_sbi_credit_card.pdf", "wrong")


def test_wrong_amount_is_caught():
    st = parse(load("01_hdfc_savings.pdf"))
    st.rows[3].amount -= 100
    assert check(st).status == "mismatch"
    st = parse(load("03_hdfc_credit_card.pdf"))
    del st.rows[2]
    assert check(st).status == "mismatch"


CSV = """Date,Narration,Withdrawal,Deposit,Balance
{}
"""


def make(lines, head=CSV):
    return parse(readers.read(head.format("\n".join(lines)).encode(), "x.csv"))


def test_newest_first_is_reversed():
    st = make(["03/11/2026,B,,50.00,130.00", "02/11/2026,A,20.00,,80.00"])
    assert st.status == "ok" and [r.desc for r in st.rows] == ["A", "B"] and st.opening == 10000


def test_missing_row_is_caught():
    assert make(["01/11/2026,A,20.00,,80.00", "03/11/2026,B,,50.00,150.00"]).status == "mismatch"


def test_single_amount_column_uses_balance_for_direction():
    st = parse(readers.read(b"Opening Balance,100.00\nDate,Description,Amount,Balance\n01/11/2026,A,20.00,80.00\n02/11/2026,B,5.00,85.00\n", "x.csv"))
    assert st.status == "ok" and [r.amount for r in st.rows] == [-2000, 500]


def test_pages_without_repeated_heading():
    doc = load("01_hdfc_savings.pdf")
    g = doc.candidates[0]
    doc.candidates = [g[:6] + [[]] + g[6:]]
    assert len(parse(doc).rows) == 14


def test_html_and_encodings():
    html = "<table><tr><th>Date</th><th>Narration</th><th>Debit</th><th>Credit</th><th>Balance</th></tr><tr><td>01/11/2026</td><td>A &amp; B</td><td>1.00</td><td></td><td>9.00</td></tr></table>"
    for raw in (html.encode(), html.encode("utf-16")):
        st = parse(readers.read(raw, "bank.xls"))
        assert st.rows[0].desc == "A & B" and st.rows[0].amount == -100


def test_bad_files():
    for raw in (b"", b"   ", b"%PDF-1.4 broken", b"PK\x03\x04broken", b"\x00\x01\x02\x03"):
        with pytest.raises(readers.Unreadable):
            readers.read(raw, "x")


def test_unknown_columns_then_learned():
    raw = b"When,What,Gone,Came,Left\n01/11/2026,A,20.00,,80.00\n"
    doc = readers.read(raw, "x.csv")
    assert parse(doc) is None
    roles = {"date": 0, "desc": 1, "debit": 2, "credit": 3, "balance": 4}
    assert parse(doc, {"when|what|gone|came|left": roles}).rows[0].amount == -2000


def test_scanned_page():
    import io
    import pdfplumber
    with pdfplumber.open(S / "01_hdfc_savings.pdf") as pdf:
        buf = io.BytesIO()
        pdf.pages[0].to_image(resolution=220).original.convert("RGB").save(buf, "PDF", resolution=220)
    doc = readers.read(buf.getvalue(), "scan.pdf")
    st = parse(doc)
    assert doc.ocr and st.ocr and len(st.rows) == 14 and st.status == "ok", st.problem


def test_small_parts():
    assert to_paise("1,23,456.78 Cr") == (12345678, "CR")
    assert to_paise("₹ 500.00Dr") == (50000, "DR")
    assert to_paise("(12.50)") == (-1250, None)
    assert to_paise("-") == (None, None)
    assert rupees(1234567890) == "1,23,45,678.90" and rupees(-10000) == "-100" and rupees(99999) == "999.99"
    assert parse_date("05/11/2026 | 14:21 SHOP")[0].isoformat() == "2026-11-05"
    assert parse_date("31/02/2026")[0] is None
    assert header_roles(["Date", "Hello"]) is None


def test_other_exports():
    deel = parse_deel(load("11_deel_transactions.csv"))
    assert [(d["type"], d["net"]) for d in deel] == [("payment", 480000), ("withdrawal", -479500)]
    for n in ("12_mutual_fund_cas.pdf", "13_stock_holdings.csv", "15_zerodha_tradebook.csv"):
        assert is_investment(load(n))
    assert not is_investment(load("01_hdfc_savings.pdf"))
