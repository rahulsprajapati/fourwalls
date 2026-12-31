import pytest

from fourwalls import costs, ledger, reports
from fourwalls.parse import Row, Statement
from test_web import ready, web  # noqa: F401


def one(c, text):
    return c.execute("SELECT * FROM v WHERE descr LIKE ?", (f"%{text}%",)).fetchone()


@pytest.fixture
def shop(ready):  # noqa: F811
    from datetime import date
    c = ready.app_store.c
    me, wife = ledger.add_entity(c, "Asha Example", "person"), ledger.add_entity(c, "Ravi Sample", "person")

    def put(who, kind, last4, rows):
        rows = [Row(date(2026, m, 5), d, "", a * 100, None) for m, d, a in rows]
        ledger.save(c, Statement(file="x", bank="HDFC", kind=kind, last4=last4, rows=rows, start=date(2026, 6, 1), end=date(2026, 8, 31), status="unchecked"), who, last4)
    put(me, "savings", "1", [(6, "INVOICE ACME INWARD REMITTANCE", 50000), (6, "UPI-AIRTEL BROADBAND-1", -1000), (7, "UPI-AIRTEL BROADBAND-2", -1000), (7, "UPI-AIRTEL POSTPAID-9", -500),
                             (7, "GODADDY DOMAIN", -900), (7, "UPI-TASTY THALI-meena@airtel", -800), (8, "UPI-GOOD LAPTOP REPAIR", -700)])
    put(wife, "savings", "2", [(6, "SALARY JUNE", 40000), (6, "JIO POSTPAID", -400)])
    return ready


def types(c, *span):
    return {e["key"]: e for e in costs.checklist(c, *(span or ("2026-01-01", "2026-12-31")))}


def test_finds_and_confirms(shop):
    c, tax = shop.app_store.c, lambda: reports.summary(shop.app_store.c, "2026-06-01", "2026-08-31")["business"]
    t = types(c)
    assert [(len(g["ids"]), g["total"]) for g in t["internet"]["found"]] == [(2, 2000_00)] and t["internet"]["share"] is None
    assert [g["total"] for g in t["phone"]["found"]] == [500_00]  # not the UPI handle, and not the salaried person's phone
    assert t["software"]["share"] == 100 and not t["repairs"]["found"]
    assert tax() == 0  # found, but not counted before a yes
    page = shop.get("/business").text
    assert "AIRTEL BROADBAND" in page and "THALI" not in page.split("</datalist>")[1]
    ids = ",".join(map(str, t["internet"]["found"][0]["ids"]))
    assert shop.post("/business/type", data={"type": "internet", "id": ids, "do": "business"}).status_code == 400  # no share given
    assert "2 payments marked as business" in shop.post("/business/type", data={"type": "internet", "id": ids, "do": "business", "share": "60"}).text
    assert tax() == 1200_00 and types(c)["internet"]["total"] == 1200_00 and types(c)["internet"]["share"] == 60
    assert types(c, "2026-07-01", "2026-07-31")["internet"]["total"] == 600_00
    shop.post("/business/type", data={"type": "phone", "id": str(one(c, "AIRTEL POSTPAID")["id"]), "do": "personal"})
    ledger.refresh(c)
    assert not types(c)["phone"]["found"] and tax() == 1200_00  # personal is not asked again


def test_fill_in_by_hand(shop):
    c = shop.app_store.c
    page = shop.get("/business/find?type=repairs&q=laptop good").text
    assert "GOOD LAPTOP REPAIR" in page and 'name="id"' in page
    assert "No payment with these words" in shop.get("/business/find?type=repairs&q=jio").text  # belongs to someone without a business
    assert shop.get("/business/find?type=x&q=a").status_code == 400
    i, jio = one(c, "LAPTOP")["id"], one(c, "JIO")["id"]
    shop.post("/business/type", data={"type": "repairs", "id": [str(i), str(jio)], "do": "business", "share": "100"})
    assert [t["id"] for t in types(c)["repairs"]["done"]] == [i] and one(c, "JIO")["biz_pct"] == 0
    assert shop.post("/business/type", data={"type": "repairs", "id": str(i), "do": "business", "share": "101"}).status_code == 400


def test_nobody_with_a_business(ready):  # noqa: F811
    assert costs.checklist(ready.app_store.c, "", "9999") is None
    assert "has not found any yet" in ready.get("/business").text
