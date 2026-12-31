from datetime import date

import openpyxl
import pytest

from conftest import S, put
from fourwalls import invest, ledger, readers, tax
from fourwalls.invest import UNIT, units
from fourwalls.readers import Doc


def load(name):
    return invest.read(readers.read((S / name).read_bytes(), name))


def book(rows, head="symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id"):
    return invest.read(readers.read("\n".join([head, *rows]).encode(), "t.csv"))


@pytest.fixture
def rohan(c):
    return ledger.add_entity(c, "Rohan Mehta", "person")


def save(c, got, who, tag="x", as_of=None):
    return invest.save(c, got, tag, who, tag, as_of)


CAS = """Consolidated Account Statement
01-Apr-2026 To 30-Nov-2026
Folio No: 12345678 / 90 PAN: XXXXX0000X KYC: OK PAN: OK
ROHAN MEHTA
123G-Example Flexi Cap Fund - Direct Plan - Growth (Non-Demat) - ISIN: INF000X01010(Advisor: DIRECT) Registrar : CAMS
Opening Unit Balance: 0.000
05-Apr-2026 Purchase - Systematic (1/12) 9,999.50 100.000 99.9950 100.000
05-Apr-2026 *** Stamp Duty *** 0.50
10-Oct-2026 Redemption (3,000.00) (25.000) 120.0000 75.000
Closing Unit Balance: 75.000 NAV on 30-Nov-2026: INR 130.0000 Total Cost Value: 7,499.63 Market Value on 30-Nov-2026: INR 9,750.00
456D-Sample Index Fund - Direct Plan - Growth (Demat) - ISIN: INF000Y01019(Advisor: DIRECT) Registrar : KFINTECH
Opening Unit Balance: 10.000
Closing Unit Balance: 10.000 NAV on 30-Nov-2026: INR 50.0000 Total Cost Value: 400.00 Market Value on 30-Nov-2026: INR 500.00
"""


