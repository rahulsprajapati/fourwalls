from datetime import date

import pytest

from fourwalls import ledger, loans, plan, reports, tax
from fourwalls.parse import Row, Statement
from test_web import ready, web  # noqa: F401


@pytest.mark.parametrize("text,amount,want", [
    ("ACH D-LIC HOUSING FINANCE", -1, ("expense", "Loan / EMI")), ("GOLD LOAN EMI 22", -1, ("expense", "Loan / EMI")), ("SBI HOUSING LN 3344", -1, ("expense", "Loan / EMI")), ("LIC PREMIUM", -1, ("expense", "Insurance")),
    ("HOME LOAN PROCESSING FEE", -1, ("charge", "Bank fee")), ("LOAN DISBURSEMENT 99", 1, ("transfer", "Loan received")), ("LOAN INTEREST FROM RAVI", 1, ("income", "Interest")), ("LOAN EMI REFUND", 1, ("refund", "Refund"))])
def test_sorting(text, amount, want):
    for kind in ("savings", "current"):
        assert ledger.classify(text, amount, kind)[:2] == want


@pytest.fixture
def family(ready):  # noqa: F811
    c = ready.app_store.c
    me, wife = ledger.add_entity(c, "Asha Example", "person"), ledger.add_entity(c, "Ravi Sample", "person")

    def put(who, kind, last4, rows):
        rows = [Row(date(2026, m, 5), d, "", a * 100, None) for m, d, a in rows]
        ledger.save(c, Statement(file="x", bank="HDFC", kind=kind, last4=last4, rows=rows, start=date(2026, 4, 1), end=date(2026, 6, 30), status="unchecked"), who, last4)
    put(me, "current", "1", [(m, "INVOICE ACME", 200000) for m in (4, 5, 6)] + [(m, f"ACH D- XYZ CAPITAL LOAN EMI 7788-0{m}", -30000) for m in (4, 5, 6)] + [(6, "LOAN DISBURSEMENT XYZ", 500000)])
    put(wife, "savings", "2", [(m, "SALARY BETA", 100000) for m in (4, 5, 6)] + [(m, f"NACH HOMEFIRST 5566-0{m}", -40000) for m in (4, 5, 6)] + [(6, "HOMEFIRST LOAN PREPAYMENT", -200000)])
    return ready


SPAN = ("2026-04-01", "2026-06-30")


def test_loans(family):
    c = family.app_store.c
    s = lambda: reports.summary(c, *SPAN)
    assert s()["income"] == 900000_00 and s()["business"] == 0  # borrowed money is no income, and an EMI is no business cost by itself
    page = family.get("/loans").text
    assert 'value="ACH D- XYZ CAPITAL LOAN EMI 7788-0"' in page and "3 payments" in page
    # A home loan whose text never says loan
    assert family.post("/loans", data={"name": "Flat", "words": "homefirst", "use": "home"}).status_code == 200
    assert {r[0] for r in c.execute("SELECT category FROM v WHERE descr LIKE '%HOMEFIRST%'")} == {"Loan / EMI"}
    # Only the interest of a business loan counts, by the bank's figures
    ledger.edit(c, c.execute("SELECT id FROM v WHERE descr LIKE '%7788-04'").fetchone()[0], "expense", "Loan / EMI", 100)
    t = family.post("/loans", data={"name": "Work loan", "words": "XYZ CAPITAL LOAN EMI", "use": "business"}).text
    assert s()["business"] == 0 and "none of this year" in t
    t = family.post("/loans/2/year", data={"fy": "2026", "interest": "23,456.70", "principal": "66,543.30"}).text
    assert abs(s()["business"] - 23456_70) <= 2 and "23,456" in t
    assert abs(sum(tax._cost(r) for r in c.execute("SELECT * FROM v WHERE descr LIKE '%XYZ CAPITAL LOAN EMI%'")) - 23456_70) <= 2
    assert s()["spent"] + s()["business"] == 410000_00
    assert "26.1% business" in family.get("/transactions?m=2026-05").text and family.get("/tx/2").status_code == 200
    # The certificate covers the whole year while only three EMIs are paid: the share is what counts
    family.post("/loans/2/year", data={"fy": "2026", "interest": "90000", "principal": "270000"})
    assert s()["business"] == 22500_00
    # EMIs have their own line, and paying a loan off early is not a habit
    u = plan.usual(c, today=date(2026, 7, 9))
    assert (u["loans"], u["once"], u["business"]) == (40000_00 + 22500_00, round(200000_00 / 3), 7500_00) and u["income"] == 300000_00
    assert u["left"] == u["income"] - u["business"] - u["loans"] - u["spent"] - u["once"] and "Loans and EMIs" in family.get("/overview").text
    # Sorting one payment by hand stays, and removing the loan undoes the rest
    one = c.execute("SELECT id FROM v WHERE descr LIKE '%7788-06'").fetchone()[0]
    ledger.edit(c, one, "expense", "Shopping", 0)
    ledger.refresh(c)
    assert c.execute("SELECT category FROM v WHERE id=?", (one,)).fetchone()[0] == "Shopping"
    family.post("/loans/2/delete")
    assert s()["business"] == 0 and not c.execute("SELECT 1 FROM loan_years").fetchone()


def test_bad_loans(family):
    post = lambda **d: family.post("/loans", data={"name": "A", "words": "HOMEFIRST", "use": "home", **d})
    for bad in ({"use": "x"}, {"words": "HOM"}, {"words": "NOT THERE"}, {"name": " "}):
        assert post(**bad).status_code == 400
    assert "no business income" in post(use="business").text  # she only earns a salary
    assert post().status_code == 200 and post(words="homefirst").status_code == 400
    for y in ({"fy": "2026", "interest": "0", "principal": "0"}, {"fy": "x", "interest": "1", "principal": "1"}, {"fy": "2026", "interest": "-1", "principal": "5"}):
        assert family.post("/loans/1/year", data=y).status_code == 400
    assert family.post("/loans/9/year", data={"fy": "2026", "interest": "1", "principal": "1"}).status_code == 400


def test_an_update_sorts_what_is_already_here(family):
    s = family.app_store
    s.c.execute("UPDATE tx SET kind='income', category='Business income' WHERE descr LIKE 'LOAN DISB%'")
    s.c.executescript("DROP TABLE loan_years; DROP TABLE loans; PRAGMA user_version=14;")
    s.c.commit()
    p = s.passphrase
    s.close()
    s.open(p)
    assert s.c.execute("SELECT kind FROM v WHERE descr LIKE 'LOAN DISB%'").fetchone()[0] == "transfer"
