"""Balances worked out from transactions, for banks whose statements show none."""
from datetime import date

import pytest

from fourwalls import ledger, reports
from fourwalls.parse import Row, Statement
from test_web import ready, web  # noqa: F401  (fixtures)


def month(m, *amounts, closing=None, balances=False):
    bal, rows = 0, []
    for i, a in enumerate(amounts):
        bal += a
        rows.append(Row(date(2026, m, 5 + i), f"ROW {m} {i}", "", a, bal if balances else None))
    return Statement("x", rows=rows, bank="ICICI", kind="savings", last4="4444", start=date(2026, m, 1), end=date(2026, m, 28), closing=closing, status="ok" if balances else "unchecked")


@pytest.fixture
def huf(c):
    who = ledger.add_entity(c, "Example HUF", "huf")
    return c, who, lambda st, h: ledger.save(c, st, who, h)


def now(c, end="9999-12-31"):
    return reports.bank_balance(c, reports.accounts(c)[0]["id"], end)


def test_calculated_from_the_last_known_balance(huf):
    c, _, add = huf
    add(month(4, 500, -100), "a")
    assert now(c) == (None, None, False)
    ledger.set_balance(c, 1, 1400, "end")
    assert now(c) == (1400, "2026-04-28", False)
    ledger.set_balance(c, 1, 1000, "start")  # the same thing, said the other way
    assert now(c) == (1400, "2026-04-28", False)
    add(month(5, 50, -20), "b")
    assert now(c) == (1430, "2026-05-28", True) and now(c, "2026-05-05")[0] == 1450 and now(c, "2026-04-30")[0] == 1400
    add(month(7, 9), "c")  # June is missing, so July cannot be added
    assert now(c) == (1430, "2026-05-28", True)
    add(month(6, 1), "d")
    assert now(c)[0] == 1440


def test_a_real_balance_wins(huf):
    c, _, add = huf
    add(month(4, 500, balances=True), "a")
    add(month(5, 70), "b")
    assert now(c) == (570, "2026-05-28", True)
    add(month(6, 900, balances=True), "c")
    assert now(c) == (900, "2026-06-28", True)
    with pytest.raises(ValueError):
        ledger.set_balance(c, 1, 5, "end")  # this statement has its own


def test_import_flags_it_and_net_worth_takes_it(ready):  # noqa: F811
    c = ready.app_store.c
    head = "Date,Description,Debit,Credit\n"

    def upload(m, rows):
        r = ready.post("/import", files={"files": (f"{m}.csv", (head + rows).encode())})
        return r, dict(bank="ICICI", kind="savings", last4="4444", owner="new", new_name="Example HUF", new_kind="huf", accept="on")
    r, form = upload(4, "05/04/2026,SHOP A,100.00,\n06/04/2026,REFUND B,,40.00\n")
    assert "This statement shows no balance" in r.text and "does not know what it started from" in r.text
    ready.post(r.url.path + "/save", data=form)
    assert "Not known" in ready.get("/net-worth").text
    aid = c.execute("SELECT id FROM accounts WHERE last4='4444'").fetchone()[0]
    page = ready.post(f"/accounts/{aid}/balance", data={"balance": "1,000", "balance_at": "end"}).text
    assert "₹1,000" in page and "has no amount for them" not in page
    c.execute("UPDATE accounts SET bank='Bank', last4='' WHERE id=?", (aid,))  # what this plain file is recognised as
    r, form = upload(5, "05/05/2026,SHOP C,200.00,\n")
    typed = {**form, "owner": c.execute("SELECT entity_id FROM accounts WHERE id=?", (aid,)).fetchone()[0], "bank": "Bank", "last4": ""}
    ready.post(r.url.path + "/save", data=typed)
    assert reports.bank_balance(c, aid, "9999-12-31")[0] == 80000
    r, _ = upload(6, "05/06/2026,SHOP D,50.00,\n")
    ready.post(r.url.path + "/save", data={**typed, "balance": "900", "balance_at": "start"})
    assert reports.bank_balance(c, aid, "9999-12-31") == (85000, "2026-06-05", False)


def test_import_shows_the_calculated_balance(ready):  # noqa: F811
    c = ready.app_store.c
    ledger.save(c, month(4, 500000, -120000, closing=1000000), ledger.add_entity(c, "Example HUF", "huf"), "a")
    raw = "ICICI Bank\nAccount Number: 000000004444\nDate,Description,Debit,Credit\n05/05/2026,SHOP C,2000.00,\n09/05/2026,RENT IN,,15000.00\n"
    text = ready.post("/import", files={"files": ("may.csv", raw.encode())}).text
    assert "Fourwalls can calculate it: ₹23,000 at the end of 9 May 2026" in text and "does not know what it started from" not in text
