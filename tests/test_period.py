"""The period menu: a month, a financial year, a calendar year or everything."""
import re
from datetime import date

import pytest

from fourwalls import ledger, reports
from fourwalls.parse import Row, Statement
from fourwalls.web import month_name
from test_web import ready, web  # noqa: F401  (fixtures)


@pytest.fixture
def years(ready):  # noqa: F811
    c = ready.app_store.c
    who = ledger.add_entity(c, "Rohan Test", "person")
    days = [(date(2025, 3, 31), 100), (date(2025, 4, 1), 200), (date(2025, 12, 31), 400), (date(2026, 1, 1), 800), (date(2026, 3, 31), 1600), (date(2026, 4, 1), 3200)]
    ledger.save(c, Statement("x", rows=[Row(d, "CITY CAFE", "", -a * 100) for d, a in days], bank="HDFC", last4="1", start=days[0][0], end=days[-1][0], status="ok"), who, "a")
    return ready


def test_period_edges():
    assert reports.period_range("fy2025") == ("2025-04-01", "2026-03-31") and reports.period_range("2025") == ("2025-01-01", "2025-12-31")
    assert reports.period_range("2024-02") == ("2024-02-01", "2024-02-29")
    assert [month_name(x) for x in ("fy2025", "fy1999", "2025", "2025-04", "all")] == ["FY 2025-26", "FY 1999-00", "2025", "Apr 2025", "All time"]


@pytest.mark.parametrize("key, total", [("fy2024", "100"), ("fy2025", "3,000"), ("fy2026", "3,200"), ("2025", "700"), ("2026", "5,600"), ("2025-04", "200"), ("all", "6,300")])
def test_same_total_on_each_page(years, key, total):
    home = years.get(f"/?m={key}").text
    assert f"<dt>Spent</dt><dd>₹{total}<" in home
    assert home.count(f'<option value="{key}" selected>') == 1
    assert f"<strong>₹{total}</strong> spent" in years.get(f"/spending?by=month&m={key}").text
    assert years.get(f"/transactions?m={key}").text.count('href="/tx/') == {"fy2024": 1, "fy2025": 4, "fy2026": 1, "2025": 3, "2026": 3, "2025-04": 1, "all": 6}[key]
    for p in ("/cash", "/charges", "/business"):
        assert years.get(f"{p}?m={key}").text.count(f'<option value="{key}" selected>') == 1, p


def test_overview_breakdown(years):
    table = lambda key: re.findall(r'<tr><td><a href="/overview\?m=([^"&]+)', years.get(f"/?m={key}").text)
    assert table("all") == ["fy2026", "fy2025", "fy2024"]
    assert len(table("fy2025")) == 12 and table("2025")[0] == "2025-12"


def test_odd_periods(years):
    assert '<option value="2026-04" selected>' in years.get("/?m=nonsense").text  # the latest month, as before
    assert '<option value="fy2010" selected>' in years.get("/?m=fy2010").text and years.get("/spending?m=fy2010").status_code == 200
    page = years.get("/spending?start=2025-04-01&end=2025-04-30").text
    assert "<strong>₹200</strong> spent" in page and '<option value="">Dates I choose</option>' in page
    assert 'value="2025-04-01"' in years.get("/spending?m=fy2025&start=2020-01-01&end=2020-01-02").text  # a chosen period wins over old dates
