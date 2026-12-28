"""Reading a PDF from places pointed at, on a page whose headings say nothing useful."""
import re

import pytest

from conftest import S
from fourwalls import readers, template
from fourwalls.parse import parse
from test_web import ready, upload, web  # noqa: F401  (fixtures)

W, H = 595, 842


def pdf(pages):
    """A tiny PDF from [(x, y from the top, text), ...] per page."""
    out = [b"<</Type/Catalog/Pages 2 0 R>>", b"", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    kids = []
    for items in pages:
        body = "".join(f"BT /F 8 Tf {x} {H - y} Td ({t}) Tj ET\n" for x, y, t in items).encode()
        out += [b"<</Length %d>>stream\n%s\nendstream" % (len(body), body),
                b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]/Resources<</Font<</F 3 0 R>>>>/Contents %d 0 R>>" % (W, H, len(out) + 1)]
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
    page = ready.get(upload(ready, "y.pdf", statement("12"))).text
    assert "Read with your own template for Test Bank" in page and "they add up" in page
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
