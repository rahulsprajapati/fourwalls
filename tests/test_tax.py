from datetime import date

import pytest

from conftest import put
from fourwalls import ledger, remind, reports, tax

L = 100_000_00
DAY = date(2026, 12, 10)


# Every expected amount (in rupees) was worked out by hand from the sections named in tax.py
@pytest.mark.parametrize("who, income, expected", [
    ({}, dict(normal=4 * L), 0),
    ({}, dict(normal=12 * L), 0),                                    # the rebate removes all 60,000
    ({}, dict(normal=12 * L + 10_000_00), 10_400),                   # 61,500 is cut to the 10,000 above 12 lakh, then 4% cess
    ({}, dict(normal=13 * L), 78_000),
    ({}, dict(normal=24 * L), 312_000),
    ({}, dict(normal=30 * L), 499_200),
    ({"person": False}, dict(normal=12 * L), 62_400),                # no rebate for an HUF
    ({}, dict(st=5 * L), 20_800),                                    # 4 lakh is free, 20% on the rest, and the rebate cannot touch it
    ({}, dict(normal=11 * L, st=2 * L), 93_600),                     # gains push the total over 12 lakh, so no rebate
    ({}, dict(normal=11.5 * L, st=1 * L), 52_000),                   # 75,000 is cut to the 50,000 above 12 lakh
    ({}, dict(normal=10 * L, lt=3 * L), 64_350),                     # 40,000 + 12.5% of 1.75 lakh
    ({}, dict(lt=6 * L), 9_750),                                     # 4 lakh and then 1.25 lakh are free
    ({}, dict(lt_other=6 * L), 26_000),                              # gold has no 1.25 lakh
    ({"regime": "old"}, dict(normal=5 * L), 0),
    ({"regime": "old"}, dict(normal=10 * L), 117_000),
    ({"regime": "old", "age": "60"}, dict(normal=10 * L), 114_400),
    ({"regime": "old", "age": "80"}, dict(normal=10 * L), 104_000),
    ({"regime": "old", "person": False}, dict(normal=5 * L), 13_000),
    ({}, dict(normal=60 * L), 1_578_720),                            # 13.8 lakh + 10% surcharge
    ({}, dict(normal=51 * L), 1_227_200),                            # surcharge cut so that tax rises by at most 1 lakh
    ({}, dict(normal=250 * L, lt_other=100 * L), 10_699_000),        # 25% on the slab tax, only 15% on the gains
])
def test_liability(who, income, expected):
    assert tax.liability("2026", **who, **{k: int(v) for k, v in income.items()})["payable"] == expected * 100


@pytest.mark.parametrize("limit", [12, 50, 100, 200])
def test_crossing_a_limit_never_costs_more_than_the_extra_income(limit):
    at, above = (tax.liability("2026", normal=limit * L + n) for n in (0, 1000_00))
    assert above["tax"] + above["surcharge"] - at["tax"] - at["surcharge"] <= 1000_00


def test_losses():
    g = dict(st=-50, st_other=0, lt=100, lt_other=30)
    assert tax.set_off(g) == (dict(st=0, st_other=0, lt=80, lt_other=0), 0, 0)
    assert tax.set_off(dict(st=40, st_other=0, lt=-100, lt_other=30)) == (dict(st=40, st_other=0, lt=0, lt_other=0), 0, 70)


def test_buckets():
    s = dict(asset="mf", name="Example Liquid Fund", term="long", bought="2023-05-01", date="2026-05-01")
    assert tax._bucket(s) == "st_other" and tax._bucket({**s, "bought": "2022-05-01"}) == "lt_other"
    assert tax._bucket({**s, "name": "Example Flexi Cap Fund"}) == "lt" and tax._bucket({**s, "asset": "gold"}) == "lt_other"
    assert tax._bucket({**s, "asset": "stock", "term": "day"}) == "day"


@pytest.fixture
def books(family):
    c, w = family.c, family.ids
    c.execute("UPDATE tx SET biz_ok=1 WHERE biz_pct>0")
    c.commit()
    return c, w


def test_business(books):
    c, w = books
    f = tax.facts(c, w["rohan"], "2026", DAY)
    fee = sum(round((r["gross"] - r["fx_amt"]) * r["rate"]) for r in reports.remittances(c))
    assert fee > 0
    month = 432_029_50 + 18_000_00 + fee
    assert f["receipts"] == (month, 4 * month)  # November is the only full month, and four are left
    # Four salaries, the TDS that completes them, hosting, office, CA, bank charges and Deel's fee. GST is not a cost.
    costs = 4 * 25_000_00 + 4_000_00 + 6_490_00 + 12_000_00 + 8_850_00 + 590_00 + 295_00 + fee
    assert f["costs"][0] == costs
    assert f["pay"] == (0, 0) and [g["amount"] for g in f["gifts"]] == [25_000_00]
    a, p = (tax.result(f, m, "new") for m in ("actual", "presumptive"))
    assert f["presumptive"] and p["profit"] == round(5 * month / 2) and a["profit"] == 5 * (month - costs)
    assert a["dividend"] == 1_240_00 and any("start of the year" in t for t, _ in f["warn"])


