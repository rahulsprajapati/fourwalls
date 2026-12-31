from datetime import date

from fourwalls import ledger, plan, reports
from fourwalls.parse import Row, Statement
from test_web import ready, web  # noqa: F401

DAY = date(2026, 9, 10)


def put(c, who, last4, first, last, rows):
    rows = [Row(date(2026, m, d), t, "", a * 100, None) for m, d, t, a in rows]
    ledger.save(c, Statement(file="x", bank="HDFC", kind="savings", last4=last4, rows=rows, start=first, end=last, status="unchecked"), who, last4)


def test_usual_month(ready):  # noqa: F811
    c = ready.app_store.c
    assert plan.usual(c, today=DAY) is None and "A usual month" not in ready.get("/overview").text
    me, wife = ledger.add_entity(c, "Asha Example", "person"), ledger.add_entity(c, "Ravi Sample", "person")
    mine = [(m, 5, "SALARY ACME", 90000 + (m == 7) * 3000) for m in (5, 6, 7, 8, 9)] + [(m, 7, "UPI-SWIGGY-s@ybl", -6000) for m in (5, 6, 7, 8, 9)] + [(m, 2, f"UPI-LANDLORD-{x} RENT", -30000) for m, x in ((6, "JUN"), (7, "JUL"), (8, "AUG"))]
    put(c, me, "1", date(2026, 5, 1), date(2026, 9, 9), mine + [(7, 20, "CROMA ELECTRONICS TV", -60000), (8, 9, "ZERODHA BROKING", -10000)])
    put(c, wife, "2", date(2026, 6, 1), date(2026, 8, 31), [(6, 5, "SALARY BETA", 30000)])
    u = plan.usual(c, today=DAY)
    assert u["months"] == ["2026-06", "2026-07", "2026-08"] and u["complete"]  # not May, without her statement, nor unfinished September
    assert (u["income"], u["low"], u["high"]) == (101000_00, 90000_00, 120000_00)
    assert u["spent"] == 36000_00 and dict(u["cats"]) == {"Rent": 30000_00, "Food": 6000_00}  # rent stays usual though its text changes each month
    assert u["once"] == 20000_00 and [t["descr"] for t in u["payments"]] == ["CROMA ELECTRONICS TV"]
    flow = reports.cashflow(c, u["months"])
    assert abs(u["left"] * 3 - sum(f["left"] for f in flow)) <= 6
    # One person, and business costs kept out of spending
    assert len(plan.usual(c, me, DAY)["months"]) == 4 and plan.usual(c, wife, DAY)["income"] == 10000_00
    c.execute("UPDATE tx SET biz_pct=50, biz_ok=1 WHERE descr LIKE '%SWIGGY%'")
    v = plan.usual(c, today=DAY)
    assert (v["business"], v["spent"], v["left"]) == (3000_00, 33000_00, u["left"])
    t = ready.get("/overview").text
    assert "A usual month" in t and "Large one-off payments (1)" in t and "Too few months" not in t


def test_usual_month_with_little_to_go_on(ready):  # noqa: F811
    c = ready.app_store.c
    me = ledger.add_entity(c, "Asha Example", "person")
    put(c, me, "1", date(2026, 7, 1), date(2026, 8, 31), [(7, 5, "SALARY", 50000), (7, 9, "CROMA TV", -40000), (8, 5, "SALARY", 50000)])
    put(c, me, "2", date(2026, 1, 1), date(2026, 1, 31), [(1, 5, "UPI-SWIGGY", -100)])
    u = plan.usual(c, today=DAY)
    assert not u["complete"] and u["months"] == ["2026-01", "2026-07", "2026-08"]
    assert "Too few months" in ready.get("/overview").text
    c.execute("DELETE FROM tx WHERE date<'2026-07-01'")
    c.execute("DELETE FROM statements WHERE start<'2026-07-01'")
    assert plan.usual(c, today=DAY)["payments"] == []  # two months cannot show what is unusual
