"""Answers given in the To do list, and the clear names shown for payments."""
from datetime import date

import pytest

from fourwalls import home, ledger
from fourwalls.suggest import clear
from test_home import put
from test_web import ready, web  # noqa: F401


@pytest.mark.parametrize("bank, name", [
    ("UPI-SWIGGY-s@ybl", "Swiggy"), ("UPI-CITY CAFE-CITYCAFE@OKBANK-ABCD0001234-6324", "City Cafe"), ("UPI/631600/CLIENT EXAMPLE STUDIO/INVOICE 14", "Client Example Studio Invoice"),
    ("NEFT DR-ANIL KUMAR-SALARY OCT 2026", "Anil Kumar Salary Oct 2026"), ("ACH D- XYZ CAPITAL LOAN EMI 7788-0", "Xyz Capital Loan EMI"), ("NWD-512967XXXX1234-PUNE", "ATM Pune"),
    ("GST PAYMENT/CPIN261120", "GST Payment"), ("INT.PD:01-09-2026 TO 30-11-2026", "Int.pd:01-09-2026 To 30-11-2026"), ("UPI-freshmart@ybl-411", "Freshmart"),
    ("Tea with Rohan", "Tea with Rohan"), ("UPI-631100", "UPI-631100"), ("", "")])
def test_clear_names(bank, name):
    assert clear(bank) == name


def cats(c, words):
    return {r[0] for r in c.execute("SELECT category FROM v WHERE instr(descr, ?)", (words,))}


def test_answers(ready):  # noqa: F811
    c = ready.app_store.c
    me = ledger.add_entity(c, "Asha Example", "person")
    first = [(5, 3, "ACH D- XYZ CAPITAL LOAN EMI 51", -9000), (6, 3, "ACH D- XYZ CAPITAL LOAN EMI 52", -9000), (6, 4, "GYM EMI PLAN 7", -2000), (6, 5, "UPI-BLUE LAGOON-b@ybl-411", -700), (6, 6, "UPI-RED BARN-r@ybl", -600)]
    put(c, me, "HDFC", "savings", date(2026, 5, 1), date(2026, 6, 30), first)
    page = ready.get("/attention").text
    keys = {i["title"]: i["key"] for i in home.todo(c)}
    say = lambda title, value, **more: ready.post("/todo", data={"key": keys[title], "value": value, **more})
    assert "Is Xyz Capital Loan EMI a loan?" in page and "Home loan" in page and "Not a loan" in page
    assert "Business loan" not in page  # nobody here has a business income
    say("Is Xyz Capital Loan EMI a loan?", "business")
    assert not c.execute("SELECT 1 FROM loans").fetchone()
    assert say("Is Xyz Capital Loan EMI a loan?", "home", back="/").url.path == "/"
    assert c.execute("SELECT use FROM loans").fetchone()[0] == "home"
    say("Is Gym EMI Plan 7 a loan?", "no")
    say("What is Blue Lagoon?", "Food")
    say("What is Red Barn?", "Other")
    say("What is Blue Lagoon?", "Rent")  # an old page: this question is closed
    assert cats(c, "BLUE LAGOON") == {"Food"} and cats(c, "GYM") == {"Other"} and cats(c, "XYZ") == {"Loan / EMI"}
    put(c, me, "HDFC", "savings", date(2026, 7, 1), date(2026, 7, 31), [(7, 3, "ACH D- XYZ CAPITAL LOAN EMI 53", -9000), (7, 4, "GYM EMI PLAN 8", -2000), (7, 5, "UPI-BLUE LAGOON-b@ybl-977", -800), (7, 6, "UPI-RED BARN-r@ybl", -600)])
    ledger.refresh(c)
    titles = [i["title"] for i in home.todo(c)]
    assert cats(c, "BLUE LAGOON") == {"Food"} and not any("a loan?" in t or "Blue Lagoon" in t or "Red Barn" in t for t in titles)
    assert any("Gym" in t and t.startswith("What is") for t in titles)  # not a loan, so what is it?


def test_work_answers_and_not_sure(ready):  # noqa: F811
    c = ready.app_store.c
    me = ledger.add_entity(c, "Asha Example", "person")
    put(c, me, "ICICI", "current", date(2026, 6, 1), date(2026, 6, 30), [(6, 1, "INVOICE ACME", 90000), (6, 4, "AIRTEL BROADBAND", -1000), (6, 5, "SWIGGY", -400), (6, 6, "GITHUB SOFTWARE", -300)])
    keys = {i["title"]: i["key"] for i in home.todo(c)}
    row = lambda words: tuple(c.execute("SELECT biz_pct, biz_ok FROM tx WHERE instr(descr, ?)", (words,)).fetchone())
    ready.post("/todo", data={"key": keys["Was Airtel Broadband for work?"], "value": "50"})
    ready.post("/todo", data={"key": keys["Was Swiggy for work?"], "value": "0"})
    ready.post("/todo", data={"key": keys["Was Github Software for work?"], "value": "70"})  # not one of the answers
    assert (row("AIRTEL"), row("SWIGGY"), row("GITHUB")) == ((50, 1), (0, 1), (100, 0))
    ready.post("/attention", data={"key": keys["Was Github Software for work?"]})  # Not sure
    assert row("GITHUB") == (100, 0) and not any("for work?" in i["title"] for i in home.todo(c))
