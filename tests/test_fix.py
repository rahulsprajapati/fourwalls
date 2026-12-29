"""Correcting a saved import in place."""
from datetime import date

import pytest

from fourwalls import ledger, reports
from fourwalls.parse import Row, Statement, check
from test_web import ready, upload, web  # noqa: F401  (fixtures)


def bank(*rows, **k):
    st = check(Statement("x.pdf", bank="SBI", kind="savings", last4="1", rows=[Row(date(2026, 4, d), n, "", a, b) for d, n, a, b in rows], start=date(2026, 4, 1), end=date(2026, 4, 30), **k))
    return st


@pytest.fixture
def add(c):
    who = ledger.add_entity(c, "Rohan", "person")
    ledger.add_entity(c, "Asha", "person", staff=True)

    def go(st):
        ledger.save(c, st, who, str(c.execute("SELECT count(*) FROM statements").fetchone()[0]))
        return c.execute("SELECT max(id) FROM statements").fetchone()[0]
    return go


def fix(c, sid, change=None, drop=(), new=(), **bal):
    s = c.execute("SELECT * FROM statements WHERE id=?", (sid,)).fetchone()
    keep = s["status"] != "unchecked"
    every = {r["id"]: {k: r[k] for k in ("date", "descr", "amount", "balance")} for r in ledger.statement_rows(c, sid)}
    for i, x in (change or {}).items():
        every[i].update(x)
    ledger.fix(c, sid, every, set(drop), [dict(zip(("date", "descr", "amount", "balance"), n)) for n in new], bal.get("opening", s["opening"] if keep else None), bal.get("closing", s["closing"] if keep else None))
    return c.execute("SELECT * FROM statements WHERE id=?", (sid,)).fetchone()


def test_wrong_amount_keeps_the_marks(c, add):
    sid = add(bank((2, "NEFT ASHA", -500, 500), (3, "TEA", -100, 390), opening=1000, closing=390))
    assert c.execute("SELECT status FROM statements").fetchone()[0] == "mismatch"
    ledger.mark(c, 1, "salary", {2: 500})
    ledger.edit(c, 2, "expense", "Food", 0, "with Asha")
    s = fix(c, sid, {2: {"amount": -110}})
    assert (s["status"], s["problem"]) == ("ok", "")
    t = c.execute("SELECT * FROM tx WHERE id=2").fetchone()
    assert (t["amount"], t["category"], t["note"]) == (-110, "Food", "with Asha")
    # The whole payment was one person's, so their part follows the amount
    fix(c, sid, {1: {"amount": -510}})
    assert c.execute("SELECT amount FROM shares").fetchone()[0] == 510
    with pytest.raises(ValueError, match="Remove that mark"):
        fix(c, sid, {1: {"amount": 510}})


def test_missing_row_goes_where_its_balance_fits(c, add):
    sid = add(bank((2, "A", -100, 900), (2, "C", -50, 800), opening=1000, closing=800))
    s = fix(c, sid, new=[("2026-04-02", "B", -50, 850)])
    assert s["status"] == "ok" and [r["descr"] for r in ledger.statement_rows(c, sid)] == ["A", "B", "C"]
    assert reports.bank_balance(c, 1, "2026-04-02")[0] == 800  # the last row of the day, not the last one added
    s = fix(c, sid, drop=[2])
    assert s["status"] == "mismatch" and len(ledger.statement_rows(c, sid)) == 2


def test_a_calculated_balance_never_proves_anything(c, add):
    sid = add(bank((2, "A", -100, None)))
    ledger.set_balance(c, 1, 1000, "start")
    s = fix(c, sid, new=[("2026-04-03", "B", -50, None)])
    assert (s["status"], s["opening"], s["closing"]) == ("unchecked", 1000, 850)
    assert fix(c, sid, opening=1000, closing=800)["status"] == "mismatch"
    assert fix(c, sid, opening=1000, closing=850)["status"] == "ok"


def test_overlapping_statements_stay_one_transaction(c, add):
    count = lambda: c.execute("SELECT count(*), sum(amount) FROM v").fetchone()[:]
    a = add(bank((2, "A", -100, 900), (3, "B", -90, 800), opening=1000, closing=800))
    b = add(bank((3, "B", -90, 800), (4, "D", -10, 790), opening=900, closing=790))
    assert count() == (3, -200)
    fix(c, a, {2: {"amount": -100}})  # read wrongly in both, corrected in both
    assert count() == (3, -210) and {r[0] for r in c.execute("SELECT status FROM statements")} == {"ok"}
    fix(c, b, drop=[3])
    assert count() == (3, -210)  # the other statement still has it
    fix(c, b, new=[("2026-04-03", "B", -100, 800)])
    assert count() == (3, -210)
    fix(c, a, drop=[2])
    assert count() == (3, -210)


def test_misread_row_joins_its_copy(c, add):
    a = add(bank((2, "A", -100, 900), (3, "B", -90, 800), opening=1000, closing=800))
    add(bank((3, "B", -100, 800), opening=900, closing=800))
    assert c.execute("SELECT count(*) FROM v").fetchone()[0] == 3
    fix(c, a, {2: {"amount": -100}})
    assert c.execute("SELECT count(*), sum(amount) FROM v").fetchone()[:] == (2, -200)


def test_cash_from_an_atm_follows(c, add):
    sid = add(bank((2, "ATM WDL", -100, 800), opening=1000, closing=800))
    fix(c, sid, {1: {"amount": -200, "date": "2026-04-03"}})
    assert [r[:] for r in c.execute("SELECT date, amount FROM tx WHERE src='mirror'")] == [("2026-04-03", 200)]


def test_on_the_page(ready):  # noqa: F811
    rows = "".join(f"{i % 28 + 1:02}/11/2026,SHOP {i},1.00,\n" for i in range(1200))  # more fields than a form normally may have
    path = upload(ready, "big.csv", ("Date,Narration,Debit,Credit\n" + rows).encode())
    ready.post(path + "/save", data={"bank": "SBI", "kind": "savings", "last4": "1", "owner": "new", "new_name": "Rohan", "new_kind": "person", "accept": "on"})
    c = ready.app_store.c
    assert 'href="/statements/1">Fix' in ready.get("/import").text and 'href="/statements/1"' in ready.get("/attention").text
    assert ready.get("/statements/1").status_code == 200 and ready.get("/statements/9").status_code == 400
    form = {"opening": "5,000", "closing": "3799.50"}
    for r in ledger.statement_rows(c, 1):
        form |= {f"date_{r['id']}": r["date"], f"descr_{r['id']}": r["descr"], f"out_{r['id']}": "1.00", f"in_{r['id']}": "", f"balance_{r['id']}": ""}
    r = ready.post("/statements/1", data={**form, "date_a": "2026-11-05", "descr_a": "KEPT WORDS"})
    assert r.status_code == 400 and "either money out or money in" in r.text and 'value="KEPT WORDS"' in r.text
    assert "It does not add up" in ready.post("/statements/1", data=form).text
    r = ready.post("/statements/1", data={**form, "date_a": "2026-11-05", "descr_a": "TEA", "out_a": "0.50"})
    assert "Saved and checked again. The transactions add up" in r.text and "TEA" in r.text
    assert "Recheck" in ready.get("/import").text and "not fully checked" not in ready.get("/attention").text


def test_card(c, add):
    sid = add(check(Statement("c", bank="SBI", kind="card", last4="1", rows=[Row(date(2026, 4, 2), "TEA", "", -10000)], opening=0, total_due=20000)))
    assert fix(c, sid, new=[("2026-04-03", "BUS", -10000, None)], opening=0, closing=20000)["status"] == "ok"
