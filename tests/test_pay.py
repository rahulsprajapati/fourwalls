"""Marking salaries, dividing TDS between employees, and advance tax counted on its own."""
import io
from datetime import date

import pytest
from openpyxl import load_workbook

from fourwalls import export, ledger, reports, tax
from fourwalls.parse import Row, Statement
from test_web import ready, web  # noqa: F401  (fixtures)

FY = ("2026-04-01", "2027-03-31")
L = 100_000  # Rs 1,000 in paise


def st(kind, last4, rows):
    return Statement("x", rows=[Row(date(2026, 6, d), text, ref, amount) for d, text, ref, amount in rows], bank="HDFC", kind=kind, last4=last4, start=date(2026, 6, 1), end=date(2026, 6, 30), status="ok")


def fill(c):
    me = ledger.add_entity(c, "Rohan Test", "person")
    biz = ledger.add_entity(c, "Rohan Services", "business", me)
    names = [ledger.add_entity(c, n, k, staff=True) for n, k in (("Asha Example", "person"), ("Bela Example", "person"), ("Chitra Example", "person"), ("Example HUF", "huf"))]
    ledger.save(c, st("current", "1111", [(1, "INVOICE ACME", "", 1000 * L), (2, "NEFT DR-ASHA EXAMPLE", "600000000009", -50 * L), (2, "NEFT DR-B EX", "600000000010", -50 * L), (3, "NEFT DR-XYZ", "", -40 * L), (3, "NEFT DR-PQR", "", -70 * L),
                                          (6, "CBDT TAX PAYMENT", "", -28 * L), (15, "CBDT TAX PAYMENT 2", "", -60 * L)]), biz, "a")
    ledger.save(c, st("savings", "2222", [(2, "NEFT CR ROHAN", "600000000010", 50 * L)]), names[1], "b")  # only Bela's own statement is imported
    return me, names, [r["id"] for r in c.execute("SELECT id FROM v ORDER BY id")]


@pytest.fixture
def paid(c):
    me, names, ids = fill(c)
    for tid, who, amount in zip(ids[1:5], names, (50, 50, 40, 70)):
        ledger.mark(c, tid, "salary", {who: amount * L})
    ledger.mark(c, ids[5], "tds", dict(zip(names, (12 * L, 6 * L, 6 * L, 4 * L))))
    ledger.mark(c, ids[6], "advance")
    return c, me, names, ids


def test_guesses(c):
    _, names, ids = fill(c)
    assert {r["id"]: r["guess"] for r in reports.pay(c, *FY)[1]} == {ids[1]: names[0], ids[2]: names[1], ids[5]: None, ids[6]: None}  # by name, and by the reference in Bela's own statement


