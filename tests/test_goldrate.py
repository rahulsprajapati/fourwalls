import json
from datetime import datetime, timedelta, timezone

import pytest

from fourwalls import goldrate, ledger
from test_web import ready, web  # noqa: F401

NOW = datetime(2026, 12, 31, 11, 0, tzinfo=timezone.utc)


def answer(price=14000.5, until=NOW + timedelta(minutes=5), kind="SELL"):
    return json.dumps({"success": True, "data": {"type": kind, "currentPrice": price, "rateId": "1", "rateValidity": until.isoformat().replace("+00:00", "Z")}})


def test_reads_the_rate():
    assert goldrate.read(answer(), NOW) == 14000_50


@pytest.mark.parametrize("page", ["", "<html></html>", '{"data": null}', "[]", answer(price=None), answer(price=0), answer(price=99999999), answer(kind="BUY"), answer(until=NOW - timedelta(hours=14))])
def test_doubtful_rates_are_refused(page):
    with pytest.raises(ValueError):
        goldrate.read(page, NOW)


def test_button(ready, monkeypatch):  # noqa: F811
    who = ledger.add_entity(ready.app_store.c, "Asha Example", "person")
    ready.post("/investments/gold", data={"owner": who, "day": "2026-06-01", "grams": "2", "amount": "20000"})
    asked = []
    monkeypatch.setattr(goldrate, "fetch", lambda: asked.append(1) or answer(until=datetime.now(timezone.utc)))
    assert "Get today's rate from Tickertape" in ready.get("/investments").text and not asked  # opening the page asks nobody
    text = ready.post("/investments/gold-rate").text
    assert asked == [1] and "₹28,001" in text and "the selling rate on Tickertape" in text
    monkeypatch.setattr(goldrate, "fetch", lambda: b"")
    assert "Type in the price yourself" in ready.post("/investments/gold-rate").text and "₹28,001" in ready.get("/investments").text  # the old price stays
    assert "entered on" in ready.post("/investments/gold-price", data={"price": "13000"}).text