def test_unconfirmed_costs_do_not_count(family):
    f = tax.facts(family.c, family.ids["rohan"], "2026", DAY)
    assert f["costs"][0] < 10_000_00 and any("waiting for you to confirm" in t for t, _ in f["warn"])


def test_instalments(books):
    c, w = books
    who = w["rohan"]
    due = tax.instalments(tax.facts(c, who, "2026", DAY))
    year = tax.result(tax.facts(c, who, "2026", DAY), "actual", "new")["net"]
    assert [d["date"] for d in due] == ["2026-06-15", "2026-09-15", "2026-12-15", "2027-03-15"] and due[3]["due"] == year
    assert due[1]["interest"] == tax._part(due[1]["due"], 30) and due[2]["interest"] == 0  # December has not passed
    # 36% by 15 September is enough to avoid interest on that instalment
    c.execute("INSERT INTO tax_items(entity_id,fy,kind,name,date,amount) VALUES(?,'2026','advance','Paid','2026-09-10',?)", (who, year * 37 // 100))
    due = tax.instalments(tax.facts(c, who, "2026", DAY))
    assert due[0]["interest"] > 0 and due[1]["interest"] == 0 and due[1]["short"] > 0
    # A gain in December is not due in June
    c.execute("INSERT INTO tax_items(entity_id,fy,kind,name,date,amount) VALUES(?,'2026','st','Shares','2026-12-01',?)", (who, 5 * L))
    later = tax.instalments(tax.facts(c, who, "2026", DAY))
    assert later[1]["due"] == due[1]["due"] and later[2]["due"] > due[2]["due"]
    tax.save_profile(c, who, "2026", {"method": "presumptive"})
    assert len(tax.instalments(tax.facts(c, who, "2026", DAY))) == 4  # not until the profession is confirmed
    tax.save_profile(c, who, "2026", {"profession": True})
    assert [d["date"] for d in tax.instalments(tax.facts(c, who, "2026", DAY))] == ["2027-03-15"]
    c.execute("INSERT INTO tax_items(entity_id,fy,kind,name,date,amount) VALUES(?,'2026','receipts','Older','2026-05-01',?)", (who, 60 * L))
    assert not tax.facts(c, who, "2026", DAY)["presumptive"]  # over 75 lakh


def test_salary_needs_the_gross(books):
    c, w = books
    f = tax.view(c, w["kavya"], "2026", DAY)
    assert "yearly salary before tax" in f["stop"][0][0]
    tax.save_profile(c, w["kavya"], "2026", {"gross": 15 * L, "tds": 97_500_00})
    f = tax.view(c, w["kavya"], "2026", DAY)
    assert not f["stop"] and f["now"]["payable"] == 97_500_00 and f["now"]["net"] == 0 and f["dates"] == []  # 14.25 lakh: 93,750 + cess


def test_huf_salary_can_belong_to_the_member(books):
    c, w = books
    huf = tax.facts(c, w["huf"], "2026", DAY)
    assert huf["pay"][0] == 25_000_00 and any("Pay for a member" in t for t, _ in huf["warn"])
    before = tax.facts(c, w["rohan"], "2026", DAY)["pay"]
    tax.save_profile(c, w["huf"], "2026", {"pay_to": str(w["rohan"])})
    assert tax.facts(c, w["huf"], "2026", DAY)["pay"] == (0, 0)
    assert before == (0, 0) and tax.facts(c, w["rohan"], "2026", DAY)["pay"] == huf["pay"]


def test_tax_payments_wait_for_an_answer(books):
    c, w = books
    acc = c.execute("SELECT id FROM accounts WHERE last4='1234'").fetchone()[0]
    tid = c.execute("INSERT INTO tx(account_id,date,amount,descr,kind,category) VALUES(?,'2026-11-20',-5000000,'INCOME TAX','tax','Income tax')", (acc,)).lastrowid
    f = tax.facts(c, w["rohan"], "2026", DAY)
    assert f["paid"] == [] and any("advance tax for this year" in t for t, _ in f["stop"])
    c.execute("UPDATE tx SET include_tax=1 WHERE id=?", (tid,))
    f = tax.facts(c, w["rohan"], "2026", DAY)
    assert f["paid"] == [("2026-11-20", 50_000_00)] and not f["stop"]


def test_reminders_name_who_and_how_much(books):
    c, w = books
    m = [x for x in remind.messages(c, DAY) if x[0].startswith("tax-")]
    want = sum(a for _, a in tax.due_on(c, date(2026, 12, 15), DAY))
    assert len(m) == 1 and "Rohan Mehta" in m[0][1] and m[0][2] == want > 0
    assert "₹" not in m[0][1]  # amounts are added only where the user allowed them
    tds = [x for x in remind.messages(c, date(2026, 12, 5)) if x[0].startswith("tds-")]
    assert len(tds) == 1 and "7 Dec 2026" in tds[0][1]