def test_each_person_and_each_kind_of_tax(paid):
    c, me, names, ids = paid
    people, rows = reports.pay(c, *FY)
    assert {p["id"]: (p["salary"] // L, p["tds"] // L, p["total"] // L) for p in people} == dict(zip(names, ((50, 12, 62), (50, 6, 56), (40, 6, 46), (70, 4, 74))))
    assert not any(r["left"] for r in rows) and len(rows) == 6
    f = tax.facts(c, me, "2026", date(2026, 7, 1))
    assert f["paid"] == [("2026-06-15", 60 * L)] and f["credit"] == 0 and f["tds_paid"] == 28 * L
    assert f["costs"][0] == (50 + 50 + 40 + 70 + 28) * L and not f["stop"]  # pay before TDS is the cost; advance tax is not
    s = reports.summary(c, *FY)
    assert (s["income_tax"], s["tds"], s["tax"]) == (60 * L, 28 * L, 88 * L)
    assert c.execute("SELECT category FROM tx WHERE id=?", (ids[4],)).fetchone()[0] == "Professional fees"  # an HUF cannot have a salary
    sheet = [r for r in load_workbook(io.BytesIO(export.workbook(c, me, "2026", date(2026, 7, 1))))["Salaries and TDS"].iter_rows(values_only=True)]
    assert len(sheet) == 1 + 8 + 1 and sheet[-1][7] == 238000 and sheet[-2][3] == "May 2026"


def test_tds_counts_in_the_month_it_is_for(paid):
    c, me, names, ids = paid
    tds = lambda *span: {p["id"]: (p["tds"] // L, {k: v // L for k, v in p["months"].items()}) for p in reports.pay(c, *span)[0] if p["tds"]}
    assert ledger.tds_months("2027-01-07")[:3] == ["2026-12", "2027-01", "2026-11"]
    may, june = ("2026-05-01", "2026-05-31"), ("2026-06-01", "2026-06-30")
    assert tds(*may)[names[0]] == (12, {"2026-05": 12}) and not tds(*june)  # paid on 6 June for May
    assert [r["id"] for r in reports.pay(c, *may)[1]] == [ids[5]] and ids[5] in {r["id"] for r in reports.pay(c, *june)[1]}  # listed in both
    ledger.mark(c, ids[5], "tds", {names[0]: 17 * L, names[1]: 11 * L}, "2026-03")
    assert not tds(*FY) and tds("2025-04-01", "2026-03-31") == {names[0]: (17, {"2026-03": 17}), names[1]: (11, {"2026-03": 11})}
    assert tds("0000-01-01", "9999-12-31")[names[0]][0] == 17
    assert not any(r[2] == "TDS" for r in load_workbook(io.BytesIO(export.workbook(c, me, "2026", date(2026, 7, 1))))["Salaries and TDS"].iter_rows(values_only=True))
    for month in ("2026-07", "nonsense"):
        with pytest.raises(ValueError):
            ledger.mark(c, ids[5], "tds", {names[0]: L}, month)
    with pytest.raises(ValueError):
        ledger.mark(c, ids[5], "tds")


def test_advance_tax_is_for_the_payer_and_a_year(paid):
    c, me, names, ids = paid
    year = lambda fy: tax.facts(c, me, fy, date(2026, 7, 1))["paid"]
    assert ledger.tax_years("2027-03-31") == ["2026", "2025", "2024"] and ledger.tax_years("2027-04-01")[0] == "2027"
    row = lambda: next(r for r in reports.pay(c, *FY)[1] if r["id"] == ids[6])
    assert (row()["advance"], row()["left"], row()["given"]) == ("2026", 0, []) and len(year("2026")) == 1
    ledger.mark(c, ids[6], "advance", fy="2025")  # paid in June for the year that ended in March
    assert row()["advance"] == "2025" and year("2026") == []
    c.execute("UPDATE tx SET date='2027-06-15', tax_fy='2026' WHERE id=?", (ids[6],))
    assert year("2026") == [("2027-06-15", 60 * L)]
    sheet = load_workbook(io.BytesIO(export.workbook(c, me, "2026", date(2027, 7, 1))))["Tax and TDS"]
    assert [r[6] for r in sheet.iter_rows(min_row=2, values_only=True)] == [28000, 60000]
    for fy in ("2028", "x"):
        with pytest.raises(ValueError):
            ledger.mark(c, ids[6], "advance", fy=fy)
    ledger.mark(c, ids[6], "clear")
    assert c.execute("SELECT tax_fy FROM tx WHERE id=?", (ids[6],)).fetchone()[0] == ""


def test_card_charges_are_not_tax(c):
    me = ledger.add_entity(c, "Rohan Test", "person")
    ledger.save(c, st("card", "3333", [(14, "CBDT TAX PAYMENT", "", -10084960), (16, "CITY CAFE", "", -50000)]), me, "a")
    tid = c.execute("SELECT id FROM v WHERE amount=-10084960").fetchone()[0]
    before = reports.summary(c, *FY)
    ledger.mark(c, tid, "advance", tax=10000000)
    s = reports.summary(c, *FY)
    assert (s["income_tax"], s["tax"], s["charges"], s["spent"]) == (10000000, 10000000, 84960, 84960 + 50000)
    assert (s["left"], s["money_out"]) == (before["left"], before["money_out"])  # the same money, only named better
    assert tax.facts(c, me, "2026", date(2026, 7, 1))["paid"] == [("2026-06-14", 10000000)]
    assert [(r["category"], r["total"], r["n"]) for r in reports.charges(c, *FY)] == [("Card fee", 84960, 1)]
    assert dict(reports.spending(c, *FY, "month")[1])["Card fee"] == 84960
    assert reports.pay(c, *FY)[1][0]["tax_fee"] == 84960
    sheet = load_workbook(io.BytesIO(export.workbook(c, me, "2026", date(2026, 7, 1))))["Tax and TDS"]
    assert sheet.cell(2, 7).value == 100000
    for bad in (0, -1, 10084961):
        with pytest.raises(ValueError):
            ledger.mark(c, tid, "advance", tax=bad)
    ledger.edit(c, tid, "expense", "Shopping", 0)
    assert reports.summary(c, *FY)["charges"] == 0 and reports.summary(c, *FY)["spent"] == 10084960 + 50000


def test_update_gives_old_marks_a_month(paid):
    from fourwalls import db
    c, _, _, ids = paid
    c.executescript("ALTER TABLE shares DROP COLUMN month;" + db.UPGRADES[9])
    assert {r[0] for r in c.execute("SELECT month FROM shares WHERE tx_id=?", (ids[5],))} == {"2026-05"}


def test_marks_survive_and_can_be_removed(paid):
    c, me, names, ids = paid
    ledger.refresh(c)
    assert len(reports.pay(c, *FY)[0]) == 4
    for bad in ({names[0]: 29 * L}, {me: L}, {names[0]: -L}, {999: L}):
        with pytest.raises(ValueError):
            ledger.mark(c, ids[5], "tds", bad)
    with pytest.raises(ValueError):
        ledger.mark(c, ids[1], "salary")
    assert sum(p["tds"] for p in reports.pay(c, *FY)[0]) == 28 * L  # a refused change alters nothing
    ledger.mark(c, ids[5], "tds", {names[0]: 12 * L})
    assert next(r for r in reports.pay(c, *FY)[1] if r["id"] == ids[5])["left"] == 16 * L
    ledger.mark(c, ids[6], "clear")
    assert tax.facts(c, me, "2026", date(2026, 7, 1))["paid"] == []
    ledger.edit(c, ids[1], "expense", "Rent", 0)
    ledger.undo(c, 1)
    assert c.execute("SELECT count(*) FROM shares").fetchone()[0] == 0


def test_marks_move_to_the_overlapping_statement(paid):
    c, me, names, ids = paid
    again = st("current", "1111", [(6, "CBDT TAX PAYMENT", "", -28 * L), (15, "CBDT TAX PAYMENT 2", "", -60 * L)])
    ledger.save(c, again, c.execute("SELECT entity_id FROM accounts WHERE last4='1111'").fetchone()[0], "c")
    ledger.undo(c, 1)
    assert sum(p["tds"] for p in reports.pay(c, *FY)[0]) == 28 * L and tax.facts(c, me, "2026", date(2026, 7, 1))["paid"] == [("2026-06-15", 60 * L)]


def test_pages(ready):  # noqa: F811
    c = ready.app_store.c
    me, names, ids = fill(c)
    page = ready.get("/salaries?m=2026-06").text
    assert all(f'<option value="{n}" selected>' in page for n in names[:2]) and "Not marked yet" not in page  # the guesses are already chosen
    ready.post(f"/tx/{ids[3]}", data={"kind": "expense", "category": "Salaries paid", "biz_pct": "100"})  # changed by hand, with nobody named yet
    done = ready.post(f"/tx/{ids[3]}/mark", data={"what": "salary", "whole": names[2], "back": "2026-06"}).text
    assert "Chitra Example ₹40,000" in done and f'action="/tx/{ids[3]}/mark"' not in done
    r = ready.post(f"/tx/{ids[1]}/mark", data={"what": "salary", "whole": names[0], "back": "2026-06"})
    assert r.url.path == "/salaries" and "₹50,000" in r.text
    parts = {f"to_{n}": a for n, a in zip(names, ("12,000", "6000", "6000", "4000"))}
    assert "Divide ₹28,000 of TDS between several people" in ready.get("/salaries?m=2026-06").text
    assert "TDS of Apr 2026 for" in ready.post(f"/tx/{ids[5]}/mark", data={"what": "tds", "whole": "", **parts, "month": "2026-04"}).text
    page = ready.get("/salaries?m=fy2026").text
    assert '<td>Asha Example</td><td class="n">₹62,000</td><td class="n">₹12,000</td><td class="n">₹50,000</td>' in page  # full pay, TDS, bank
    assert "TDS for Apr 2026" in page and "Tax held back, by month (TDS)" in page
    assert "more than the payment" in ready.post(f"/tx/{ids[5]}/mark", data={"what": "tds", **parts, f"to_{names[0]}": "12001"}).text
    assert "advance tax for FY 2026-27: ₹59,000.50 of tax" in ready.post(f"/tx/{ids[6]}/mark", data={"what": "advance", "tax": "59,000.50", "fy": "2026"}).text
    assert "₹999.50" in ready.get("/salaries?m=2026-06").text and "₹59,000.50" in ready.get(f"/tax?who={me}&fy=2026").text
    ready.post(f"/tx/{ids[6]}/mark", data={"what": "advance", "tax": ""})
    text = ready.get(f"/tax?who={me}&fy=2026").text
    assert "Tax held back for employees" in text and "₹28,000" in text and "₹60,000" in text
    assert ready.post("/people", data={"name": "New Person", "kind": "person", "staff": "on", "back": "1"}).url.path == "/salaries"


def test_same_split_as_last_time(paid):
    c, me, names, ids = paid
    parts = dict(zip(names, (12 * L, 6 * L, 6 * L, 4 * L)))
    row = lambda tid: c.execute("SELECT * FROM v WHERE id=?", (tid,)).fetchone()
    assert ledger.last_split(c, row(ids[6])) == {"date": "2026-06-06", "parts": parts}
    assert ledger.last_split(c, row(ids[5])) is None  # never its own split, and salaries do not count
    ledger.mark(c, ids[6], "tds", {names[0]: 60 * L})
    assert ledger.last_split(c, row(ids[5]))["parts"] == {names[0]: 60 * L}  # filled in backwards: the next one after it


def test_same_split_button(ready):  # noqa: F811
    c = ready.app_store.c
    _, names, ids = fill(c)
    assert "data-same" not in ready.get("/salaries?m=2026-06").text + ready.get(f"/tx/{ids[6]}").text
    ledger.mark(c, ids[5], "tds", {names[0]: 20 * L, names[1]: 8 * L})
    for page in (ready.get("/salaries?m=2026-06").text, ready.get(f"/tx/{ids[6]}").text):
        assert page.count("Same TDS as last time, 6 Jun 2026") == 1 and 'data-last="20000.00"' in page and 'data-last="8000.00"' in page and 'data-last=""' in page
