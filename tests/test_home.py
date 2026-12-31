from datetime import date

from fourwalls import home, ledger, plan, reports
from fourwalls.parse import Row, Statement
from fourwalls.web import MORE
from test_web import ready, web  # noqa: F401

DAY = date(2026, 9, 10)


def put(c, who, bank, kind, first, last, rows, **more):
    rows = [Row(date(2026, m, d), t, "", a * 100, None) for m, d, t, a in rows]
    ledger.save(c, Statement(file="x", bank=bank, kind=kind, last4="1", rows=rows, start=first, end=last, status="unchecked", **more), who, f"{bank}{first}")


def test_home(ready):  # noqa: F811
    c = ready.app_store.c
    assert "Start with a statement" in ready.get("/").text and ready.get("/overview").url.path == "/"
    me = ledger.add_entity(c, "Asha Example", "person")
    pay = [(m, 1, "SALARY ACME", 100000) for m in (5, 6, 7, 8)] + [(m, 2, "RENT", -30000) for m in (5, 6, 7, 8)] + [(m, 20, "NETFLIX", -600) for m in (5, 6, 7, 8)]
    put(c, me, "HDFC", "savings", date(2026, 5, 1), date(2026, 8, 31), pay + [(8, 9, "UPI-SWIGGY-s@ybl", -8000), (8, 11, "ZERODHA BROKING", -5000), (8, 12, "UPI-BLUE LAGOON", -400)])
    put(c, me, "Kotak", "card", date(2026, 8, 5), date(2026, 9, 4), [], due_date=date(2026, 9, 20), total_due=1234_00)
    h = home.story(c, DAY)
    assert (h["month"], h["finished"], h["s"]["left"], h["other"]) == ("2026-08", True, 56000_00, 5000_00)
    assert h["more"] == 56000_00 - plan.usual(c, today=DAY)["left"] == -10050_00  # 66,050 is left in an average month
    assert [k for k, _ in h["cats"]][:2] == ["Rent", "Food"]
    due = home.soon(c, DAY)
    assert ("2026-09-20", "Kotak card 1", "Asha Example", 1234_00) == due[0][:4] and any(x[1] == "Netflix" and x[3] == 600_00 for x in due) and [x[0] for x in due] == sorted(x[0] for x in due)
    assert not any("Rent" in x[1] for x in due)  # next month's rent is too far away
    t = ready.get("/").text
    assert "You kept" in t and "You earned ₹1,00,000 and spent ₹39,000. Another ₹5,000 went to investments." in " ".join(t.split())
    assert "Sort payments to 1 payee" in t and "/overview?m=2026-08" in t
    assert "Kotak card 1" not in ready.post(f"/dues/{due[0][4]}/paid").text.split("To pay soon")[1].split("What to do next")[0]
    assert ready.post(f"/dues/{due[0][4]}/paid", data={"undo": "1", "back": "/overview"}).url.path == "/overview"
    assert ready.get("/?m=2026-07&owner=1").url.path == "/overview"


def test_todo_has_everything_once(ready):  # noqa: F811
    c = ready.app_store.c
    me = ledger.add_entity(c, "Asha Example", "person")
    put(c, me, "ICICI", "current", date(2026, 5, 1), date(2026, 5, 31), [(5, 1, "INVOICE ACME", 90000), (5, 3, "XYZ CAPITAL LOAN EMI", -9000), (5, 4, "COWORKING DESK", -4000)])
    put(c, me, "ICICI", "current", date(2026, 7, 1), date(2026, 7, 31), [(7, 1, "INVOICE ACME", 90000)])
    items = home.todo(c, date(2026, 8, 5))
    titles = " | ".join(i["title"] for i in items)
    assert "Add 1 missing statement" in titles and "a loan?" in titles and "Confirm your work expenses" in titles
    assert any("Jun 2026" in i["detail"] for i in items) and any("₹4,000" in i["detail"] for i in items)
    for i in items:
        assert ready.get(i["link"]).status_code == 200
    assert "To do" in ready.get("/attention").text


def test_an_account_no_longer_used_is_left_alone(ready):  # noqa: F811
    c = ready.app_store.c
    me = ledger.add_entity(c, "Asha Example", "person")
    put(c, me, "SBI", "savings", date(2026, 1, 1), date(2026, 3, 31), [(1, 1, "SALARY", 100)])
    put(c, me, "HDFC", "savings", date(2026, 1, 1), date(2026, 8, 31), [(m, 1, "SALARY", 1000) for m in range(1, 9)])
    u = plan.usual(c, today=DAY)
    assert u["complete"] and len(u["months"]) == 8 and home.story(c, DAY)["month"] == "2026-08"
    assert len(reports.closed(c)) == 1 and not any("missing" in i["title"] for i in home.todo(c, DAY))


def test_every_page_can_be_reached(ready):  # noqa: F811
    t = ready.get("/more").text
    for _, links in MORE:
        for url, *_ in links:
            assert f'href="{url}"' in t and ready.get(url).status_code == 200, url
