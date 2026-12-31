from datetime import date

import pytest

from fourwalls import ask, reports, suggest
from test_costs import shop  # noqa: F401
from test_web import ready, web  # noqa: F401

DAY = date(2026, 12, 31)


@pytest.mark.parametrize("q,want", [
    ("food last month", "2026-11"), ("food this month", "2026-12"), ("rent in october", "2026-10"), ("rent in Oct 2025?", "2025-10"), ("rent for nov '25", "2025-11"), ("this year", "2026"), ("last year", "2025"), ("in 2024", "2024"),
    ("this financial year", "fy2026"), ("last fy", "fy2025"), ("FY 2025-26", "fy2025"), ("fy 25-26", "fy2025"), ("FY27", "fy2026"), ("so far", "all"), ("may I ask what I spent", "fy2026"), ("in may", "2026-05"), ("march 2027", "2027-03"), ("rent", "fy2026")])
def test_periods(q, want):
    assert ask.period(q, DAY) == (want, False)


def test_periods_it_cannot_answer():
    for q in ("spent last week", "food in the last 3 months", "compare october and november", "spent since june"):
        assert ask.period(q, DAY)[1], q
    assert ask.period("last month", date(2027, 1, 15))[0] == "2026-12" and ask.period("in november", date(2027, 1, 15))[0] == "2026-11" and ask.period("this year", date(2027, 2, 1))[0] == "2027"


def test_names_and_payees(shop):  # noqa: F811
    c = shop.app_store.c
    owners = [dict(id=1, name="Rohan Mehta"), dict(id=2, name="Kavya Mehta"), dict(id=3, name="Rohan Mehta HUF")]
    assert [ask.person(q, owners) for q in ("what did Kavya's card cost", "rohan mehta spent", "rohan huf income", "the mehta family", "we spent")] == [2, 1, 3, None, None]
    assert ask.payee("How much have we paid to GoDaddy?", c) == "GODADDY"
    assert ask.payee("airtel broadband bill", c) == "AIRTEL" and ask.payee("how much did we spend on food", c) == ""


def test_question_to_answer(shop, monkeypatch):  # noqa: F811
    c, asked = shop.app_store.c, []

    def model(*said):
        monkeypatch.setattr(suggest, "pick", lambda questions, text=False: asked.append(questions) or list(said))
    model("Spending", "Utilities")
    r = shop.post("/ask", data={"q": "phone and internet bills in July 2026"})
    assert "Money spent on Utilities in Jul 2026, whole family" in r.text and "₹1,500" in r.text and "in 2 payments" in r.text
    assert not any(ch in str(asked) for ch in ("AIRTEL", "₹", "GODADDY"))  # the model sees the question and the lists, never the data
    c.execute("UPDATE tx SET category='Other' WHERE descr LIKE '%AIRTEL%'")
    c.commit()
    assert "still under Other, so some Utilities may be missing" in shop.get("/ask?what=spent&m=2026-07&category=Utilities").text
    t = shop.get("/ask?what=spent&m=2026-07").text
    assert "still under Other" not in t and "Includes business costs" in t
    model("Spending")
    r = shop.post("/ask", data={"q": "paid to godaddy ever"})
    assert "₹900" in r.text and 'to "GODADDY"' in r.text and len(asked[-1]) == 1
    model("Income")
    assert "₹40,000" in shop.post("/ask", data={"q": "what did Ravi earn in june 2026"}).text
    model("None of these", "None of these")
    assert "cannot answer that" in shop.post("/ask", data={"q": "should I buy a car"}).text
    model(None, None)
    assert "The AI did not answer" in shop.post("/ask", data={"q": "money"}).text
    assert "this covers" in shop.get("/ask?q=x&what=spent&m=2026-07&odd=1").text
    assert shop.post("/ask", data={"q": " "}).status_code == 400

    def off(*a):
        raise ValueError("off")
    monkeypatch.setattr(suggest, "pick", off)
    assert "Choose a topic below" in shop.post("/ask", data={"q": "money spent"}).text


def test_same_figures_as_the_other_pages(shop):  # noqa: F811
    c, span = shop.app_store.c, ("2026-06-01", "2026-08-31")
    for owner in (None, 1, 2):
        _, cats = reports.spending(c, *span, "month", owner)
        got = ask.answer(c, "spent", *span, owner)
        assert got["total"] == sum(v for _, v in cats) > 0
        s = reports.summary(c, *span, owner)
        assert [ask.answer(c, k, *span, owner)["total"] for k in ("earned", "left", "invested", "tax", "charges", "business")] == [s[k] for k in ("income", "left", "invested", "tax", "charges", "business")]
    assert [r["amount"] for r in ask.answer(c, "biggest", *span)["rows"]][:2] == [-1000_00, -1000_00]
    for what in ask.TOPICS:
        for m in ("all", "2026-07", "fy2026", ""):
            assert shop.get(f"/ask?q=x&what={what}&m={m}&owner=1").status_code == 200
    for bad in ("what=x", "what=spent&category=x&owner=99&m=zz", "what=spent&to=%25'"):
        assert shop.get("/ask?" + bad).status_code == 200