def test_samples():
    h, t, m = load("13_stock_holdings.csv"), load("15_zerodha_tradebook.csv"), load("12_mutual_fund_cas.pdf")
    assert [(p["name"], p["qty"], p["cost"], p["value"]) for p in h["positions"]] == [("EXAMPLEIND", 40 * UNIT, 4840000, 5380000), ("SAMPLEBANK", 100 * UNIT, 4155000, 3980000)]
    assert (h["as_of"], h["problem"]) == (None, "")
    assert [(x["name"], x["qty"] // UNIT, x["amount"]) for x in t["trades"]] == [("EXAMPLEIND", 60, 7260000), ("SAMPLEBANK", 100, 4155000), ("EXAMPLEIND", -20, 2676000)]
    assert (m["holder"], m["problem"], m["end"]) == ("ROHAN MEHTA", "", "2026-11-30")
    p = m["positions"][0]
    assert (p["name"], p["folio"], p["qty"], p["value"], p["cost"]) == ("Example Flexi Cap Fund - Direct Growth", "12345678/90", 1503 * UNIT, 12174300, None)
    assert [x["amount"] for x in m["trades"]] == [1000000, 1000000]
    assert not load("01_hdfc_savings.pdf") and not load("04_kotak_savings.csv") and not load("11_deel_transactions.csv")


def test_real_style_fund_statement():
    g = invest.read(Doc("c.pdf", CAS))
    a, b = g["positions"]
    assert g["problem"] == "" and (a["name"], a["isin"], a["folio"]) == ("Example Flexi Cap Fund - Direct Plan - Growth", "INF000X01010", "12345678/90")
    assert (a["qty"], a["cost"], a["value"], a["demat"], b["demat"], b["folio"]) == (75 * UNIT, 749963, 975000, False, True, "12345678/90")
    assert [(t["qty"] // UNIT, t["amount"]) for t in g["trades"]] == [(100, 999950), (-25, 300000)]
    assert "do not add up" in invest.read(Doc("c.pdf", CAS.replace("10-Oct-2026 Redemption (3,000.00) (25.000) 120.0000 75.000\n", "")))["problem"]


def test_console_excel_keeps_units_and_pledged_shares(tmp_path):
    wb = openpyxl.Workbook()
    head = ["", "Symbol", "ISIN", "Quantity Available", "Quantity Pledged (Margin)", "Average Price", "Previous Closing Price", "Unrealized P&L"]
    rows = [["", "EXAMPLEIND", "INE000X01010", 30, 10, 1210.0, 1345.0, 5400.0], ["", "SAMPLE FUND - DIRECT PLAN", "INF000Y01019", 12.345, 0, 81.2345, 90.1234, 109.73]]
    for i, name in enumerate(("Equity", "Combined")):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = name
        for r in [["", "Holdings Statement as on 2026-11-30"], head, *(rows[:1] if i == 0 else rows)]:
            ws.append(r)
    wb.save(tmp_path / "h.xlsx")
    g = invest.read(readers.read((tmp_path / "h.xlsx").read_bytes(), "h.xlsx"))
    assert [(p["name"], p["qty"], p["asset"]) for p in g["positions"]] == [("SAMPLE FUND - DIRECT PLAN", 12345000, "mf"), ("EXAMPLEIND", 40 * UNIT, "stock")] or \
           [(p["name"], p["qty"], p["asset"]) for p in g["positions"]] == [("EXAMPLEIND", 40 * UNIT, "stock"), ("SAMPLE FUND - DIRECT PLAN", 12345000, "mf")]
    assert g["as_of"] == "2026-11-30" and g["problem"] == ""
    assert sorted(p["value"] for p in g["positions"]) == [111257, 5380000]


def test_gains_first_in_first_out(c, rohan):
    save(c, book(["A,INE1,2025-01-10,NSE,EQ,buy,10,100,1", "A,INE1,2025-06-10,NSE,EQ,buy,10,200,2", "A,INE1,2026-01-10,NSE,EQ,sell,5,300,3",
                  "A,INE1,2026-01-11,NSE,EQ,sell,10,300,4", "OPT,,2026-01-11,NSE,FO,buy,50,10,5"]), rohan)
    got = [(s["date"], s["qty"] // UNIT, s["cost"], s["gain"], s["term"]) for s in reversed(invest.gains(c)[0])]
    # Exactly 12 months is still short term
    assert got[0] == ("2026-01-10", 5, 50000, 100000, "short")
    assert sorted(got[1:]) == [("2026-01-11", 5, 50000, 100000, "long"), ("2026-01-11", 5, 100000, 50000, "short")]
    h = invest.holdings(c)
    assert [(p["qty"] // UNIT, p["cost"], p["value"]) for p in h] == [(5, 100000, None)]


def test_same_day_trades_and_missing_buys(c, rohan):
    save(c, book(["A,INE1,2025-01-10,NSE,EQ,buy,10,100,1", "A,INE1,2026-06-10,NSE,EQ,buy,4,200,2", "A,INE1,2026-06-10,NSE,EQ,sell,6,300,3", "B,INE2,2026-06-10,NSE,EQ,sell,3,10,4"]), rohan)
    got = sorted((s["name"], s["term"], s["qty"] // UNIT, s["gain"]) for s in invest.gains(c)[0])
    assert got == [("A", "day", 4, 40000), ("A", "long", 2, 40000), ("B", "", 3, None)]
    assert "purchase of 3" in invest.problems(c)[0][1]


def test_overlapping_files_count_once_and_undo_is_safe(c, rohan):
    a = ["A,INE1,2026-04-10,NSE,EQ,buy,10,100,1", "A,INE1,2026-04-10,NSE,EQ,buy,10,100,2"]
    save(c, book(a), rohan, "one")
    save(c, book(a + ["A,INE1,2026-05-10,NSE,EQ,buy,1,100,3"]), rohan, "two")
    assert invest.holdings(c)[0]["qty"] == 21 * UNIT
    invest.drop(c, 1)
    assert invest.holdings(c)[0]["qty"] == 21 * UNIT
    with pytest.raises(ValueError):
        save(c, book(a), rohan, "two")


def test_newest_holdings_replace_older_ones(c, rohan):
    h = load("13_stock_holdings.csv")
    save(c, load("15_zerodha_tradebook.csv"), rohan, "t")
    save(c, h, rohan, "new", "2026-11-30")
    assert invest.problems(c) == []
    save(c, {**h, "positions": h["positions"][:1]}, rohan, "old", "2026-01-01")
    assert [p["name"] for p in invest.holdings(c)] == ["EXAMPLEIND", "SAMPLEBANK"]
    p = {**h["positions"][0], "qty": 80 * UNIT}
    save(c, {**h, "positions": [p]}, rohan, "newer", "2026-12-15")
    assert [x["name"] for x in invest.holdings(c)] == ["EXAMPLEIND"] and "80 held, but the tradebook leads to 40" in invest.problems(c)[0][1]
    with pytest.raises(ValueError):
        save(c, h, rohan, "undated")


def test_demat_fund_counts_once(c, rohan):
    save(c, invest.read(Doc("c.pdf", CAS)), rohan, "cas")
    assert len(invest.holdings(c)) == 2
    save(c, {**invest._blank("holdings", "Zerodha"), "positions": [{"folio": "", "name": "SAMPLE INDEX FUND", "isin": "INF000Y01019", "asset": "mf", "qty": 10 * UNIT, "cost": 40000, "value": 51000, "opening": None}]}, rohan, "z", "2026-11-30")
    assert sorted(p["value"] for p in invest.holdings(c)) == [51000, 975000]


def test_gold(c, rohan):
    put(c, "01_hdfc_savings.pdf", rohan)
    w = invest.gold_waiting(c)
    assert [(t["date"], t["amount"]) for t in w] == [("2026-11-06", -100000)]
    invest.add_gold(c, rohan, "2026-11-06", "0.0721", 100000)
    assert invest.gold_waiting(c) == [] and invest.holdings(c)[0]["value"] is None
    g = invest.holdings(c, 14000_00, "2026-12-01")[0]
    assert (g["qty"], g["value"], g["gain"], g["as_of"]) == (72100, 100940, 940, "2026-12-01")
    for bad in (("2026-11-06", "0", 1), ("2026-11-06", "x", 1), ("2999-01-01", "1", 1)):
        with pytest.raises(ValueError):
            invest.add_gold(c, rohan, *bad)


def test_sips_and_counting_once(c, rohan):
    put(c, "01_hdfc_savings.pdf", rohan)
    before = c.execute("SELECT SUM(amount) FROM v WHERE kind='investment'").fetchone()[0]
    save(c, load("12_mutual_fund_cas.pdf"), rohan, "cas")
    assert c.execute("SELECT SUM(amount) FROM v WHERE kind='investment'").fetchone()[0] == before
    s = invest.sips(c, date(2026, 12, 1))
    assert [(x["amount"], x["day"], x["next"], x["state"], bool(x["fund"])) for x in s] == [(1000000, 5, "2026-12-05", "due", True), (100000, 6, "2026-12-06", "due", False)]
    assert invest.sips(c, date(2026, 12, 20))[0]["state"] == "late"
    # Once a December statement covers the day, a gap is a missed payment
    c.execute("INSERT INTO statements(account_id,start,end,status,imported_at) SELECT account_id,'2026-12-01','2026-12-31','ok','x' FROM statements LIMIT 1")
    assert invest.sips(c, date(2026, 12, 20))[0]["state"] == "missed"


def test_money_back_from_an_investment_is_not_income():
    assert ledger.classify("NEFT CR-ZERODHA BROKING LTD", 5000, "savings")[0] == "investment"
    assert ledger.classify("ACH C-EXAMPLE MUTUAL FUND DIVIDEND", 5000, "savings")[1] == "Dividend"


def test_net_worth(c, rohan):
    put(c, "01_hdfc_savings.pdf", rohan)
    put(c, "03_hdfc_credit_card.pdf", rohan)
    save(c, load("13_stock_holdings.csv"), rohan, "h", "2026-11-30")
    c.execute("INSERT INTO others(entity_id,name,amount,as_of) VALUES(?,'PPF',50000000,'2026-11-30'),(?,'Home loan',-90000000,'2026-11-30')", (rohan, rohan))
    (r,), unknown = invest.net_worth(c, invest.holdings(c))
    bank = c.execute("SELECT closing FROM statements WHERE file LIKE '01%'").fetchone()[0]
    assert (r["bank"], r["cards"], r["invested"], r["other"], r["loans"], unknown) == (bank, -2576410, 9360000, 50000000, -90000000, [])
    assert r["total"] == bank + r["cash"] - 2576410 + 9360000 - 40000000
    # Marking the bill paid by hand must not make them look richer: the bank balance still holds that money
    c.execute("UPDATE statements SET paid_on='2026-12-01' WHERE total_due IS NOT NULL")
    assert invest.net_worth(c, invest.holdings(c))[0][0]["cards"] == -2576410
    c.execute("INSERT INTO tx(account_id,statement_id,date,amount,descr,kind,category,balance) SELECT account_id,id,'2026-12-10',-2576410,'CC AUTOPAY','transfer','Card bill payment',closing-2576410 FROM statements WHERE file LIKE '01%'")
    r2 = invest.net_worth(c, invest.holdings(c))[0][0]
    assert r2["cards"] == 0 and r2["total"] == r["total"]


def test_units():
    assert [units(x) for x in ("1,250.125", "(25.000)", "0.0721", "", "abc", "-3")] == [1250125000, -25 * UNIT, 72100, None, None, -3 * UNIT]


def test_trades_that_cannot_be_read_are_reported():
    good = "ABC,INE000A01010,2026-11-08,NSE,EQ,buy,10,100,1"
    got = book([good, "ABC,INE000A01010,someday,NSE,EQ,sell,5,100,2", "ABC,INE000A01010,2026-11-09,NSE,EQ,sell,?,100,3", "NIFTY,,someday,NFO,FO,buy,5,100,4", "Total,,,,,,,,"])
    assert len(got["trades"]) == 1 and got["problem"].startswith("2 trades") and got["skipped"] == 1
    assert book([good])["problem"] == ""


@pytest.mark.parametrize("isin, name, kind", [
    ("INF000G01010", "GOLDBEES", "metal"), ("", "GOLDBEES", "metal"), ("", "HDFCGOLD", "metal"), ("", "SETFGOLD", "metal"), ("", "GOLD1", "metal"), ("", "SILVERBEES", "metal"), ("", "SGBAUG28V", "metal"),
    ("INF000G01028", "EXAMPLE GOLD EXCHANGE TRADED FUND", "metal"), ("INF000G01036", "EXAMPLE GOLD ETF FUND OF FUND - DIRECT PLAN", "mf"), ("", "EXAMPLE GOLD FUND - GROWTH", "mf"),
    ("INE000G01010", "SKYGOLD", "stock"), ("", "SKYGOLD", "stock"), ("", "GOLDIAM", "stock"), ("INF000N01010", "NIFTYBEES", "stock")])
def test_what_counts_as_gold(isin, name, kind):
    assert invest.asset(isin, name) == kind


def test_gold_etf_is_kept_apart_from_digital_gold(c, rohan):
    save(c, book(["NEWGOLD,INF000G01010,2025-01-10,NSE,EQ,buy,10,100,1", "NEWGOLD,INF000G01010,2026-05-10,NSE,EQ,sell,4,150,2", "NEWGOLD,INF000G01010,2026-05-11,NSE,EQ,buy,2,100,3", "NEWGOLD,INF000G01010,2026-05-11,NSE,EQ,sell,2,110,4"]), rohan, "t")
    c.execute("UPDATE trades SET asset='gold'")  # as an earlier version saved it
    invest.add_gold(c, rohan, "2025-01-10", "1", 9000_00)
    invest.add_gold(c, rohan, "2026-05-10", "0.5", 5000_00, sell=True)
    got = {(s["asset"], s["term"], tax._bucket(s)) for s in invest.gains(c)[0]}
    assert got == {("metal", "long", "lt_other"), ("metal", "day", "day"), ("gold", "short", "st_other")}  # 12 months for the ETF, 24 for digital gold
    kite = {"folio": "", "name": "NEWGOLD", "isin": "", "asset": "stock", "qty": 6 * UNIT, "cost": 60000, "value": 90000, "opening": None}  # this file has no ISIN
    save(c, {**invest._blank("holdings", "Zerodha"), "positions": [kite]}, rohan, "h", "2026-06-01")
    held = invest.holdings(c, 14000_00, "2026-06-01")
    assert [(p["asset"], p["qty"], p["value"]) for p in held] == [("metal", 6 * UNIT, 90000), ("gold", UNIT // 2, 7000_00)] and invest.problems(c) == []


def test_gold_fund_is_not_an_equity_fund():
    s = dict(asset="mf", name="Example Gold ETF Fund of Fund", bought="2024-05-01", date="2026-06-01")
    assert tax._bucket({**s, "term": "long"}) == "lt_other" and tax._bucket({**s, "term": "short"}) == "st_other"


def test_only_digital_gold_asks_for_grams():
    kind = lambda d: ledger.classify(d, -1000, "savings")[1]
    assert (kind("UPI-TICKERTAPE GOLD SIP"), kind("ACH D- EXAMPLE GOLD ETF"), kind("ACH D- EXAMPLE GOLD FUND SIP")) == ("Gold", "Stocks", "Mutual fund / SIP")


def gold(rows, name="statement.csv"):
    return invest.read(readers.read("\n".join(["Date,User ID,Distributor,Transaction ID,Transaction Type,Particulars,Gold Grams,Closing Balance Grams", *rows]).encode(), name))


BUY = '2024-05-0{d} 10:11:12,1,Tickertape,{d},Buy,"Purchased {g} grams of 24K gold for ₹{a} at ₹7000.00/g (Incl. GST of ₹9.99)",{g},{b}'
YEAR = ["2024-06-01 10:00:00,1,SafeGold,50,Wallet Transfer Received,Gold transferred from Tickertape (99.99% to 99.99% purity),2,2",
        "2024-06-02 10:00:00,1,SafeGold,60,Gold Delivery,Ordered a coin of 1.5 grams 24K gold for delivery (Paid making charge of ₹300),1.5,0.5",
        BUY.format(d=1, g=1, a="7000.5", b=1), BUY.format(d=2, g=2, a=15000, b=3), "2024-05-03 10:00:00,1,Tickertape,3,Gift Received,Received 0.01 grams of 24K gold worth ₹70 from Tickertape,0.01,3.01",
        "2024-06-01 10:00:00,1,Tickertape,50,Wallet Transfer Sent,Gold transferred to SafeGold (99.99% to 99.99% purity),2,1.01"]
NEXT = ["2025-05-01 10:00:00,1,Tickertape,70,Sell,Sold 0.51 grams of 24K gold for ₹5000 at ₹9803/g,0.51,0.5", "2025-05-02 10:00:00,1,SafeGold,71,Sell,Sold 0.5 grams of 24K gold for ₹4900 at ₹9800/g,0.5,0"]


def test_safegold_statement(c, rohan):
    got = gold(YEAR)
    assert (got["kind"], got["problem"], got["start"], got["end"]) == ("safegold", "", "2024-05-01", "2024-06-02")
    assert sorted((t["descr"], t["qty"], t["amount"]) for t in got["trades"]) == [("Buy", UNIT, 700050), ("Buy", 2 * UNIT, 1500000), ("Delivery", -3 * UNIT // 2, 0), ("Gift", UNIT // 100, 0)]
    assert (got["positions"][0]["qty"], got["positions"][0]["opening"]) == (1510000, 0)
    invest.add_gold(c, rohan, "2024-05-01", "1", 700000)  # typed in before the statement was added
    save(c, got, rohan, "a")
    held = {p["name"]: p for p in invest.holdings(c, 10000_00, "2024-07-01")}
    # The oldest gold went into the coin: 1 g for 7,000.50, and then 0.5 of the 2 g for 15,000
    assert (held["Physical gold"]["qty"], held["Physical gold"]["cost"], held["Physical gold"]["value"]) == (1500000, 700050 + 375000, 15000_00)
    assert (held["Digital gold"]["qty"], held["Digital gold"]["cost"]) == (1510000, 1125000)
    assert invest.gains(c)[0] == [] and invest.problems(c) == []  # neither a coin nor a move between apps is a sale
    nxt = gold(NEXT)
    save(c, nxt, rohan, "b")
    assert [(s["asset"], s["term"], s["proceeds"]) for s in invest.gains(c)[0]] == [("gold", "short", 490000), ("gold", "short", 500000)]
    assert [p["name"] for p in invest.holdings(c)] == ["Digital gold", "Physical gold"] and invest.problems(c) == []


def test_safegold_year_before_is_missing(c, rohan):
    save(c, gold(NEXT[:1]), rohan, "b")
    assert any(p[1] == "Gold bought before 1 May 2025 is missing" for p in invest.problems(c))


def test_safegold_doubts_are_reported():
    assert gold([YEAR[2], YEAR[3].replace(",3", ",4"), YEAR[4]])["problem"] == "The balance does not follow in 2 rows. "
    odd = gold([YEAR[2], "2024-05-05 10:00:00,1,Tickertape,9,Lease Started,Leased 0.5 grams,0.5,0.5"])
    assert "Lease Started" in odd["problem"] and len(odd["trades"]) == 1
    assert "only one side" in gold(YEAR[2:])["problem"]


def test_bank_payment_for_gold_in_a_statement_is_not_asked_about(c, rohan):
    put(c, "01_hdfc_savings.pdf", rohan)
    assert len(invest.gold_waiting(c)) == 1
    save(c, gold(["2026-11-08 10:11:12,1,Tickertape,1,Buy,Purchased 0.07 grams of 24K gold for ₹1000 at ₹13000/g (Incl. GST of ₹29.1),0.07,0.07"]), rohan, "g")
    assert invest.gold_waiting(c) == []
