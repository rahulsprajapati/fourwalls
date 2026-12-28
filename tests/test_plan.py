import io
from datetime import date

import pytest
from openpyxl import load_workbook

from fourwalls import export, invest, ledger, plan, reports, tax

DAY = date(2026, 12, 28)


@pytest.fixture
def pay(store):
    """Adds invented payments: pay("NETFLIX", ("2026-10-05", 649), ...)"""
    c = store.c
    who = ledger.add_entity(c, "ASHA RAO", "person")
    acc = c.execute("INSERT INTO accounts(entity_id,bank,type,last4) VALUES(?,'HDFC','savings','1111')", (who,)).lastrowid
    def add(descr, *when, category="Other", kind="expense", **more):
        ids = []
        for on, rupees in when:
            t = {"account_id": acc, "date": on, "amount": round(-rupees * 100), "descr": descr, "kind": kind, "category": category, **more}
            ids.append(c.execute(f"INSERT INTO tx({','.join(t)}) VALUES({','.join('?' * len(t))})", tuple(t.values())).lastrowid)
        return ids
    add.who, add.acc = who, acc
    return add


def covered(c, acc, start, end):
    c.execute("INSERT INTO statements(account_id,file,hash,start,end,status,imported_at) VALUES(?,?,?,?,?,'ok','x')", (acc, "x", start + end, start, end))


def test_recurring_monthly_with_price_rise(c, pay):
    ids = pay("UPI-NETFLIX-998877-OCT", ("2026-09-05", 499), ("2026-10-05", 499), ("2026-11-05", 649), ("2026-12-05", 649), category="Subscriptions")
    [r] = plan.recurring(c, DAY)
    assert (r["every"], r["amount"], r["monthly"], r["next"], r["count"], r["stopped"], r["late"]) == ("Monthly", 649_00, 649_00, "2027-01-05", 4, False, False)
    assert r["rise"] == {"from": ("", 499_00), "to": ("", 649_00), "date": "2026-11-05", "tx": ids[2]}
    assert [s[0] for s in plan.surprises(c, DAY)] == [f"rise-{ids[2]}"]
    assert plan.surprises(c, date(2027, 6, 1)) == []  # old news


def test_recurring_ignores_changing_bills_and_foreign_rates(c, pay):
    pay("BESCOM", ("2026-09-07", 1800), ("2026-10-07", 2100), ("2026-11-07", 1700), ("2026-12-07", 2500), category="Utilities")
    for on, rs in (("2026-10-09", 850), ("2026-11-09", 861), ("2026-12-09", 874)):
        pay("GITHUB", (on, rs), category="Software", fx_cur="USD", fx_amt=1000)
    got = plan.recurring(c, DAY)
    assert [(r["name"], r["rise"]) for r in got] == [("BESCOM", None), ("GITHUB", None)] and got[0]["monthly"] == 2100_00 and plan.surprises(c, DAY) == []


def test_recurring_periods_gaps_and_two_plans(c, pay):
    pay("LIC PREMIUM", ("2025-07-10", 24000), ("2026-07-10", 24000), category="Insurance")
    pay("RENT TO OWNER", ("2026-08-01", 30000), ("2026-10-01", 30000), ("2026-11-01", 30000), category="Rent")  # September is missing
    pay("GOOGLE", ("2026-10-03", 130), ("2026-10-20", 149), ("2026-11-03", 130), ("2026-11-20", 149), ("2026-12-03", 130), ("2026-12-20", 149))
    pay("BIG BAZAAR", ("2026-10-02", 900), ("2026-10-11", 1400), ("2026-11-20", 700))
    pay("ONE TIME SHOP", ("2026-10-02", 900), ("2026-11-02", 1400))  # two different amounts prove nothing
    got = {(r["name"], r["amount"]): r for r in plan.recurring(c, DAY)}
    assert set(got) == {("LIC PREMIUM", 24000_00), ("RENT TO OWNER", 30000_00), ("GOOGLE", 130_00), ("GOOGLE", 149_00)}
    assert got["LIC PREMIUM", 24000_00]["monthly"] == 2000_00 and got["LIC PREMIUM", 24000_00]["next"] == "2027-07-10"
    assert got["RENT TO OWNER", 30000_00]["late"] and not got["RENT TO OWNER", 30000_00]["stopped"]
    covered(c, pay.acc, "2026-12-01", "2026-12-31")
    assert next(r for r in plan.recurring(c, DAY) if r["name"].startswith("RENT"))["stopped"]


