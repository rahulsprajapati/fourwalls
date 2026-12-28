"""Employees' accounts can be looked at, but never change the family's own figures."""
from datetime import date

import pytest

from fourwalls import invest, ledger, reports, tax
from fourwalls.parse import Row, Statement
from test_web import add, ready, upload, web  # noqa: F401  (fixtures)

JUNE = ("2026-06-01", "2026-06-30")


def st(kind, last4, rows):
    return Statement("x", rows=[Row(date(2026, 6, d), text, ref, amount) for d, text, ref, amount in rows], bank="HDFC", kind=kind, last4=last4, start=date(2026, 6, 1), end=date(2026, 6, 30), status="ok")


@pytest.fixture
def paid(c):
    """An owner whose business pays Asha, and Asha's own statement showing the same payment."""
    me = ledger.add_entity(c, "Rohan Test", "person")
    biz = ledger.add_entity(c, "Rohan Services", "business", me)
    ledger.save(c, st("current", "1111", [(1, "INVOICE ACME", "", 10000000), (2, "NEFT DR-ASHA EXAMPLE-JUNE", "600000000009", -3000000)]), biz, "a")
    before = figures(c, me)
    asha = ledger.add_entity(c, "Asha Example", "person", staff=True)
    ledger.save(c, st("savings", "2222", [(2, "NEFT CR-ROHAN SERVICES-JUNE", "600000000009", 3000000), (3, "UPI-CITY CAFE", "", -22000), (4, "ATM WDL PUNE", "", -200000)]), asha, "b")
    return c, me, asha, before


def figures(c, me):
    return (reports.summary(c, *JUNE), reports.overview(c, *JUNE), reports.spending(c, *JUNE, "month"), reports.wallets(c, *JUNE), reports.atm_table(c, ["2026-06"]), invest.net_worth(c, []),
            [o["id"] for o in tax.taxpayers(c)], [tuple(t) for t in c.execute("SELECT id, kind, category, biz_pct, pair FROM v")])


def test_employee_changes_nothing_of_the_family(paid):
    c, me, asha, before = paid
    assert figures(c, me) == before and before[0]["business"] == 3000000
    assert reports.summary(c, *JUNE, asha)["spent"] == 22000
    assert dict(reports.spending(c, *JUNE, "month", asha)[1]) == {"Food": 22000}
    assert [o["name"] for o in ledger.owners(c)] == ["Rohan Test", "Rohan Services"] and len(ledger.owners(c, True)) == 3


def test_marking_someone_later_repairs_the_totals(paid):
    c, me, asha, before = paid
    ledger.set_staff(c, asha, False)
    assert reports.summary(c, *JUNE)["business"] == 0 and len(reports.wallets(c, *JUNE)) == 1  # counted as family: the pay looks like a transfer
    ledger.set_staff(c, asha, True)
    assert figures(c, me) == before


def test_employee_rules(paid):
    c, me, asha, _ = paid
    with pytest.raises(ValueError, match="employee"):
        ledger.merge(c, asha, me)
    shop = ledger.add_entity(c, "Asha Traders", "business", asha)
    assert c.execute("SELECT staff FROM entities WHERE id=?", (shop,)).fetchone()[0] == 1
    with pytest.raises(ValueError):
        ledger.set_staff(c, shop, False)


def test_employee_pages(ready):  # noqa: F811
    assert "They work for me" in ready.get(upload(ready, "01_hdfc_savings.pdf")).text
    add(ready, "01_hdfc_savings.pdf", new_name="Asha Example", staff="on")
    assert "<td>Asha Example<small>Employee</small></td>" in ready.get("/import").text
    assert "Employee, not in your totals or tax" in ready.get("/people").text
    assert 'href="/tx/' not in ready.get("/transactions?m=all").text
    rows = ready.get("/transactions?m=all&owner=1").text
    tx = rows.split('href="/tx/')[1].split('"')[0]
    assert ready.post(f"/tx/{tx}", data={"kind": "expense", "category": "Food"}).status_code == 200
    assert "category=Food" in ready.get("/spending?by=year&owner=1&start=2026-01-01&end=2026-12-31").text
    assert "Asha Example" not in ready.get("/cash").text
    ready.post("/people/1/staff", data={})
    assert 'href="/tx/' in ready.get("/transactions?m=all").text