def test_double_charge(c, pay):
    a = pay("AMAZON", ("2026-12-10", 2499), ("2026-12-11", 2499))
    pay("METRO", ("2026-12-10", 60), ("2026-12-10", 60))  # too small to matter
    pay("FLIPKART", ("2026-12-10", 3000), ("2026-12-10", 3000))
    pay("FLIPKART REFUND", ("2026-12-15", -3000), kind="refund")
    assert [s[0] for s in plan.surprises(c, DAY)] == [f"twice-{a[1]}"]


def test_unusually_large(c, pay):
    a = pay("SWIGGY", ("2026-09-02", 400), ("2026-10-13", 500), ("2026-10-15", 450), ("2026-12-02", 4800), category="Food")
    pay("ZOMATO", ("2026-11-02", 400), ("2026-11-13", 500), ("2026-11-15", 450), ("2026-12-03", 1600), category="Food")  # 3 times, but small
    for n in range(8):
        pay("SHOP " + "ABCDEFGH"[n] * 3, (f"2026-11-{n + 1:02}", 1000 + n), category="Shopping")
    b = pay("LAPTOP WORLD", ("2026-12-04", 90000), category="Shopping")
    assert {s[0] for s in plan.surprises(c, DAY)} == {f"large-{a[3]}", f"large-{b[0]}"}


def test_budgets(c, pay):
    pay("SWIGGY", ("2026-10-02", 4000), ("2026-11-02", 6000), ("2026-12-02", 9000), category="Food")
    pay("CLIENT LUNCH", ("2026-12-03", 2000), category="Food", biz_pct=100, biz_ok=1)
    pay("REFUND", ("2026-12-04", -500), category="Food", kind="refund")
    pay("CAB", ("2026-12-05", 700), category="Travel")
    c.execute("INSERT INTO budgets(entity_id,category,amount) VALUES(0,'Food',800000),(?,?,1000000)", (pay.who, plan.ALL))
    food, all_ = plan.budgets(c, "2026-12")
    assert (food["spent"], food["left"], food["usual"], food["pct"]) == (8500_00, -500_00, 5000_00, 106)  # two earlier months, not three
    assert (all_["owner_name"], all_["spent"], all_["left"]) == ("Asha Rao", 9200_00, 800_00)
    [(key, title, detail)] = plan.over_budget(c, DAY)
    assert "Food is over budget by ₹500" in title and "December 2026" in detail
    assert plan.over_budget(c, date(2027, 1, 3)) and not plan.over_budget(c, date(2027, 2, 3))
    assert plan._before("2027-01", 1) == "2026-12" and plan._before("2027-12", 12) == "2026-12"


def test_goals(c):
    c.execute("INSERT INTO goals(name,target,saved,by_date) VALUES('Trip',10000000,1000000,'2027-03-31'),('Done',100,200,'2027-05-01'),('Old',100,0,'2026-01-01')")
    old, trip, done = plan.goals(c, DAY)
    assert (trip["months"], trip["monthly"], trip["pct"]) == (3, 30000_00, 10)
    assert old["late"] and done["monthly"] == 0 and done["pct"] == 100 and not done["late"]
    assert plan.usual_left(c, DAY) is None


def sheets(raw):
    return {ws.title: [[x.value for x in r] for r in ws.iter_rows()] for ws in load_workbook(io.BytesIO(raw))}


def test_export_agrees_with_the_tax_page(family):
    c, who = family.c, family.ids["rohan"]
    c.execute("UPDATE tx SET biz_ok=1 WHERE biz_pct>0")
    c.execute("INSERT INTO tax_items(entity_id,fy,kind,name,date,amount) VALUES(?,'2026','costs','=HYPERLINK(\"http://x\")','2026-10-01',500000)", (who,))
    ledger.add_cash(c, who, "2026-11-10", 1200_00, "Courier", "out", "Office", payee="Ravi", biz_pct=50, include_tax=True)
    ledger.add_cash(c, who, "2026-11-11", 20000_00, "Repairs", "out", "Office", payee="Anil", biz_pct=100, include_tax=True)  # over the cash limit
    f, raw = tax.view(c, who, "2026", DAY), export.workbook(c, who, "2026", DAY)
    s = sheets(raw)
    assert s["Business costs"][-1][0] == "Total" and round(s["Business costs"][-1][7] * 100) == f["costs"][0]
    assert f["costs"][0] > 0 and not any("Repairs" in str(r[3]) for r in s["Business costs"])
    income = [r for r in s["Income"][1:-1] if r[4] == "Business income"]
    assert round(sum(r[5] for r in income) * 100) == f["receipts"][0] > 0
    assert next(r for r in s["Summary"] if r[0] == "Estimated tax")[3] * 100 == f["now"]["payable"]
    assert not any(r[4] == "Gift" for r in s["Income"]) and len(s["Gifts"]) > 1  # listed apart, because they are not taxed here
    ws = load_workbook(io.BytesIO(raw))["Business costs"]
    assert not any(cell.data_type == "f" for row in ws for cell in row) and any(cell.value and str(cell.value).startswith("=HYPER") for row in ws for cell in row)
    for other in (family.ids["kavya"], family.ids["huf"]):
        assert "Summary" in sheets(export.workbook(c, other, "2026", DAY))


def test_tax_free_gains_left(store):
    c = store.c
    who = ledger.add_entity(c, "ASHA RAO", "person")
    def file(kind, as_of):
        return c.execute("INSERT INTO invest_files(entity_id,kind,source,file,hash,as_of,imported_at) VALUES(?,?,?,?,?,?,'x')", (who, kind, "Zerodha", "x", kind, as_of)).lastrowid
    U, t = invest.UNIT, file("trades", "2026-12-01")
    for name, isin, on, qty, amount in [("INFY", "INE1", "2024-01-10", 10, 1000_00), ("INFY", "INE1", "2026-11-10", 10, 1500_00), ("TCS", "INE2", "2024-01-10", 5, 500_00), ("ITC", "INE3", "2024-01-10", 9, 900_00),
                                        ("SOLD", "INE4", "2024-01-10", 5, 1000_00), ("SOLD", "INE4", "2026-08-10", -5, 51000_00)]:
        c.execute("INSERT INTO trades(file_id,asset,folio,ref,descr,name,isin,date,qty,amount) VALUES(?,'stock','','','',?,?,?,?,?)", (t, name, isin, on, qty * U, amount))
    h = file("holdings", "2026-12-20")
    for name, isin, qty, cost, value in [("INFY", "INE1", 20, 2500_00, 4000_00), ("TCS", "INE2", 5, 500_00, 400_00), ("ITC", "INE3", 10, 900_00, 5000_00)]:
        c.execute("INSERT INTO positions(file_id,asset,folio,name,isin,qty,cost,value,as_of) VALUES(?,'stock','',?,?,?,?,?,'2026-12-20')", (h, name, isin, qty * U, cost, value))
    got = tax.tax_free_left(c, tax.view(c, who, "2026", DAY))
    assert got["left"] == 75_000_00  # 50,000 of the 1,25,000 is used
    assert [(x["name"], x["gain"]) for x in got["holdings"]] == [("INFY", 1000_00)]  # only the ten older shares; TCS is at a loss
    assert got["skipped"] == ["ITC"]  # the tradebook does not add up to what is held
